"""Play back original audio for review."""
import json
from pathlib import Path
from drive_media import media

from transcribe import AUDIO_JOIN, union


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
