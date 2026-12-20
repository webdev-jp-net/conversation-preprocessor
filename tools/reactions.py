"""Collect and verify nonverbal reactions against the original recording."""
import json
import math
import subprocess
import sys
from pathlib import Path

from drive_media import media
from relisten import playback
from transcribe import save, has_video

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
        candidates = state['candidates'][key]
        if candidates and key not in state['confirmed']:
            state['confirmed'][key] = inspect(base, info, folder, turns, a, b, 'confirm', candidates)
            save(checkpoint, state)
    return [reaction for items in state['confirmed'].values() for reaction in items]


def inspect(base, info, folder, turns, a, b, phase, candidates=None):
    sound = folder / 'reaction.wav'
    sound.write_bytes(playback(base, [(a, b)]))
    frames: list[Path] = []
    if has_video(base):
        for path in folder.glob('reaction-*.jpg'):
            path.unlink()
        # A sequence is necessary to distinguish a nod from a still head pose.
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', str(a), '-i',
                        media(info['source']), '-t', str(b-a), '-vf', 'fps=4:start_time=0',
                        '-start_number', '0', str(folder/'reaction-%03d.jpg')], check=True)
        frames = sorted(folder.glob('reaction-*.jpg'))
        if not frames:
            frame = folder/'reaction-000.jpg'
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', str(a), '-i',
                            media(info['source']), '-frames:v', '1', str(frame)], check=True)
            frames = [frame] if frame.is_file() else []
        if not frames:
            raise RuntimeError('反応確認用の映像がありません')
    labels = REACTIONS if frames else tuple(r for r in REACTIONS if r != '（うなずき）')
    packet = dict(phase=phase, start=a, end=b, audio=str(sound), audio_start=max(a, info['offset']),
                  frames=[{'at': a+i/4, 'path': str(path)} for i, path in enumerate(frames)],
                  labels=labels, candidates=candidates or [],
                  turns=[t for t in turns if t['start'] < b and t['end'] > a])
    while True:
        print('CODEX_REACTIONS '+json.dumps(packet, ensure_ascii=False), flush=True)
        line = sys.stdin.readline()
        if not line:
            raise RuntimeError('反応の照合が中断されました')
        reply = json.loads(line)
        if reply.get('phase') != phase or reply.get('start') != a:
            continue
        result = reply.get('reactions')
        if not isinstance(result, list):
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
