"""Local meeting transcription. All times are seconds from playback start."""
import tempfile
import argparse, hashlib, json, os, subprocess, unicodedata, wave
from pathlib import Path
from drive_media import media

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT/'runtime'
SPEECH = HOME/'.local/bin/speech'
DIALOGUE = 'haas-ja-v1.0-dialogue'
MODELS = ['haas-ja-v1.0', DIALOGUE]
ENV = dict(os.environ, HOME=str(HOME), SPEECH_NO_UPDATE_CHECK='1')
ENV.pop('GOOGLE_DRIVE_ACCESS_TOKEN', None)

def run(*args):
    return subprocess.check_output(list(map(str,args)),env=ENV,text=True)

def save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    tmp.replace(path)

def norm(s):
    return ''.join(c for c in unicodedata.normalize('NFKC',s).lower()
                   if unicodedata.category(c)[0] not in 'PZ' and not c.isspace())

def union(spans, join: float=0):
    out: list[tuple[float,float]] = []
    for a,b in sorted(spans):
        if out and a<=out[-1][1]+join:
            out[-1]=(out[-1][0],max(b,out[-1][1]))
        else:
            out.append((a,b))
    return out

AUDIO_JOIN = 1.2


def audio_groups(intervals):
    """Group (start, end, id) once, keeping original offsets for extraction."""
    group: list[tuple[float, float, object]] = []
    end = 0.0
    for item in sorted(intervals):
        if group and item[0] > end + AUDIO_JOIN:
            yield group
            group = []
        end = max(end, item[1]) if group else item[1]
        group.append(item)
    if group:
        yield group


def enhance_groups(out, intervals, clip, ff):
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        source = Path(tmp)/'group.wav'
        enhanced = Path(tmp)/'enhanced.wav'
        for group in audio_groups(intervals):
            start = group[0][0]
            clip(source, start, max(b for _,b,_ in group))
            run(SPEECH,'enhance','re-use','--device','cpu',source,'-o',enhanced)
            for a,b,i in group:
                ff('-ss',a-start,'-i',enhanced,'-t',b-a,out/'evidence'/f'{i:05}'/'clean.wav')
            enhanced.unlink()


def missing(spans, segments):
    gaps = list(spans)
    for x,y in union((s['start'],s['end']) for s in segments if norm(s['text'])):
        gaps=[p for a,b in gaps for p in [(a,min(b,x)),(max(a,y),b)] if p[1]>p[0]]
    return [(round(a,3),round(b,3)) for a,b in gaps]

def spoken(turn):
    """反応と画面共有の印を除いた、通常の発言かどうか。"""
    return not (turn.get('reaction') or turn.get('share'))

def stamp(t):
    h,r=divmod(round(t*1000),3600000)
    m,r=divmod(r,60000)
    return f'{h:02}:{m:02}:{r//1000:02},{r%1000:03}'

def cer(ref,hyp):
    x,y=norm(ref),norm(hyp)
    d=list(range(len(y)+1))
    for i,c in enumerate(x,1):
        row=[i]
        for j,k in enumerate(y,1):
            row.append(min(row[-1]+1,d[j]+1,d[j-1]+(c!=k)))
        d=row
    return d[-1]/max(len(x),1)

def has_video(base):
    source = base/'evidence/source.json'
    if not source.exists():
        return True  # Older video fixtures have no probe metadata.
    streams = json.loads(source.read_text())['streams']
    return any(s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic')
               for s in streams)


