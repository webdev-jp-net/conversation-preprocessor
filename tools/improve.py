"""Prepare or replace the working draft."""
import argparse
import json
import tempfile
from pathlib import Path
from quality import install_tree, check, gate, render, rows
from relisten import recognize
from speakers import recording_tracks, review_speakers, revise_speakers, speaker_draft
from transcribe import MODELS, save, union

PENDING = '原音照合待ち'
PER_TURN = ('聞き直し','話者未確認','重複候補')
PER_GROUP = ('区間内の脱落候補','発話交替の欠落','発話欠落・対応ずれ')


def targets(issues, turns):
    ids = {n for key in PER_TURN for n in issues.get(key,[])}
    groups = {i for key in PER_GROUP for i in issues.get(key,[])}
    ids.update(n for n,t in enumerate(turns,1) if t.get('segment') in groups)
    return sorted(ids)


def write_draft(dest, turns):
    md,srt=render(turns)
    (dest/'transcript.jsonl').write_text(''.join(json.dumps(t,ensure_ascii=False)+'\n' for t in turns))
    (dest/'transcript.md').write_text(md)
    (dest/'transcript.srt').write_text(srt)


def restore_missing(original, turns):
    """Reinsert missing whole intervals for review without inventing a speaker."""
    present={t.get('segment') for t in turns if not t.get('reaction')}
    for r in original:
        if r['id'] in present or any(t['start']<r['end'] and r['start']<t['end'] for t in turns if not t.get('reaction')):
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
    occupied=union((t['start'],t['end']) for t in turns if not t.get('reaction'))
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


def improve(base, draft, dest, reference=None, infer=recognize, device='cpu', reuse=False,audit=False,prepare_only=False, speaker_review=False, local_only=False):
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
        if speaker_review and local_only:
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
            missing = [t for t in turns if 'voice' not in t and not t.get('reaction')]
            if missing:
                spans = recording_tracks(base)
                for turn in missing:
                    voices = {v for a, b, v in spans if a < turn['end'] and turn['start'] < b}
                    turn['voice'] = next(iter(voices)) if len(voices) == 1 else ''
            review_speakers(turns, anchors, Path(td), local_only=local_only)
        save(stage/'speakers.json',anchors)
        write_draft(stage,turns)
        ids=[] if prepare_only else targets(check(base,stage,reference),turns)
        # Keep the original reading until Codex compares the alternatives with the recording.
        by_id={row['id']:row for row in original}
        for n in ids:
            t=turns[n-1]
            interval=[t['start'],t['end']]
            if t.get('recognized_interval',interval)!=interval:
                t.pop('alternatives',None)
            if t.get('alternatives'):
                continue
            row=by_id.get(t.get('segment'))
            if row and interval==[row['start'],row['end']]:
                t['alternatives']=[{k:c[k] for k in ('model','condition','text')}
                                   for c in row.get('candidates',[])
                                   if all(k in c for k in ('model','condition','text'))]
                t['recognized_interval']=interval
        pending=[n for n in ids if not turns[n-1].get('alternatives') and not turns[n-1].get('reaction')]
        if pending:
            for n,model,kind,text in infer(base,turns,pending,'close',MODELS if audit else MODELS[:1],device):
                t=turns[n-1]
                t['recognized_interval']=[t['start'],t['end']]
                t.setdefault('alternatives',[]).append(dict(model=model,condition=kind,text=text))
        if ids:
            write_draft(stage,turns)
        if reuse and draft!=base and turns==rows(draft/'transcript.jsonl') and speakers.exists() and anchors==json.loads(speakers.read_text()) and all(
                (draft/name).exists() and (draft/name).read_bytes()==(stage/name).read_bytes()
                for name in ['transcript.md','transcript.srt']):
            if not prepare_only:
                print(draft)
            return 0 if prepare_only else gate(base,draft,reference)
        if replace:
            install_tree(stage, dest, 'draft')
        else:
            stage.rename(dest)
        if not prepare_only:
            print(dest)
    return 0 if prepare_only else gate(base,dest,reference)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('base',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--draft',type=Path)
    parser.add_argument('--reference',type=Path)
    parser.add_argument('--device',default='cpu')
    args=parser.parse_args()
    raise SystemExit(improve(args.base,args.draft or args.base,args.dest,args.reference,device=args.device))
