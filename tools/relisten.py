"""Play back and enhance original audio for review."""
import hashlib
import json
import tempfile
from pathlib import Path
from drive_media import media

from transcribe import AUDIO_JOIN, DIALOGUE, union, SPEECH, run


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
        pcm.extend(subprocess.check_output(['ffmpeg','-nostdin','-v','error','-ss',str(start),'-t',str(b-start),
            '-i',media(info['source']),'-map',f"0:{info['track']}",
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
    parser.add_argument('intervals',type=float,nargs='+',help='開始秒と終了秒の組')
    parser.add_argument('--slow',action='store_true')
    args=parser.parse_args()
    if len(args.intervals)%2:
        parser.error('開始秒、終了秒を組にしてください')
    ranges=list(zip(args.intervals[::2],args.intervals[1::2]))
    if args.slow:
        ranges=union(ranges,join=AUDIO_JOIN)
    print(base64.b64encode(playback(args.base,ranges,args.slow)).decode())