def process(args,out,log):
    models=MODELS[::-1] if args.audit else [DIALOGUE]
    if getattr(args,'resume_audio',False) and log.get('models') and not args.audit:
        models=log['models']
    if getattr(args, 'local_only', False):
        log['edition'] = '簡易版'
    src=args.video.resolve(strict=True)
    resume=getattr(args,"resume_audio",False)
    stream=None if resume else media(str(src))
    ev=out/'evidence'
    ev.mkdir(exist_ok=True)
    info=json.loads((ev/'source.json').read_text()) if resume else json.loads(run('ffprobe','-v','error','-show_streams','-show_format','-of','json',stream))
    info['format']['filename']=str(src)
    save(ev/'source.json',info)
    origin=float(info['format'].get('start_time',0))
    duration=float(info['format']['duration'])
    tracks=[s for s in info['streams'] if s['codec_type']=='audio']
    if not tracks: raise ValueError('音声なし')
    track=tracks[args.track]
    offset=float(track.get('start_time',origin))-origin
    log.update(source=str(src),track=track['index'],offset=offset,version=run(SPEECH,'--version').strip(),
               models=models, duration=duration, min_gap=0.1)
    def ff(*a):
        run('ffmpeg','-nostdin','-loglevel','error','-y',*a)
    wav=ev/'mono.wav'
    if not resume:
        ff('-i',stream,'-map',f"0:{track['index']}",'-ac',1,'-ar',16000,'-c:a','pcm_s16le',wav)
    with wave.open(str(wav)) as w:
        end=min(duration,offset+w.getnframes()/16000)
    def speech(file,*params):
        data=json.loads(run(SPEECH,*params,"--device","cpu","--format",'json',file))
        if data.get('error') or data.get('stop','complete')!='complete': raise RuntimeError(str(data))
        return data
    spans: list[tuple[float,float]]=[]
    for name,flags in [('default',[]),('100ms',['--min-speech-duration-ms',100])]:
        v=json.loads((ev/f'vad-{name}.json').read_text()) if resume else speech(wav,'vad','silero-vad',*flags)
        save(ev/f'vad-{name}.json',v)
        spans.extend((max(0,offset+r['start']),min(end,offset+r['end'])) for r in v['regions'])
    blocks: list[tuple[float,float]]=[]
    for a,b in union(spans):
        if blocks and b-blocks[-1][0]<22 and a-blocks[-1][1]<1.3:
            blocks[-1]=(blocks[-1][0],b)
        else:
            blocks.append((a,b))
    windows=[]
    for a,b in blocks:
        while b-a>24:
            windows.append((a,a+20))
            a+=20
        windows.append((a,b))
    log['windows']=windows
    words=json.loads(args.words.read_text()) if args.words else {}
    source_stat=src.stat()
    log['source_stat']=[source_stat.st_size,source_stat.st_mtime_ns]
    run_key=hashlib.sha256(json.dumps([source_stat.st_size,source_stat.st_mtime_ns,track['index'],log['version'],
             models,args.audit,words,windows],sort_keys=True).encode()).hexdigest()
    if any(i<0 or i>=len(windows) for i in args.repair_segments):
        raise ValueError('修正区間IDが範囲外です')
    if resume and args.previous_key!=run_key:
        raise ValueError('抽出済み音声の条件が異なります')
    log['run_key']=run_key
    save(out/'processing.json',log)
    rows: list[dict]=[]
    def clip(file,a,b,flt='anull'):
        ff('-ss',a-offset,'-i',wav,'-t',b-a,'-af',flt,file)
    def recognize(folder,file,condition,x,y,keywords=''):
        results=[]
        for model in ([DIALOGUE] if condition=='clean' else models):
            flags=['--keywords',keywords] if keywords else ['--timestamps']
            dest=folder/f'{condition}-{model}.json'
            data=speech(file,'asr',model,*flags)
            save(dest,data)
            segments=[dict(text=s['text'],start=round(max(x,x+s['start']),3),
                           end=round(min(y,x+s['end']),3)) for s in data.get('segments',[])]
            results.append(dict(model=model,condition=condition,start=x,end=y,
                text=data['text'],segments=segments,keywords=keywords,source=str(dest.relative_to(out))))
        return results
    for i,(a,b) in enumerate(windows):
        folder=ev/f'{i:05}'
        folder.mkdir(exist_ok=True)
        cached=folder/'review.json'
        if getattr(args,"previous_key",None)==run_key and cached.is_file():
            row=json.loads(cached.read_text())
            if (row.get('id')==i and row.get('start')==a and row.get('end')==b
                    and row.get('candidates') and all((out/c['source']).is_file() for c in row['candidates'])
                    and (not row.get('frame') or (out/row['frame']).is_file())):
                rows.append(row)
                continue
        left=max(0,offset,(windows[i-1][1]+a)/2 if i else 0)
        right=(b+windows[i+1][0])/2 if i+1<len(windows) else end
        lo,hi=max(left,a-.28),min(right,b+.28)
        raw=folder/'raw.wav'
        clip(raw,lo,hi)
        candidates=recognize(folder,raw,'raw',lo,hi)
        reasons=[]
        gaps=[]
        if args.audit:
            active=union((max(a,x),min(b,y)) for x,y in spans if x<b and y>a)
            gaps=[missing(active,c['segments']) for c in candidates]
            if any(y-x>=.1 for g in gaps for x,y in g): reasons.append('coverage')
        if len(candidates)>1 and norm(candidates[0]['text'])!=norm(candidates[1]['text']): reasons.append('disagreement')
        timeline=[]
        for src_idx in ((0,1) if len(candidates)>1 else ()):
            for seg in candidates[src_idx]['segments']:
                peers=[other for other in candidates[1-src_idx]['segments']
                       if min(seg['end'],other['end'])>max(seg['start'],other['start'])]
                if not peers or norm(seg['text'])!=norm(''.join(o['text'] for o in peers)):
                    timeline.append(dict(model=src_idx,segment=seg,overlap=peers))
        if timeline and 'disagreement' not in reasons and any(not t['overlap'] for t in timeline):
            reasons.append('alignment')
        if args.audit or str(i) in words: reasons.append('review')
        chosen=candidates[0]
        flags=[]
        if not norm(chosen['text']) or 'disagreement' in reasons or 'alignment' in reasons:
            flags.append('uncertain')
        if rows and norm(rows[-1]['text'])==norm(chosen['text']): flags.append('possible_duplicate')
        if any(s['end']<=s['start'] for s in chosen['segments']) or (rows and rows[-1]['end']>a):
            flags.append('timing')
        row=dict(id=i,start=a,end=b,text=chosen['text'],selected=chosen['source'],flags=flags,
                 alignment=timeline,reasons=reasons,gaps=gaps,candidates=candidates,frame=None,
                 frame_time=None)
        rows.append(row)
        save(folder/'review.json',row)
    log['pipeline']='two-pass'
    export_rows(out,rows,log,args)
    save(out/'processing.json',log)
    if args.initial_only:
        log["phase"]="primary"
        return
    if args.repair_segments:
        repair(out,rows,log,args,words,offset,end,ff,clip,recognize)
    log['phase']='review'
    export_rows(out,rows,log,args)


