"""確かめた記録。聞いた区間と画面を見た区間を残し、記録のない判断を受け付けない。"""
import json

from quality import HEARD, UNKNOWN_SOUND, open_notes
from speakers import recording_tracks, voice_owners
from transcribe import has_video

LOG = 'checked.jsonl'
SILENT = ('物音', '無音')


def record(base, kind, start, end, **detail):
    with (base/LOG).open('a') as log:
        log.write(json.dumps(dict(kind=kind, start=start, end=end, **detail), ensure_ascii=False)+'\n')


def found(base, kind, turn):
    path = base/LOG
    entries = map(json.loads, path.read_text().splitlines()) if path.is_file() else ()
    return [entry for entry in entries
            if entry['kind'] == kind and entry['start'] < turn['end'] and turn['start'] < entry['end']]


def sole_voice(turn, spans, owners):
    """Return the one known person heard throughout this time, or an empty string."""
    voices = {v for a, b, v in spans if min(b, turn['end'])-max(a, turn['start']) > .1}
    return owners.get(voices.pop(), '') if len(voices) == 1 else ''


def check_speaker(base, part, spans, owners, *, final):
    """Refuse a name or a blank that neither the voice nor a look at the recording supports."""
    voice = sole_voice(part, spans, owners)
    if part['speaker'] and part['speaker'] == voice:
        return
    if not part['speaker'] and voice:
        raise ValueError(f"{part['start']}秒からの声は、声の識別で{voice}と分かっています")
    if not part['speaker'] and not final:
        return
    if has_video(base) and not found(base, 'seen', part):
        raise ValueError(f"{part['start']}秒からの話者は、声の識別だけでは決まりません。partial_view.py で画面を見てください")


def check_parts(base, turns, line, parts):
    """Refuse a decision about one line unless the work it claims is on record."""
    old = turns[line-1]
    doubts = {note['category'] for note in open_notes(old)}
    heard = found(base, 'heard', old)
    claims = [note for part in parts for note in part.get('notes', [])
              if note['detail'].startswith(HEARD) and note not in old.get('notes', [])]
    if (old['text'] == UNKNOWN_SOUND or '本文・辞書' in doubts
            or any(note['category'] == '本文・辞書' for note in claims)) and not heard:
        raise ValueError(f'{line}行目は、まだ聞いた記録がありません。partial_listen.py で聞いてください')
    if not parts and any(entry['sound'] not in SILENT for entry in heard):
        raise ValueError(f'{line}行目は言葉が聞こえています。取り除けません')
    if old.get('speaker') and not old.get('flags') and not doubts & {'話者', '区切り'} and all(
            part['speaker'] == old['speaker'] for part in parts):
        return
    spans, owners = recording_tracks(base), voice_owners(turns)
    for part in parts:
        check_speaker(base, part, spans, owners, final=True)
