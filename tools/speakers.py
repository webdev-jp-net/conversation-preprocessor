"""Match recording-wide voice tracks to recurring Meet nameplates."""
import json
import re
import subprocess
import shutil
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from drive_media import media
from quality import SPEAKER_PENDING
from review_pages import pages

from transcribe import HOME, SPEECH, run, has_video, spoken


def tracks(rttm, offset):
    spans = []
    for line in rttm.splitlines():
        fields = line.split()
        if fields and fields[0] == 'SPEAKER':
            start = float(fields[3]) + offset
            spans.append((start, start + float(fields[4]), fields[7]))
    return sorted(spans)


def read_labels(source, spans):
    source=media(source)
    model=HOME/'cache/tessdata/jpn.traineddata'
    if not model.is_file() or not shutil.which('tesseract'):
        return vision_labels(source)
    # Sample the nameplate during speech and through the camera switch.
    wanted={i+d for a,b,_ in spans if b-a>=1 for i in range(int(a),int(b)+1)
            if a<i+.5<b for d in range(5)}
    crop='fps=1:start_time=0,crop=iw*220/1920:ih*42/1080:iw*18/1920:ih*1020/1080,scale=880:168,format=gray,negate'
    result=[]
    with tempfile.TemporaryDirectory() as td:
        batch: list[Path]=[]
        def recognize():
            listing=Path(td)/'images.txt'
            listing.write_text(''.join(str(img)+'\n' for img in batch))
            data=subprocess.check_output(['tesseract',listing,'stdout','--tessdata-dir',
                model.parent,'-l','jpn','--psm','7','-c','tessedit_create_tsv=1'],text=True,stderr=subprocess.PIPE)
            pages: dict[int,list[str]]=defaultdict(list)
            for line in data.splitlines():
                fields=line.split('\t',11)
                if len(fields)==12 and fields[0]=='5':
                    pages[int(fields[1])-1].append(fields[-1])
            for idx,words in pages.items():
                name=''.join(words).strip(' 。・')
                if name:
                    result.append(f'{batch[idx].stem} {name}')
            for img in batch:
                img.unlink()
            batch.clear()
        with subprocess.Popen(['ffmpeg','-nostdin','-loglevel','error','-i',source,
                               '-vf',crop,'-f','rawvideo','-'],stdout=subprocess.PIPE) as video:
            assert video.stdout is not None
            second=0
            while frame:=video.stdout.read(880*168):
                if second in wanted:
                    path=Path(td)/f'{second}.pgm'
                    path.write_bytes(b'P5\n880 168\n255\n'+frame)
                    batch.append(path)
                    if len(batch)==32:
                        recognize()
                second+=1
            if video.wait():
                raise RuntimeError('表示名の映像を取得できません')
            if batch:
                recognize()
    return '\n'.join(result)


def vision_labels(source):
    crop = 'fps=1:start_time=0,crop=iw/6:ih/14:iw/128:ih-oh,scale=640:154,format=gray'
    with subprocess.Popen(['ffmpeg','-nostdin','-loglevel','error','-i',source,
                           '-vf',crop,'-f','rawvideo','-'], stdout=subprocess.PIPE) as frames:
        assert frames.stdout is not None
        try:
            data = subprocess.check_output(['swift','-module-cache-path',HOME/'cache/swift',
                                            Path(__file__).with_name('labels.swift')],
                                           stdin=frames.stdout, text=True)
        finally:
            frames.stdout.close()
        if frames.wait():
            raise RuntimeError('表示名の映像を取得できません')
    return data


def labels(data):
    names = {}
    for line in data.splitlines():
        second, _, name = line.partition(' ')
        name = name.strip()
        if re.search(r'(.)\1\1',name):
            continue
        if re.fullmatch(r'[一-龥々ぁ-んァ-ヶーA-Za-z][一-龥々ぁ-んァ-ヶーA-Za-z .　-]{1,30}',name):
            names[int(second)] = name
    return names


def associate(spans, names):
    # Estimate the camera-switch delay using only isolated speech.
    samples = [(i, voice, a) for a,b,voice in spans if b-a >= 1
               for i in range(int(a), int(b)+1) if a < i+.5 < b
               and not any(x <= i+.5 <= y and other != voice for x,y,other in spans)]
    counts=Counter(names.values())
    names={i:name for i,name in names.items() if counts[name]>=4}
    best = {}
    best_score = 0
    for delay in range(5):
        votes = Counter((voice,names[i+delay]) for i,voice,_ in samples if i+delay in names)
        matches = {}
        score = 0
        for (voice,name),count in votes.items():
            by_voice = sum(n for (v,_),n in votes.items() if v == voice)
            by_name = sum(n for (_,s),n in votes.items() if s == name)
            if count < 4 or count < .7 * max(by_voice,by_name):
                continue
            times = {a:i+.5 for i,v,a in samples if v == voice and names.get(i+delay) == name}
            if len(times) >= 2:
                matches[voice] = (name, list(times.values()))
                score += 2*count - max(by_voice,by_name)
        if score > best_score:
            best, best_score = matches, score
    return best


