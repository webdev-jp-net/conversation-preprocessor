"""Match a fixed recording-specific listening sample by time and speaker."""
from pathlib import Path
import argparse
import json
from transcribe import norm, cer


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def samples_for(source):
    # Only load references explicitly scoped to this recording's own workspace.
    source=Path(source).resolve()
    if source.parent.name!='source' or source.name!='recording.mp4':
        return []
    return [r for path in sorted((source.parent.parent/'work').glob('*-sample.jsonl'))
            for r in rows(path)]


def compare(sample, turns):
    problems: dict[str,list] = {}

    used: set[int]=set()
    matched=exact=edits=chars=0
    for ref in sample:
        t=ref['at']
        candidates=[i for i,r in enumerate(turns) if i not in used and
                    r['start']<=t<r['end'] and r['speaker']==ref['speaker'] and not r.get('share')]
        expected=norm(ref['text'])
        if not expected:
            raise ValueError(ref)
        chars+=len(expected)
        if len(candidates)!=1:
            active=[n for n,r in enumerate(turns,1) if r['start']<=t<r['end']]
            if active:
                problems.setdefault('照合話者の不一致',[]).extend(active)
            else:
                problems.setdefault('照合時刻の欠落',[]).append(t)
            edits+=len(expected)
            continue
        matched+=1
        i=candidates[0]
        used.add(i)
        actual=norm(turns[i]['text'])
        if actual!=expected:
            problems.setdefault('照合本文の不一致',[]).append(i+1)
        exact+=actual==expected
        edits+=round(cer(expected,actual)*len(expected))
    return problems, dict(count=len(sample),speaker_time_matches=matched,exact=exact,edits=edits,chars=chars)


def score(sample,turns):
    return compare(sample,turns)[1]


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('sample',type=Path)
    p.add_argument('versions',type=Path,nargs='+')
    args=p.parse_args()
    for version in args.versions:
        print(version.name,score(rows(args.sample),rows(version/'transcript.jsonl')))
