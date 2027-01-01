"""確かめた記録の台帳。聞いた結果を残して同じ区間を二度聞かせず、記録のない判断を受け付けない。"""
import json
import threading

from quality import HEARD, NOT_A_NAME, UNKNOWN_SOUND, open_notes, refuse_claims
from reactions import REACTIONS
from speakers import recording_tracks, voice_owners
from transcribe import cer, has_video, norm

LOG = 'checked.jsonl'
SILENT = ('物音', '無音')
SOLO = .5  # 1人だけの声がこの秒数続けば、その人の発言があるとみなす
UNLIKE = .3  # 聞こえた音との文字の違いがこの割合を超えた本文は、文脈で決めたものとみなす
WRITING = threading.Lock()


def record(base, kind, start, end, **detail):
    with WRITING, (base/LOG).open('a') as log:
        log.write(json.dumps(dict(kind=kind, start=start, end=end, **detail), ensure_ascii=False)+'\n')


def entries(base, *kinds):
    path = base/LOG
    lines = path.read_text().splitlines() if path.is_file() else ()
    return [entry for entry in map(json.loads, lines) if entry['kind'] in kinds]


def found(base, kind, turn):
    return [entry for entry in entries(base, kind) if entry['start'] < turn['end'] and turn['start'] < entry['end']]


def same(entry, start, end):
    return round(entry['start'], 3) == round(start, 3) and round(entry['end'], 3) == round(end, 3)


def last(base, kind, start, end):
    """Return the newest entry for exactly this interval."""
    return next((entry for entry in reversed(entries(base, kind)) if same(entry, start, end)), None)


def heard_before(base, start, end):
    """Return the kept words for exactly this interval; older entries without words do not count."""
    return next((entry for entry in reversed(entries(base, 'heard')) if 'text' in entry and same(entry, start, end)), None)


def earlier(base, turn):
    """Show what overlapping intervals sounded like. Only a reader may use these, never a program."""
    return [dict(start=entry['start'], end=entry['end'], text=entry['text'])
            for entry in found(base, 'heard', turn) if 'text' in entry]


def context_note(heard):
    return dict(category='本文・辞書', detail=f'{HEARD}。聞こえた音は「{heard}」。本文は文脈による')


def unlike(said, heard):
    """Tell whether the written words were decided by context rather than by the sound."""
    for reaction in REACTIONS:
        said = said.replace(reaction, '')
    return bool(norm(said)) and cer(heard, said) > UNLIKE


def totals(base):
    """Count what the hearing cost, so that every call is accounted for."""
    asked, heard = entries(base, 'asked'), [e for e in entries(base, 'heard') if 'text' in e]
    retries = sum(entry['retry'] for entry in asked)
    settled = [entry['how'] for entry in entries(base, 'settled')]
    return dict(places=len(heard), calls=len(asked), retries=retries, lost=len(asked)-retries-len(heard),
                reused=len(entries(base, 'reused')), context=settled.count('context'), match=settled.count('match'),
                again=settled.count('again'), voices=len(entries(base, 'voice')),
                requests=[entry['request'] for entry in heard if entry.get('request')])


def sole_voice(turn, spans, owners):
    """Return the one known person heard throughout this time, or an empty string."""
    enough = min(.1, (turn['end']-turn['start'])/2)
    voices = {v for a, b, v in spans if min(b, turn['end'])-max(a, turn['start']) > enough}
    return owners.get(voices.pop(), '') if len(voices) == 1 else ''


def solo_voices(turn, spans, owners):
    """Return who is heard alone, and when, for long enough to have said something in this line."""
    inside = [(max(a, turn['start']), min(b, turn['end']), owners.get(v)) for a, b, v in spans
              if a < turn['end'] and turn['start'] < b]
    cuts = sorted({at for a, b, _ in inside for at in (a, b)})
    alone: list[list] = []
    for a, b in zip(cuts, cuts[1:]):
        names = [name for x, y, name in inside if x <= a and b <= y]
        if len(names) == 1 and names[0]:
            if alone and alone[-1][1] == a and alone[-1][2] == names[0]:
                alone[-1][1] = b
            else:
                alone.append([a, b, names[0]])
    return [(a, b, name) for a, b, name in alone if b-a >= SOLO]