def voice_regions(spans, start, end):
    active = [(max(start,x),min(end,y),v) for x,y,v in spans if x < end and y > start]
    edges = sorted({t for a,b,_ in active for t in (a,b)})
    regions: list[tuple[float,float,str]] = []
    for a,b in zip(edges,edges[1:]):
        voices = {v for x,y,v in active if x < b and a < y}
        if not voices:
            continue
        voice = next(iter(voices)) if len(voices) == 1 else ''
        if regions and regions[-1][2] == voice:
            regions[-1] = (regions[-1][0],b,voice)
        else:
            regions.append((a,b,voice))
    return regions


def split_text(base, row, regions):
    text = row['text']
    cuts = [round((p[1]+q[0])/2,3) for p,q in zip(regions,regions[1:])]
    if not cuts:
        return [(row['start'],row['end'],regions[0][2] if regions else '',text)]
    if '／' in text and text.count('／') == len(cuts) and all(v for _,_,v in regions):
        return [(a,b,v,s) for a,b,(_,_,v),s in
                zip([row['start'],*cuts],[*cuts,row['end']],regions,text.split('／'))]
    # Only split at actual token boundaries of the selected recognition.
    for c in row.get('candidates',[]):
        if not c.get('source') or c['source'] != row.get('selected') or c.get('text') != text:
            continue
        tokens = json.loads((base/c['source']).read_text()).get('tokens',[])
        if not tokens or ''.join(t['text'] for t in tokens) != text:
            continue
        parts: list[tuple[float,float,str,str]] = []
        for token in tokens:
            mid = c['start'] + (token['start']+token['end'])/2
            idx = sum(mid >= cut for cut in cuts)
            voice = regions[idx][2]
            left = cuts[idx-1] if idx else row['start']
            if not token['text']:
                continue
            if parts and (parts[-1][2] == voice or token['text'] in ('。','、')):
                a,b,v,s = parts[-1]
                parts[-1] = (a,b,v,s+token['text'])
            else:
                if parts:
                    a,b,v,s = parts[-1]
                    if left <= a or left >= b:
                        break
                    parts[-1] = (a,left,v,s)
                parts.append((left if parts else row['start'],row['end'],voice,token['text']))
        else:
            if all(s.strip() for _,_,_,s in parts):
                return parts
    return [(row['start'],row['end'],'',text)]


def separate(base, original, spans, names):
    matches = associate(spans,names)
    turns = []
    anchors: dict[str,list[float]] = defaultdict(list)
    for row in original:
        regions = voice_regions(spans,row['start'],row['end'])
        for left,right,voice,text in split_text(base,row,regions):
            name,times = matches.get(voice,('',[]))
            anchors[name].extend(t for t in times if left <= t < right)
            turns.append(dict(segment=row['id'],start=left,end=right,speaker=name,voice=voice,
                              text=text,flags=list(row['flags'])))
    for turn in turns:
        if not anchors.get(turn['speaker']):
            turn['speaker'] = ''
    return turns,{name:times for name,times in anchors.items() if name and times}


def recording_tracks(base):
    info = json.loads((base/'processing.json').read_text())
    cache=base/'evidence'/('voices-'+info.get('run_key','')+'.rttm')
    if info.get('run_key') and cache.is_file():
        return tracks(cache.read_text(),info['offset'])
    rttm = run(SPEECH,'diarize','nemotron-3-diarization','--device','cpu',
               '--format','rttm',base/'evidence/mono.wav')
    if info.get('run_key') and rttm.strip():
        cache.write_text(rttm)
    return tracks(rttm,info['offset'])


def speaker_draft(base, original):
    info = json.loads((base/'processing.json').read_text())
    spans = recording_tracks(base)
    names = labels(read_labels(info['source'],spans)) if spans and has_video(base) else {}
    return separate(base,original,spans,names)


def anchored_names(turns, anchors, spans):
    # An existing name must agree with independent, isolated voice samples.
    owners: dict[str,set[str]] = defaultdict(set)
    for name,times in anchors.items():
        votes: Counter[str] = Counter()
        for at in set(times):
            if not any(t['speaker']==name and t['start']<=at<=t['end'] for t in turns):
                continue
            regions = voice_regions(spans,at-.15,at+.15)
            if len(regions)==1 and regions[0][2]:
                votes[regions[0][2]] += 1
        if len(votes)==1 and sum(votes.values())>=2:
            owners[next(iter(votes))].add(name)
    return {voice:next(iter(group)) for voice,group in owners.items() if len(group)==1}


