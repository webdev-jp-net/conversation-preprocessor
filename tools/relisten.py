"""Local, per-turn recognition under independent acoustic conditions."""
import hashlib
import json
import tempfile
from pathlib import Path
from drive_media import media

from transcribe import AUDIO_JOIN, DIALOGUE, union, SPEECH, run, audio_groups

SECONDARY = 'qwen3-asr-1.7b'
CONDITIONS = {
    'close': (.06, 'anull'),
    'slow': (.35, 'highpass=f=100,acompressor=threshold=0.015:ratio=4:attack=3:release=100:makeup=10,alimiter=limit=0.95'),
    'context': (.8, 'highpass=f=80,lowpass=f=7600,dynaudnorm=f=100:g=3'),
}


def recognize(base: Path, turns, ids, condition, models, device='cpu'):
    pad, filters = CONDITIONS[condition]
    offset = json.loads((base/'processing.json').read_text())['offset']
    wav = base/'evidence/mono.wav'
    with tempfile.TemporaryDirectory() as tmp:
        clips = []
        intervals = [(turns[n-1]['start']-offset,turns[n-1]['end']-offset,n)
                     for n in dict.fromkeys(ids)]
        groups = audio_groups(intervals) if filters != 'anull' else ([i] for i in intervals)
        for group in groups:
            origin = max(0,group[0][0]-pad)
            source = wav
            if len(group)>1:
                source = Path(tmp)/'filtered.wav'
                run('ffmpeg','-y','-v','error','-ss',origin,'-i',wav,
                    '-t',max(b for _,b,_ in group)+pad-origin,'-af',filters,source)
            for a,b,n in group:
                start=max(0,a-pad)
                path=Path(tmp)/f'{n}.wav'
                effects=filters if source==wav else 'anull'
                if condition=='slow':
                    effects+=',atempo=0.88'
                run('ffmpeg','-v','error','-ss',start if source==wav else start-origin,
                    '-t',b+pad-start,'-i',source,'-af',effects,path)
                clips.append(path)
        for model in models:
            flags = ['--language','ja'] if model == SECONDARY else []
            for j in range(0,len(clips),20):
                batch = clips[j:j+20]
                lines = run(SPEECH,'asr',model,'--device',device if model==SECONDARY else 'cpu','--format','json',*flags,*batch)
                for path,line in zip(batch,lines.splitlines(),strict=True):
                    result = json.loads(line)
                    if result['file']!=str(path) or result['stop']!='complete':
                        raise RuntimeError(f'{model} {path.stem}')
                    yield int(path.stem), model, condition, result['text']


def unresolved_plan(turns, issues, duration):
    """Plan once across both reasons and preserve the source turn numbers."""
    ids = set(issues.get('聞き直し', ())) | set(issues.get('話者未確認', ()))
    intervals = [(turns[n-1]['start'], turns[n-1]['end'], n) for n in ids]
    return [dict(start=max(0, group[0][0]-.6),
                 end=min(duration, max(b for _,b,_ in group)+.6),
                 turns=[n for _,_,n in group])
            for group in audio_groups(intervals)]


def enhanced_dialogue(base, info, a, b):
    """One RE-USE pass per audio range. Reuse the clip and transcript on resume."""
    wav=base/'evidence/mono.wav'
    start=max(a,info['offset'])
    if not start < b <= info['duration']:
        raise ValueError((a,b))
    key=json.dumps([info.get('run_key'),wav.stat().st_mtime_ns,start,b,DIALOGUE])
    folder=base.parent/'enhanced-dialogue'/hashlib.sha256(key.encode()).hexdigest()
    folder.mkdir(parents=True,exist_ok=True)
    clean=folder/'enhanced.wav'
    result=folder/'dialogue.json'
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        raw=Path(tmp)/'raw.wav'
        if not clean.exists():
            run('ffmpeg','-v','error','-ss',start-info['offset'],'-i',wav,'-t',b-start,raw)
            enhanced=Path(tmp)/'enhanced.wav'
            run(SPEECH,'enhance','re-use','--device','cpu',raw,'-o',enhanced)
            enhanced.replace(clean)
        if not result.exists():
            data=json.loads(run(SPEECH,'asr',DIALOGUE,'--device','cpu','--format','json',clean))
            if data.get('stop')!='complete':
                raise RuntimeError(f'{DIALOGUE} {start}-{b}')
            candidate=Path(tmp)/'dialogue.json'
            candidate.write_text(json.dumps(dict(model=DIALOGUE,start=start,end=b,
                audio=str(clean.resolve()),text=data['text']),ensure_ascii=False))
            candidate.replace(result)
    return json.loads(result.read_text())