def export_rows(out,rows,log,args):
    md=[]; subs=[]
    for r in rows:
        t=('【要確認】' if r['flags'] else '')+(r['text'] or '［聞き取り不能］')
        start,stop=stamp(r['start']),stamp(r['end'])
        md.append(f'[{start}] {t}')
        subs.append(f"{r['id']+1}\n{start} --> {stop}\n{t}\n")
    (out/'transcript.md').write_text('\n\n'.join(md)+'\n')
    (out/'transcript.srt').write_text('\n'.join(subs))
    (out/'transcript.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
    log.update(review=[r['id'] for r in rows if r['flags']],reanalyzed=[r['id'] for r in rows if any(c['condition']=='clean' for c in r['candidates'])])
    if args.reference:
        ref=args.reference.read_text()
        log['cer']={'primary':cer(ref,''.join(r['candidates'][0]['text'] for r in rows)),
                    'final':cer(ref,''.join(r['text'] for r in rows))}

def repair(out,rows,log,args,words,offset,end,ff,clip,recognize):
    windows=log['windows']
    video = has_video(out)
    pending=set(args.repair_segments)-set(log['reanalyzed'])
    intervals=[(r['candidates'][0]['start'],r['candidates'][0]['end'],r['id'])
               for r in rows if r['id'] in pending]
    enhance_groups(out,intervals,clip,ff)
    for row in rows:
        i=row['id']
        if i in pending:
            a,b=windows[i]
            folder=out/'evidence'/f'{i:05}'
            raw=folder/'raw.wav'
            candidates=row['candidates']
            lo,hi=candidates[0]['start'],candidates[0]['end']
            left=max(0,offset,(windows[i-1][1]+a)/2 if i else 0)
            right=(b+windows[i+1][0])/2 if i+1<len(windows) else end
            if video:
                stream=media(log['source'])
                mid=(a+b)/2
                frame=folder/'frame.png'
                if frame.exists(): frame.unlink()
                ff('-ss',mid,'-i',stream,'-frames:v',1,frame)
                if not frame.is_file(): raise ValueError('映像フレームなし')
                row.update(frame=str(frame.relative_to(out)),frame_time=mid)
            gain=folder/'gain.wav'
            clip(gain,lo,hi,'dynaudnorm=f=150:g=5')
            clean=folder/'clean.wav'
            alt=folder/'shift.wav'
            x,y=max(left,a-.12),min(right,b+.48)
            clip(alt,x,y)
            for f,label,u,v in [(gain,'gain',lo,hi),(clean,'clean',lo,hi),(alt,'shift',x,y)]:
                candidates.extend(recognize(folder,f,label,u,v))
            if video and words.get(str(i)):
                candidates.extend(recognize(folder,raw,'screen',lo,hi,words[str(i)]))
            save(folder/'review.json',row)


def refresh_source(base, args):
    """Prepare the changed recording before retiring its previous processing data."""
    work = base.parent
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)/'initial'
        stage.mkdir()
        log = {'status':'running','source':str(args.video.resolve()),'device':'cpu'}
        args.previous_key = None
        process(args, stage, log)
        log['status']='complete'
        save(stage/'processing.json', log)
        # Retire only generated state. Leave source, output and listening samples alone.
        old = Path(tmp)/'old'
        old.mkdir()
        try:
            for name in ('draft','pending-audio.json','reactions.json','enhanced-dialogue','initial'):
                path = work/name
                if path.exists():
                    path.rename(old/name)
            stage.rename(base)
        except BaseException:
            for path in old.iterdir():
                path.rename(work/path.name)
            raise