def check_voices(base, turn, parts, spans, owners):
    """Refuse a division that gives one person's own voice to somebody else."""
    for a, b, name in solo_voices(turn, spans, owners):
        part = max(parts, key=lambda p: min(b, p['end'])-max(a, p['start']))
        if part['speaker'] and part['speaker'] != name and not found(base, 'seen', part):
            raise ValueError(f'{a:.2f}〜{b:.2f}秒は{name}だけの声です。{name}の発言を分けてください。'
                             '聞き取り結果に対応する言葉がなければ、その部分の text を null にしてください')


def needs_look(base, part, spans, owners):
    """Tell whether the voice leaves this speaker open, so that someone has to decide it."""
    voice = sole_voice(part, spans, owners)
    if part['speaker'] and part['speaker'] == voice:
        return False
    return has_video(base) or bool(voice and not part['speaker'])


def check_speaker(base, part, spans, owners, *, final):
    """Refuse an answer without a name, and bring up the picture that shows who was speaking."""
    from speaker_look import look

    voice = sole_voice(part, spans, owners)
    if not part['speaker'] and voice:
        raise ValueError(f"{part['start']}秒からの声は、声の識別で{voice}と分かっています")
    if not final or not part['speaker'] and not has_video(base):
        return
    if part['speaker'] and not NOT_A_NAME.search(part['speaker']):
        return
    raise ValueError(f"{part['start']}秒からの話者を答えてください。空欄や「不明」では進めません。"
                     f'画面を出しました。開いて、映っている人と前後の会話から1人に決めてください: {look(base, part)}')


def unsupported_names(base, turns):
    """Return the lines without words whose speaker neither the voice nor a look at the recording supports."""
    named = [(n, t) for n, t in enumerate(turns, 1) if t['text'] == UNKNOWN_SOUND and (t.get('speaker') or t.get('speakers'))]
    if not named:
        return []
    spans, owners = recording_tracks(base), voice_owners([t for t in turns if t['text'] != UNKNOWN_SOUND])
    return [n for n, t in named if not found(base, 'seen', t)
            and (t.get('speakers') or sole_voice(t, spans, owners) != t['speaker'])]


def check_parts(base, turns, line, parts):
    """Refuse a decision about one line unless the work it claims is on record."""
    old = turns[line-1]
    doubts = {note['category'] for note in open_notes(old)}
    heard = found(base, 'heard', old)
    for part in parts:
        refuse_claims(part.get('notes', []), old.get('notes', []))
    if '本文・辞書' in doubts and not heard:
        raise ValueError(f'{line}行目の言葉の疑いは、partial_listen_all.py で片づけてください')
    if old['text'] == UNKNOWN_SOUND and not heard:
        raise ValueError(f'{line}行目は、まだ聞いた記録がありません。partial_listen_all.py で聞いてください')
    if not parts and any(entry['sound'] not in SILENT for entry in heard):
        raise ValueError(f'{line}行目は言葉が聞こえています。取り除けません')
    # 言葉のない行に先に付けた名前は、話者の検査を省く理由にしない。
    if old['text'] != UNKNOWN_SOUND and old.get('speaker') and not old.get('flags') and not doubts & {'話者', '区切り'} and all(
            part['speaker'] == old['speaker'] for part in parts):
        return
    spans, owners = recording_tracks(base), voice_owners(turns)
    for part in parts:
        check_speaker(base, part, spans, owners, final=True)


def settle_speaker(turn):
    """Mark a line whose speaker neither the picture nor the voice could decide."""
    if not turn['speaker'] and not any(note['category'] == '話者' for note in turn.get('notes', [])):
        turn['notes'] = [*turn.get('notes', []), dict(category='話者', detail=f'{HEARD}。画面と声では決まらない')]
