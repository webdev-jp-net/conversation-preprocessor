"""抜けていたセリフを1件足す。ほかの行の言葉、話者、時刻は変えない。"""
import argparse
import math
from pathlib import Path

from line_edit import append_log, insert, own_overlap, save_speakers
from local_quality_review import revise_output
from quality import NOT_A_NAME, UNKNOWN_SOUND, rows, write_draft
from reactions import REACTIONS
from transcribe import norm


def new_turn(turns, start, end, speaker, text):
    speaker, text = speaker.strip(), text.strip()
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
        raise ValueError('開始と終了の時刻を確認してください')
    if not speaker or NOT_A_NAME.search(speaker):
        raise ValueError('話者の名前を指定してください')
    if len(text.splitlines()) != 1 or UNKNOWN_SOUND in text or not norm(text):
        raise ValueError('足すセリフを1行で指定してください')
    turn = dict(start=start, end=end, speaker=speaker, text=text, flags=[])
    # 反応だけの行は区間の項目を持たず、本人の発言の途中にも入る。発言は、認識した区間に由来しないことを null で示す。
    reaction = text in REACTIONS
    own = None if reaction else own_overlap(turns, turn)
    for n, t in enumerate(turns, 1):
        if t is own or t['speaker'] == speaker and not t.get('share') and t['start'] == start:
            raise ValueError(f"{n}行目の{speaker}の発言「{t['text']}」と時刻が重なります。"
                             'その発言の言葉が抜けているなら fix_line.py、区切りを直すなら split_line.py を使ってください')
        if not reaction and t['text'] == UNKNOWN_SOUND and t['start'] < end and start < t['end']:
            raise ValueError(f'{n}行目の{UNKNOWN_SOUND}と時刻が重なるため、足せません')
    return turn if reaction else dict(segment=None, **turn)


def add(recording, start, end, speaker, text, why):
    why = why.strip()
    if not why:
        raise ValueError('なぜ足すかを指定してください')
    done: dict = {}

    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        turn = new_turn(turns, start, end, speaker, text)
        done.update(line=insert(turns, turn)+1, start=start, end=end, speaker=turn['speaker'], before=None, after=turn['text'])
        write_draft(stage, turns)
        save_speakers(stage, turns, [turn['speaker']])

    code = revise_output(recording, edit)
    if not code:
        append_log(recording, why, action='追加', **done)
        print(f"ADD_LINE OK {done['line']}行目 {done['speaker']}「{done['after']}」\n後ろの行番号は1つずれます", flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('start', type=float, help='開始秒')
    parser.add_argument('end', type=float, help='終了秒')
    parser.add_argument('speaker', help='話者の名前')
    parser.add_argument('text', help='足すセリフ')
    parser.add_argument('why', help='なぜ足すか。記録に残る')
    args = parser.parse_args()
    try:
        return add(args.recording.resolve(), args.start, args.end, args.speaker, args.text, args.why)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