def playback(base: Path, intervals, slow=False):
    """Read original MP4 audio at playback times, including gaps missed by VAD."""
    import io
    import subprocess
    import wave

    info = json.loads((base/'processing.json').read_text())
    pcm = bytearray()
    rate = 12000
    for a,b in intervals:
        if not 0 <= a < b <= info['duration']:
            raise ValueError((a,b))
        if pcm:
            pcm.extend(bytes(rate))
        filters = 'highpass=f=90,acompressor=threshold=0.012:ratio=4:makeup=8,alimiter=limit=0.95,atempo=0.82' if slow else 'anull'
        start=max(a,info['offset'])
        if start >= b:
            continue
        pcm.extend(subprocess.check_output(['ffmpeg','-nostdin','-v','error','-ss',str(start),
            '-i',media(info['source']),'-map',f"0:{info['track']}",'-t',str(b-start),
            '-af',filters,'-ar',str(rate),'-ac','1','-f','s16le','-']))
    buf=io.BytesIO()
    with wave.open(buf,'wb') as out:
        out.setparams((1,2,rate,0,'NONE','not compressed'))
        out.writeframes(bytes(pcm))
    return buf.getvalue()


if __name__=='__main__':
    import argparse
    import base64
    parser=argparse.ArgumentParser()
    parser.add_argument('base',type=Path)
    parser.add_argument('intervals',type=float,nargs='*')
    parser.add_argument('--draft',type=Path)
    parser.add_argument('--turns',type=int,nargs='+')
    parser.add_argument('--slow',action='store_true')
    parser.add_argument('--unresolved',action='store_true',help='聞き直しと話者未確認をまとめて処理')
    parser.add_argument('--plan',action='store_true',help='統合結果だけを表示')
    parser.add_argument('--enhance-dialogue',action='store_true')
    args=parser.parse_args()
    if args.enhance_dialogue and (not args.unresolved or args.slow or args.plan):
        parser.error('--enhance-dialogue は --unresolved と組み合わせてください')
    if args.plan and not args.unresolved:
        parser.error('--plan には --unresolved が必要です')
    if args.unresolved:
        from quality import check, rows
        if not args.draft or args.intervals or args.turns:
            parser.error('--unresolved は --draft と一緒に使い、区間指定は省略してください')
        turns=rows(args.draft/'transcript.jsonl')
        duration=json.loads((args.base/'processing.json').read_text())['duration']
        plan=unresolved_plan(turns,check(args.base,args.draft),duration)
        if args.plan or not plan:
            print(json.dumps(plan))
            raise SystemExit(0)
        if args.enhance_dialogue:
            info=json.loads((args.base/'processing.json').read_text())
            for item in plan:
                record=enhanced_dialogue(args.base,info,item['start'],item['end'])
                print(json.dumps(dict(record,turns=item['turns']),ensure_ascii=False),flush=True)
            raise SystemExit(0)
        for item in plan:
            args.intervals.extend([item['start'],item['end']])
    if args.turns:
        if not args.draft or args.intervals:
            parser.error('発言番号と下書きを指定してください')
        turns=[json.loads(line) for line in (args.draft/'transcript.jsonl').read_text().splitlines()]
        duration=json.loads((args.base/'processing.json').read_text())['duration']
        for n in args.turns:
            if not 1<=n<=len(turns):
                parser.error(f'発言番号が範囲外です {n}')
            turn=turns[n-1]
            args.intervals.extend([max(0,turn['start']-.65),min(duration,turn['end']+.65)])
    if not args.intervals or len(args.intervals)%2:
        parser.error('開始秒、終了秒を組にしてください')
    ranges=list(zip(args.intervals[::2],args.intervals[1::2]))
    if args.slow and not args.unresolved:
        ranges=union(ranges,join=0 if args.turns else AUDIO_JOIN)
    print(base64.b64encode(playback(args.base,ranges,args.slow)).decode())