def inherit_local(work, video, args):
    import shutil
    from quality import gate
    source = work/'local-only/initial'
    output = work.parent/'output'
    metadata = output/'metadata.json'
    if not metadata.is_file() or work.parent/json.loads(metadata.read_text())['initial'] != source:
        return False
    if not (source/'processing.json').is_file() or (work/'draft').exists():
        return False
    log = json.loads((source/'processing.json').read_text())
    info = json.loads((source/'evidence/source.json').read_text())
    tracks = [s['index'] for s in info['streams'] if s['codec_type'] == 'audio']
    stat = video.stat()
    if (log.get('source') != str(video) or log.get('source_stat') != [stat.st_size, stat.st_mtime_ns]
            or log.get('models') != [DIALOGUE] or log.get('track') != tracks[args.track]
            or log.get('status') != 'complete' or log.get('edition') != '簡易版'):
        return False
    if gate(source, output, args.reference, local_only=True):
        raise RuntimeError('簡易版と一次認識の対応を確認してください')
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)/'initial'
        shutil.copytree(source, stage)
        log.pop('edition')
        log['inherited_local'] = True
        save(stage/'processing.json', log)
        base = work/'initial'
        old = Path(tmp)/'previous'
        if base.exists():
            base.rename(old)
        try:
            stage.rename(base)
        except BaseException:
            if old.exists():
                old.rename(base)
            raise
    print('簡易版の一次認識と訂正済み発話を引き継ぎます', flush=True)
    return True


