"""リアクション判定。映像で拾った動きと既存の反応を会話と照合し、本文に反映する。"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from drive_media import media
from quality import gate, install_release, rows, write_draft
from reactions import REACTIONS, merge
from transcribe import exit_on_signal, has_video, save

FPS = 10
CONTEXT = 1.5
SURROUNDINGS = 60
NOD = '（うなずき）'


def candidates(lines):
    frames = {}
    for line in lines:
        frame, x, y, pitch = map(float, line.split())
        frames.setdefault(int(frame), []).append((x, y, pitch))

    def adjacent(frame, direction, x, y):
        for step in range(1, 6):
            nearby = [face for face in frames.get(frame + direction * step, [])
                      if abs(face[0]-x) < .04 and abs(face[1]-y) < .04]
            if len(nearby) != 1:
                break
            x, y, pitch = nearby[0]
            yield pitch

    peaks = []
    for frame, faces in frames.items():
        for x, y, pitch in faces:
            if all(any(pitch-value >= 6 for value in adjacent(frame, direction, x, y))
                   for direction in (-1, 1)):
                peaks.append(frame)
    groups = []
    for frame in sorted(set(peaks)):
        if groups and frame-groups[-1][-1] <= FPS:
            groups[-1].append(frame)
        else:
            groups.append([frame])
    return [(group[0]/FPS, group[-1]/FPS) for group in groups]


def digest(output):
    return hashlib.sha256((output/'transcript.jsonl').read_bytes()).hexdigest()


def source_key(info):
    source = Path(info['source']).resolve()
    stat = source.stat()
    key = [str(source), stat.st_size, stat.st_mtime_ns]
    if source.name == 'recording.drive.json':
        spec = json.loads(source.read_text())
        key = [spec['id'], spec['size'], spec['md5']]
    return key


def recorded_reactions(turns):
    for index, turn in enumerate(turns):
        for label in REACTIONS:
            if label in turn['text']:
                yield dict(row=index, text=label, start=turn['start'],
                           end=turn['end'], speaker=turn['speaker'])


def prepare(info, folder, turns=()):
    identity = source_key(info)
    source = media(info['source'])
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        stage = Path(temporary)
        binary = stage/'head-angles'
        subprocess.run(['swiftc', '-module-cache-path', str(stage/'module-cache'),
                        str(Path(__file__).with_name('head_angles.swift')), '-o', str(binary)], check=True)
        with subprocess.Popen(['ffmpeg', '-nostdin', '-v', 'error', '-i', source, '-an',
                               '-vf', 'fps=10,scale=960:540', '-pix_fmt', 'gray',
                               '-f', 'rawvideo', 'pipe:1'], stdout=subprocess.PIPE) as video:
            angles = subprocess.run([str(binary)], stdin=video.stdout, capture_output=True,
                                    text=True, check=True).stdout
            if video.wait():
                raise ValueError('映像を読み取れません')
        items = []
        spans = set(candidates(angles.splitlines()))
        spans.update((item['start'], item['end']) for item in recorded_reactions(turns))
        for index, (first, last) in enumerate(sorted(spans), 1):
            start = max(0, first-CONTEXT)
            end = min(info['duration'], last+CONTEXT)
            clip = f'nod-{index:05d}.mp4'
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', str(start), '-i', source,
                            '-t', str(end-start), '-an', '-vf', 'scale=960:-2',
                            '-c:v', 'libx264', '-y', str(folder/clip)], check=True)
            items.append(dict(id=index, start=start, end=end, clip=clip))
        if identity != source_key(info):
            raise ValueError('候補の準備中に録画元が変わりました')
        save(folder/'candidates.json', dict(source=identity, candidates=items))


def load_candidates(base, folder):
    packet = json.loads((folder/'candidates.json').read_text())
    info = json.loads((base/'processing.json').read_text())
    if packet.get('source') != source_key(info):
        raise ValueError('候補を作成した録画元を確認できません。候補を作り直してください')
    return packet


def by_id(entries, ids, label):
    found = {entry['id']: entry for entry in entries}
    if len(found) != len(entries) or found.keys() != set(ids):
        raise ValueError(f'すべての{label}を1回ずつ指定してください')
    return found


def scenes(movements, turns):
    """動きの周辺の会話を並べる。範囲が重なる動きは1つの場面にまとめる。"""
    groups = []
    for item in movements:
        if groups and item['start']-SURROUNDINGS <= groups[-1][-1]['end']+SURROUNDINGS:
            groups[-1].append(item)
        else:
            groups.append([item])
    result = []
    for group in groups:
        start = group[0]['start']-SURROUNDINGS
        end = max(item['end'] for item in group)+SURROUNDINGS
        talk = [dict(start=t['start'], end=t['end'], speaker=t['speaker'], text=t['text'])
                for t in turns if t['end'] > start and t['start'] < end
                and not (t.get('reaction') and t['text'] == NOD)]
        marks = [dict(start=item['start'], end=item['end'], speaker=item['speaker'],
                      movement=item['id'], **({'label': item['text']} if 'text' in item else {})) for item in group]
        result.append(sorted(talk+marks, key=lambda row: row['start']))
    return result


def match(base, output, folder, findings):
    """1周目で挙げた動きをすべて残し、2周目で読む場面を作る。"""
    packet = load_candidates(base, folder)
    names = json.loads((output/'speakers.json').read_text())
    items = {item['id']: item for item in packet['candidates']}
    movements = []
    for ident, finding in by_id(findings, items, '候補').items():
        for found in finding['movements']:
            start, end, name = found['start'], found['end'], found['speaker']
            if (name and name not in names) or not items[ident]['start'] <= start < end <= items[ident]['end']:
                raise ValueError(f'候補 {ident} の動きには話者名と候補内の録画時刻が必要です')
            label = found.get('text')
            if label is not None and label not in REACTIONS:
                raise ValueError('反応の表記が不明です')
            movements.append(dict(start=start, end=end, speaker=name))
            if label:
                movements[-1]['text'] = label
    unique: list[dict] = []
    for item in sorted(movements, key=lambda row: row['start']):
        same = next((u for u in unique if u['speaker'] == item['speaker']
                     and u.get('text') == item.get('text') and item['start'] < u['end']), None)
        if same:
            same['end'] = max(same['end'], item['end'])
        else:
            unique.append(item)
    snapshot = digest(output)
    turns = rows(output/'transcript.jsonl')
    unique.extend(recorded_reactions(turns))
    unique.sort(key=lambda item: item['start'])
    for number, item in enumerate(unique, 1):
        item['id'] = number
    save(folder/'movements.json', dict(source=packet['source'], movements=unique,
                                       snapshot=snapshot, scenes=scenes(unique, turns)))


def apply(base, output, folder, decisions, *, local_only=False):
    source = load_candidates(base, folder)['source']
    packet = json.loads((folder/'movements.json').read_text())
    if packet['source'] != source:
        raise ValueError('動きを洗い出した録画元が異なります。1周目からやり直してください')
    snapshot = digest(output)
    if packet.get('snapshot', snapshot) != snapshot:
        raise ValueError('文字起こしが更新されました。--match を再実行してください')
    turns = rows(output/'transcript.jsonl')
    original = [turn.copy() for turn in turns]
    removed = set()
    items = {item['id']: item for item in packet['movements']}
    anchors = json.loads((output/'speakers.json').read_text())
    reactions = []
    for ident, decision in by_id(decisions, items, '動き').items():
        if type(decision.get('accepted')) is not bool:
            raise ValueError('採否は true か false で指定してください')
        item = items[ident]
        label = decision.get('text', item.get('text', NOD))
        name = decision.get('speaker', item['speaker'])
        start = decision.get('start', item['start'])
        end = decision.get('end', item['end'])
        if 'row' in item:
            if decision['accepted'] and (label, name, start, end) == (
                    item['text'], item['speaker'], item['start'], item['end']):
                continue
            index = item['row']
            turns[index]['text'] = turns[index]['text'].replace(item['text'], '').strip()
            if not turns[index]['text']:
                removed.add(index)
        if decision['accepted']:
            if label not in REACTIONS or (name and name not in anchors) or not 0 <= start < end:
                raise ValueError('反応の表記、話者、時刻を確認してください')
            reactions.append(dict(start=start, end=end, speaker=name, text=label))
    turns = [turn for index, turn in enumerate(turns) if index not in removed]
    merge(turns, reactions, anchors)
    metadata = json.loads((output/'metadata.json').read_text())
    if turns == original and metadata['reactions_reviewed']:
        return 0
    metadata['reactions_reviewed'] = True
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary)/'output'
        shutil.copytree(output, stage)
        save(stage/'metadata.json', metadata)
        write_draft(stage, turns)
        code = gate(base, stage, local_only=local_only)
        if code:
            return code
        if snapshot != digest(output):
            raise ValueError('反映中に文字起こしが更新されました')
        install_release(stage, output)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='source と output を含む録画ディレクトリ')
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--prepare', action='store_true', help='頭の上下動と本文の反応から確認用映像を生成する')
    operation.add_argument('--match', type=Path, metavar='MOVEMENTS_JSON',
                           help='1周目で映像から挙げた動きを読み込み、周辺の会話と並べる')
    operation.add_argument('--apply', type=Path, metavar='DECISIONS_JSON',
                           help='2周目の採否・訂正を文字起こしに反映する')
    args = parser.parse_args()
    exit_on_signal()
    recording = args.recording.resolve()
    output = recording/'output'
    folder = recording/'work/nod-review'
    try:
        metadata = json.loads((output/'metadata.json').read_text())
        base = recording/metadata['initial']
        local_only = base.parent.name == 'local-only'
        if not has_video(base):
            raise ValueError('映像付きの録画が必要です')
        if args.prepare:
            prepare(json.loads((base/'processing.json').read_text()), folder,
                    rows(output/'transcript.jsonl'))
            print(folder/'candidates.json')
            return 0
        if args.match:
            match(base, output, folder, json.loads(args.match.read_text()))
            print(folder/'movements.json')
            return 0
        code = apply(base, output, folder, json.loads(args.apply.read_text()),
                     local_only=local_only)
        if not code:
            for clip in folder.glob('nod-*.mp4'):
                clip.unlink()
        return code
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
