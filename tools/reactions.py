"""Collect and verify nonverbal reactions against the original recording."""
import json
import math
import os
import subprocess
import sys
from pathlib import Path

from image_review import worker_model
from drive_media import media
from relisten import playback
from transcribe import save, has_video, union

REACTIONS = ('（笑）', '（爆笑）', '（うなずき）', '（驚き）', '（難色）')
WINDOW_SECONDS = 20


def reaction_windows(duration):
    for start in range(0, math.ceil(duration), WINDOW_SECONDS):
        yield start, min(start + WINDOW_SECONDS, duration)


def collect(base, info, work, folder, turns, *, confirm=False):
    """Checkpoint both passes independently of ASR/VAD boundaries."""
    checkpoint = work / 'reactions.json'
    state = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    if not state or state.get('run_key') != info.get('run_key'):
        state = {'run_key': info.get('run_key'), 'candidates': {}, 'confirmed': {}}
    for a, b in reaction_windows(info['duration']):
        key = str(a)
        if key not in state['candidates']:
            state['candidates'][key] = inspect(base, info, folder, turns, a, b, 'candidate')
            save(checkpoint, state)
    if not confirm:
        return []
    for a, b in reaction_windows(info['duration']):
        key = str(a)
        candidates = [item for item in state['candidates'][key] if item['text'] != '（うなずき）']
        if candidates and key not in state['confirmed']:
            state['confirmed'][key] = inspect(base, info, folder, turns, a, b, 'confirm', candidates)
            save(checkpoint, state)
    return [reaction for items in state['confirmed'].values() for reaction in items
            if reaction['text'] != '（うなずき）']


def reaction_frames(info, folder, spans, fps, first=0):
    """Extract only the requested spans, retaining their playback timestamps."""
    result: list[dict] = []
    for start, end in spans:
        if end <= start:
            continue
        prefix = folder/f'reaction-{first+len(result):04d}'
        command = ['ffmpeg', '-nostdin', '-v', 'error', '-ss', str(start), '-i',
                   media(info['source'])]
        if end-start >= 1/fps:
            subprocess.run(command + ['-t', str(end-start), '-vf',
                           f'fps={fps}:start_time=0,scale=960:-2,format=yuvj420p',
                           '-start_number', '0', str(prefix)+'-%03d.jpg'], check=True)
        frames = sorted(folder.glob(prefix.name+'-*.jpg'))
        if not frames:
            frame = Path(str(prefix)+'-000.jpg')
            subprocess.run(command+['-frames:v', '1', '-vf', 'scale=960:-2,format=yuvj420p',
                                    str(frame)], check=True)
            frames = [frame] if frame.is_file() else []
        result.extend({'at': round(start+i/fps, 6), 'path': str(path)}
                      for i, path in enumerate(frames) if start+i/fps < end)
    return result


def inspect(base, info, folder, turns, a, b, phase, candidates=None):
    sound = folder / 'reaction.wav'
    sound.write_bytes(playback(base, [(a, b)]))
    video = has_video(base)
    frames: list[dict] = []
    if video:
        for path in folder.glob('reaction-*.jpg'):
            path.unlink()
        spans = [(a, b)] if phase == 'candidate' else union(
            (max(a, t['start']-1), min(b, t['end']+1)) for t in candidates or [])
        frames = reaction_frames(info, folder, spans, 1 if phase == 'candidate' else 4)
        if not frames and b-a >= .25:
            raise RuntimeError('反応確認用の映像がありません')
    labels = tuple(r for r in REACTIONS if r != '（うなずき）')
    packet = dict(phase=phase, start=a, end=b, audio=str(sound), audio_start=max(a, info['offset']),
                  frames=frames, labels=labels, candidates=candidates or [],
                  turns=[t for t in turns if t['start'] < b and t['end'] > a])
    parent = os.environ.get('CODEX_THREAD_ID')
    guarded = video and phase == 'candidate'
    manifest = folder / 'overview.json'
    receipt = manifest.with_suffix('.receipt')
    while True:
        if guarded:
            if not parent:
                raise RuntimeError('概観画像の担当確認には Codex セッションが必要です')
            receipt.unlink(missing_ok=True)
            save(manifest, {'parent': parent, 'frames': packet.pop('frames', [])})
            packet['image_review_packet'] = str(manifest)
        print('CODEX_REACTIONS '+json.dumps(packet, ensure_ascii=False), flush=True)
        line = sys.stdin.readline()
        if not line:
            raise RuntimeError('反応の照合が中断されました')
        reply = json.loads(line)
        if reply.get('phase') != phase or reply.get('start') != a:
            if guarded:
                raise ValueError('画像確認の応答区間が一致しません')
            continue
        if guarded:
            if not receipt.is_file():
                raise RuntimeError('画像担当が概観画像を取得していません')
            sessions = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))/'sessions'
            worker_model(sessions, receipt.read_text(), parent)
        if 'preview' in reply:
            spans = reply['preview']
            if (not video or not isinstance(spans, list) or not spans
                    or any(not isinstance(span, list) or len(span)!=2
                           or not all(type(x) in (int,float) for x in span)
                           or not a <= span[0] < span[1] <= b for span in spans)):
                raise ValueError('映像の追加確認には今回の区間内の開始・終了秒を指定してください')
            extra = reaction_frames(info, folder, union(spans), 4, len(frames))
            frames.extend(extra)
            packet['frames'] = sorted(extra, key=lambda frame: frame['at'])
            continue
        result = reply.get('reactions')
        if not isinstance(result, list):
            if guarded:
                raise ValueError('画像確認結果が必要です')
            continue
        for item in result:
            if (item.get('text') not in labels or not isinstance(item.get('speaker'), str)
                    or not a <= item['start'] < item['end'] <= b
                    or ('anchor' in item and (not item['speaker'] or not item['start'] <= item['anchor'] < item['end']))):
                raise ValueError('反応の種類、話者または時刻が不正です')
        return result


def merge(turns, reactions, anchors):
    """Keep isolated reactions even outside a detected speech interval."""
    for item in reactions:
        name = item['speaker']
        matches = [t for t in turns if t['speaker'] == name and item['text'] in t['text']
                   and t['start'] < item['end'] and t['end'] > item['start']]
        if not matches:
            turn = dict(start=item['start'], end=item['end'], speaker=name,
                        text=item['text'], reaction=True, flags=[])
            turns.append(turn)
            matches.append(turn)
        if (name and 'anchor' in item and name not in anchors
                and any(t['start'] <= item['anchor'] < t['end'] for t in matches)
                and not any(item['anchor'] in times for times in anchors.values())):
            anchors[name] = [item['anchor']]
    turns.sort(key=lambda t: t['start'])