def revise_speakers(base, turns, anchors, spans=None, names=None):
    if not any(not t.get('speaker') for t in turns):
        return
    if spans is None:
        spans = recording_tracks(base)
    if not spans:
        return
    known = anchored_names(turns,anchors,spans)
    if names is None and not known and has_video(base):
        source = json.loads((base/'processing.json').read_text())['source']
        names = labels(read_labels(source,spans))
    matches = associate(spans,names) if names is not None else {}
    for turn in turns:
        if turn.get('speaker') or not spoken(turn):
            continue
        a,b = turn['start'],turn['end']
        voices = {v for x,y,v in spans if x<b and a<y}
        if len(voices)!=1:
            continue
        voice = voices.pop()
        name = known.get(voice)
        if names is not None:
            detected,times = matches.get(voice,('',[]))
            if not detected or (name and name!=detected):
                continue
            name = detected
            if not anchors.get(name):
                anchors[name] = [at for at in times if any(
                    t.get('speaker')==name and t['start']<=at<t['end'] for t in turns)]
                if not anchors[name]:
                    anchors[name] = [at for at in times if a<=at<b]
        if name and anchors.get(name):
            turn['speaker'] = name
            if SPEAKER_PENDING not in turn['flags']:
                turn['flags'].append(SPEAKER_PENDING)


def voice_owners(turns):
    """Map each voice to the name most of its turns carry, once more than one turn agrees."""
    names: dict[str, Counter[str]] = defaultdict(Counter)
    for turn in turns:
        if turn.get('voice') and turn.get('speaker') and turn['speaker'] != turn['voice']:
            names[turn['voice']][turn['speaker']] += 1
    top = {voice: votes.most_common(1)[0] for voice, votes in names.items()}
    return {voice: name for voice, (name, count) in top.items() if count > 1}


def surroundings(turns, number, spans, owners):
    """Return who was heard when in this line, by name where the voice is known, and the lines around it."""
    turn = turns[number-1]
    say = lambda some: [[t['speaker'], t['text']] for t in some]
    return dict(voices=[[a, b, owners.get(v, v)] for a, b, v in spans if a < turn['end'] and turn['start'] < b],
                before=say(turns[max(0, number-3):number-1]), after=say(turns[number:number+2]))


def prune_anchors(turns, anchors):
    """Keep only confirmed times that still lie inside a turn of that speaker."""
    for name in list(anchors):
        intervals = [(t['start'], t['end']) for t in turns if t['speaker'] == name]
        if intervals:
            anchors[name] = [at for at in anchors[name] if any(a <= at <= b for a, b in intervals)]
        else:
            del anchors[name]


def clear_settled_marks(turns):
    """通読で決めた名前が、その声の持ち主とも一致する行から話者照合待ちの印を外す。"""
    owners = voice_owners(turns)
    for turn in turns:
        if (turn.get('speaker') and owners.get(turn.get('voice')) == turn['speaker']
                and SPEAKER_PENDING in turn.get('flags', [])):
            turn['flags'].remove(SPEAKER_PENDING)


def review_speakers(turns, anchors):
    """Let the running agent revise names without editing text, timings or OCR evidence."""
    import sys

    voices = {t['voice'] for t in turns if t.get('voice')}
    hints = [t.get('speaker_hint', '') for t in turns]
    while True:
        items = [json.dumps([i,t.get('voice',''),t.get('speaker',''),hint,t['text']],
                            ensure_ascii=False, separators=(',',':'))
                 for i,(t,hint) in enumerate(zip(turns,hints),1)]
        chunks = list(pages(items))
        mapping: dict[str,str] = {}
        overrides: dict[str,str] = {}
        for start,end in chunks or [(0,len(items))]:
            last = end == len(items)
            print('SPEAKER_REVIEW', f'{start+1}-{end}/{len(items)}', 'line voice speaker candidate text')
            print(*items[start:end],sep='\n')
            print('最終ページ' if last else '次のページあり', flush=True)
            while True:
                line = sys.stdin.readline()
                if not line:
                    raise RuntimeError('話者判定の応答が中断されました')
                try:
                    reply = json.loads(line)
                except json.JSONDecodeError:
                    reply = None
                if reply == ({'done':True} if last else {'next':True}):
                    break
                if (isinstance(reply,dict) and reply and reply.keys() <= {'voices','lines'}
                        and all(isinstance(changes,dict) and all(isinstance(name,str)
                            and name == name.strip() and '\n' not in name for name in changes.values())
                            for changes in reply.values())
                        and reply.get('voices',{}).keys() <= voices
                        and reply.get('lines',{}).keys() <= {str(i) for i in range(1,end+1)}):
                    mapping.update(reply.get('voices',{}))
                    overrides.update(reply.get('lines',{}))
                    break
                print('話者の指定か、最終ページでは done、それ以外は next を送ってください', flush=True)
        revised = [overrides.get(str(i), mapping.get(t.get('voice'), hint))
                   for i, (t, hint) in enumerate(zip(turns, hints), 1)]
        if revised == hints:
            break
        hints = revised

    for turn, hint in zip(turns, hints):
        if hint:
            turn['speaker_hint'] = hint
        else:
            turn.pop('speaker_hint', None)
        if hint or not turn.get('speaker'):
            turn['speaker'] = hint or turn.get('voice', '')
            if hint:
                anchors.setdefault(hint, [])
    clear_settled_marks(turns)
    prune_anchors(turns, anchors)
