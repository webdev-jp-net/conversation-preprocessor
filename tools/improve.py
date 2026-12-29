"""Prepare or replace the working draft."""
import json
import tempfile
from pathlib import Path
from quality import install_tree, write_draft, rows
from speakers import recording_tracks, review_speakers, revise_speakers, speaker_draft
from transcribe import save, spoken, union

PENDING = '原音照合待ち'
PER_TURN = ('聞き直し','話者未確認','重複候補')
PER_GROUP = ('区間内の脱落候補','発話交替の欠落','発話欠落・対応ずれ')


def targets(issues, turns):
    ids = {n for key in PER_TURN for n in issues.get(key,[])}
    groups = {i for key in PER_GROUP for i in issues.get(key,[])}
    ids.update(n for n,t in enumerate(turns,1) if t.get('segment') in groups)
    return sorted(ids)


def restore_missing(original, turns):
    """Reinsert missing whole intervals for review without inventing a speaker."""
    present={t.get('segment') for t in turns if spoken(t)}
    for r in original:
        if r['id'] in present or any(t['start']<r['end'] and r['start']<t['end'] for t in turns if spoken(t)):
            continue
        turns.append(dict(segment=r['id'],start=r['start'],end=r['end'],speaker='',
                          text=r['text'],flags=[PENDING]))
    turns.sort(key=lambda t:t['start'])


def restore_gaps(base, original, turns):
    offset=json.loads((base/'processing.json').read_text())['offset']
    speech: list[tuple[float,float]]=[]
    for label in ('default','100ms'):
        vad=json.loads((base/'evidence'/f'vad-{label}.json').read_text())
        speech.extend((offset+r['start'],offset+r['end']) for r in vad['regions'])
    occupied=union((t['start'],t['end']) for t in turns if spoken(t))
    for start,end in union(speech):
        for row in original:
            a,b=max(start,row['start']),min(end,row['end'])
            if b-a<.09999:
                continue
            for x,y in occupied:
                if x>=b:
                    break
                if y<=a:
                    continue
                if x-a>=.09999:
                    turns.append(dict(segment=row['id'],start=a,end=x,speaker='',
                                      text='［未収録］',flags=['gap']))
                a=max(a,y)
            if b-a>=.09999:
                turns.append(dict(segment=row['id'],start=a,end=b,speaker='',
                                  text='［未収録］',flags=['gap']))
    turns.sort(key=lambda t:t['start'])


def improve(base, draft, dest, *, reuse=False, speaker_review=False):
    replace = reuse and dest == draft == base.parent/'draft' and base.name == 'initial'
    if dest.exists() and not replace:
        raise FileExistsError(dest)
    original=rows(base/'transcript.jsonl')
    if draft==base:
        turns,anchors=speaker_draft(base,original)
    else:
        turns=rows(draft/'transcript.jsonl')
        speakers=draft/'speakers.json'
        anchors=json.loads(speakers.read_text()) if speakers.exists() else {}
    restore_missing(original,turns)
    if draft!=base:
        if speaker_review:
            for turn in turns:
                if turn.get('speaker_hint') or turn.get('speaker') == turn.get('voice'):
                    turn['speaker'] = ''
            anchors = {name: times for name, times in anchors.items() if times}
        restore_gaps(base,original,turns)
        revise_speakers(base,turns,anchors)
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        stage=Path(td)/'draft'
        stage.mkdir()
        if speaker_review:
            missing = [t for t in turns if 'voice' not in t and spoken(t)]
            if missing:
                spans = recording_tracks(base)
                for turn in missing:
                    voices = {v for a, b, v in spans if a < turn['end'] and turn['start'] < b}
                    turn['voice'] = next(iter(voices)) if len(voices) == 1 else ''
            review_speakers(turns, anchors)
        save(stage/'speakers.json',anchors)
        write_draft(stage,turns)
        if reuse and draft!=base and turns==rows(draft/'transcript.jsonl') and speakers.exists() and anchors==json.loads(speakers.read_text()) and all(
                (draft/name).exists() and (draft/name).read_bytes()==(stage/name).read_bytes()
                for name in ['transcript.md','transcript.srt']):
            return
        if replace:
            install_tree(stage, dest, 'draft')
        else:
            stage.rename(dest)