def complete(base, draft, dest, work, args):
    from improve import improve
    from supplement import supplied
    from series_dictionary import dictionary_path, read_dictionary, update_dictionary
    supplement = supplied(args.video, args.supplement) if args.speaker_review else None
    if not has_video(base):
        print('AUDIO_ONLY', flush=True)
    if args.local_only:
        from quality import gate, publish
        output = work.parent.parent/'output' if args.managed else base/'output'
        checklist = None
        shared = None
        if args.speaker_review:
            from local_checklist import Checklist
            catalog = output.is_relative_to(ROOT/'recordings') and len(output.relative_to(ROOT/'recordings').parts) == 3
            dictionary = dictionary_path(ROOT, output) if args.managed else None
            checklist = Checklist(catalog=catalog, dictionary=dictionary is not None)
            checklist.check('一次音声認識')
            if dictionary is not None:
                checklist.check('シリーズ辞書の全文参照', skipped=not read_dictionary(dictionary))
        improve(base,draft,dest,args.reference,reuse=draft==dest,prepare_only=True,
                speaker_review=args.speaker_review, local_only=True)
        if checklist:
            checklist.check('話者判定のための全文通読')
            checklist.check('話者判定結果の反映')
        with tempfile.TemporaryDirectory(dir=work) as temp:
            checked, summary = dest, None
            if checklist:
                from local_review import review
                checked = Path(temp)
                from screen_share import apply, judge

                def share(turns):
                    nonlocal shared
                    with tempfile.TemporaryDirectory(dir=work) as folder:
                        shared, marks = judge(base, turns, Path(folder))
                    return shared, apply(turns, marks)
                summary = review(dest, checked, supplement, check=checklist.check, dictionary=dictionary, share=share)
                checklist.require('申し送りの消し忘れ確認')
            if checklist:
                from local_quality_review import before_report
                code = before_report(base, checked, args.reference)
            else:
                code = gate(base, checked, args.reference, local_only=True)
            if not code:
                if checklist:
                    checklist.check('申し送りの消し忘れ確認')
                    checklist.check('成果物の機械検査')
                    checklist.require('成果物の出力')
                publish(base, checked, output, '簡易版', summary, screen_share=shared)
                print(output)
                if checklist:
                    from local_quality_review import completed
                    completed('成果物の更新')
                    checklist.check('成果物の出力')
                    if dictionary is not None:
                        checklist.require('シリーズ辞書の追加・訂正の確認と反映')
                        update_dictionary(dictionary)
                        checklist.check('シリーズ辞書の追加・訂正の確認と反映')
                    if catalog:
                        import csv
                        import sys
                        listing = subprocess.check_output([sys.executable, ROOT/'catalog/list_recordings.py'], text=True)
                        paths = {row['成果物'] for row in csv.DictReader(listing.splitlines(), delimiter='\t')}
                        if output.relative_to(ROOT).as_posix() not in paths:
                            raise RuntimeError('台帳から成果物を参照できません')
                    (output/'transcript.md').read_text(encoding='utf-8')
                    checklist.check(checklist.steps[-1])
            return code
    dictionary = dictionary_path(ROOT, work.parent/'output') if args.codex and args.speaker_review and args.managed else None
    if dictionary is not None:
        read_dictionary(dictionary)
    code=improve(base,draft,dest,args.reference,device=args.device,reuse=args.output is None,audit=args.audit,prepare_only=args.codex,
                 speaker_review=args.speaker_review)
    if not args.codex:
        return code
    from review import finish
    code = finish(base,dest if dest.is_dir() else draft,work,args.reference,scan_reactions=True, supplement=supplement)
    if not code and dictionary is not None:
        update_dictionary(dictionary)
    return code


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('video',type=Path)
    p.add_argument('output',type=Path,nargs='?')
    p.add_argument('--track',type=int,default=0)
    p.add_argument('--words',type=Path)
    p.add_argument('--reference',type=Path,help='検証素材専用の正解文')
    p.add_argument('--supplement',type=Path,help='任意の補助書き起こし')
    p.add_argument('--codex',action='store_true',help='Codex セッションから原録画照合と出力まで続行')
    p.add_argument('--repair-segments', type=int, nargs='+', default=[], help='全文確認後に再認識する区間ID')
    p.add_argument('--resume-audio',action='store_true')
    p.add_argument('--local-only',action='store_true',help='対話版で一次認識し、機械検査後に簡易版を出力')
    p.add_argument('--speaker-review', action='store_true', help='エージェントと対話して話者名を判定')
    p.add_argument('--audit',action='store_true')
    p.add_argument('--initial-only',action='store_true',help='診断用。初回認識のみ実行')
    p.add_argument('--device',default='cpu',help='追加の日本語認識モデル用デバイス')
    args=p.parse_args()
    if args.supplement and not args.speaker_review:
        p.error('--supplement は --speaker-review と併用してください')
    if args.speaker_review and not (args.codex or args.local_only):
        p.error('--speaker-review は --codex または --local-only と併用してください')
    if args.local_only:
        if args.codex or args.initial_only or args.repair_segments or args.audit:
            p.error('--local-only は --codex、--initial-only、--repair-segments、--audit と併用できません')
    if args.codex and (args.initial_only or args.output is not None):
        p.error('--codex は録画パスだけで実行してください')
    video=args.video.resolve(strict=True)
    if video.name == 'recording.drive.json' and not args.resume_audio:
        try:
            media(str(video))
        except (RuntimeError, ValueError, OSError, KeyError) as exc:
            p.error(f'Drive 接続前の確認に失敗しました。{exc}')
    managed = args.output is None
    args.managed = managed
    if managed:
        meeting = video.parent.parent if video.parent.name=='source' and (video.stem == 'recording' or video.name == 'recording.drive.json') else None
        work = meeting/'work' if meeting else ROOT/'recordings'/video.stem/'work'
        if args.local_only:
            work=work/'local-only'
        base=work/'initial'
        prior=json.loads((base/'processing.json').read_text()) if (base/'processing.json').is_file() else {}
        if prior.get('source') and Path(prior['source']).resolve()!=video:
            p.error('同名の別録画があります。出力先を指定してください')
        stat=video.stat()
        changed=prior.get('source_stat') and prior['source_stat']!=[stat.st_size,stat.st_mtime_ns]
        if (args.codex and args.speaker_review and not args.audit and not args.words
                and not args.repair_segments and not changed and prior.get('status') != 'complete'
                and inherit_local(work, video, args)):
            raise SystemExit(complete(base,work.parent/'output',work/'draft',work,args))
        if changed or (args.local_only and prior and prior.get("edition") != "簡易版"):
            if args.resume_audio:
                p.error('録画または認識条件が変更されているため以前の音声は再利用できません')
            refresh_source(base, args)
            if args.initial_only:
                from quality import gate
                raise SystemExit(gate(base,base,args.reference))
            raise SystemExit(complete(base,base,work/'draft',work,args))
        draft=work/'draft'
        if prior.get('inherited_local') and args.codex and not draft.exists():
            raise SystemExit(complete(base,work.parent/'output',draft,work,args))
        if prior.get('status')=='complete' and prior.get('pipeline')=='two-pass' and not draft.exists() and (
                prior.get('phase')=='primary' or args.resume_audio or args.repair_segments):
            args.resume_audio=True
        elif prior.get('status')=='complete':
            if args.repair_segments:
                p.error('既存の下書きは上書きできません')
            if args.words or args.initial_only or args.track or args.audit:
                p.error('条件を変更する場合は新しい出力先を指定してください')
            raise SystemExit(complete(base,draft if draft.exists() else base,draft,work,args))
        args.output=base
    out=args.output.resolve()
    dest=out.parent/'draft' if managed else out/'draft'
    if dest.exists():
        p.error('既存の下書きは上書きしません。別の出力先を指定してください')
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()) and not (out/'processing.json').exists():
        p.error('出力先には新しいフォルダを指定してください')
    prior = {}
    args.previous_key=None
    if (out/'processing.json').exists():
        prior=json.loads((out/'processing.json').read_text())
        args.previous_key=prior.get('run_key')
        if prior.get('source') and prior['source']!=str(args.video.resolve()):
            p.error('別の録画には新しい出力先を指定してください')
    if args.resume_audio:
        if not args.previous_key or not (out/'evidence/mono.wav').is_file():
            p.error('再開できる音声がありません')
        if prior.get('source_stat') != [video.stat().st_size,video.stat().st_mtime_ns]:
            p.error('録画が変更されています')
        log: dict=prior.copy()
        log['status']='running'
    else:
        log={'status':'running','source':str(args.video.resolve()),'device':'cpu'}
    save(out/'processing.json',log)
    try:
        process(args,out,log)
        log['status']='complete'
    except Exception as e:
        log.update(status='failed',error=str(e))
        raise
    finally:
        save(out/'processing.json',log)
    # Recognition success alone must never authorize release.
    from quality import gate
    if args.initial_only:
        raise SystemExit(gate(out,out,args.reference))
    raise SystemExit(complete(out,out,dest,out.parent,args))
