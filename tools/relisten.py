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


def main():
    import argparse
    import base64
    from evidence import entries, record, same
    from quality import rows
    parser=argparse.ArgumentParser()
    parser.add_argument('base',type=Path)
    parser.add_argument('intervals',type=float,nargs='+',help='開始秒と終了秒の組')
    parser.add_argument('--line',type=int,required=True,help='話者を確かめる行番号。1行につき1回だけ聞ける')
    parser.add_argument('--again',action='store_true',help='前回の返答を受け取れなかったときに、1行につき1回だけ使える。完了時に回数を表示する')
    parser.add_argument('--slow',action='store_true')
    args=parser.parse_args()
    if len(args.intervals)%2:
        parser.error('開始秒、終了秒を組にしてください')
    recording=next((p for p in args.base.resolve().parents if (p/'output/transcript.jsonl').is_file()),None)
    turns=rows(recording/'output/transcript.jsonl') if recording else []
    if not 1<=args.line<=len(turns):
        parser.error('行番号が文字起こしの範囲外です')
    turn=turns[args.line-1]
    heard=sum(same(entry,turn['start'],turn['end']) for entry in entries(args.base,'voice'))
    if heard and not (args.again and heard==1):
        parser.error(f'{args.line}行目の声は聞き終えています。その返答で決めてください')
    ranges=list(zip(args.intervals[::2],args.intervals[1::2]))
    if args.slow:
        ranges=union(ranges,join=AUDIO_JOIN)
    sound=playback(args.base,ranges,args.slow)
    record(args.base,'voice',turn['start'],turn['end'])
    print(base64.b64encode(sound).decode())


if __name__=='__main__':
    main()
