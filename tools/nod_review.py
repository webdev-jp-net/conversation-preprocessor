"""うなずき検出。候補映像を生成し、確認担当が採用したうなずきを反映する。"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from drive_media import media
from quality import gate, install_release, rows, write_draft
from reactions import merge
from transcribe import has_video, save

FPS = 10
CONTEXT = 1.5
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


def prepare(info, folder):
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
        for index, (first, last) in enumerate(candidates(angles.splitlines()), 1):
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


def apply(base, output, manifest, decisions, *, local_only=False):
    packet = json.loads(manifest.read_text())
    info = json.loads((base/'processing.json').read_text())
    if packet.get('source') != source_key(info):
        raise ValueError('候補を作成した録画元を確認できません。候補を作り直してください')
    snapshot = digest(output)
    items = {item['id']: item for item in packet['candidates']}
    anchors = json.loads((output/'speakers.json').read_text())
    reactions = []
    seen = set()
    for decision in decisions:
        ident = decision['id']
        if ident not in items or ident in seen:
            raise ValueError('候補 ID が不正または重複しています')
        seen.add(ident)
        if decision.get('accepted') is False:
            continue
        item = items[ident]
        start, end = decision['start'], decision['end']
        name = decision['speaker']
        if (decision.get('accepted') is not True or name not in anchors
                or not item['start'] <= start < end <= item['end']):
            raise ValueError('採用には確認した話者名と候補内の録画時刻が必要です')
        reactions.append(dict(start=start, end=end, speaker=name, text=NOD))
    if seen != items.keys():
        raise ValueError('すべての候補に採否を指定してください')
    turns = rows(output/'transcript.jsonl')
    original_count = len(turns)
    merge(turns, reactions, anchors)
    if len(turns) == original_count:
        return 0
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary)/'output'
        shutil.copytree(output, stage)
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
    operation.add_argument('--prepare', action='store_true', help='頭の上下動から候補を抽出し、確認用の短い映像を生成する')
    operation.add_argument('--apply', type=Path, metavar='DECISIONS_JSON',
                           help='確認担当の採否を読み込み、採用したうなずきを反映する')
    args = parser.parse_args()
    recording = args.recording.resolve()
    output = recording/'output'
    folder = recording/'work/nod-review'
    try:
        edition = (output/'edition.txt').read_text().strip()
        if edition not in ('簡易版', '詳細版'):
            raise ValueError('公開済みの簡易版または詳細版が必要です')
        local_only = edition == '簡易版'
        work = recording/'work'
        base = (work/'local-only' if local_only else work)/'initial'
        if not has_video(base):
            raise ValueError('映像付きの録画が必要です')
        if args.prepare:
            prepare(json.loads((base/'processing.json').read_text()), folder)
            print(folder/'candidates.json')
            return 0
        return apply(base, output, folder/'candidates.json', json.loads(args.apply.read_text()),
                     local_only=local_only)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
