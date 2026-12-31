"""指定した発言を修正、または利用者の指定で削除する。"""
import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from local_quality_review import revise_output
from quality import UNKNOWN_SOUND, rows, write_draft

LOG = 'work/fix_line.jsonl'  # いつ、何のために、どの行をどう直したか


def append_log(recording, why, **entry):
    with (recording/LOG).open('a', encoding='utf-8') as log:
        log.write(json.dumps(dict(at=datetime.now().astimezone().isoformat(timespec='seconds'),
                                  why=why, **entry), ensure_ascii=False)+'\n')
        log.flush()
        os.fsync(log.fileno())


def fix(recording, line, text, why, *, remove=False, restore=False):
    text, why = text.strip(), why.strip()
    if not why:
        raise ValueError('何のために直すかを指定してください')
    if not text or len(text.splitlines()) != 1 or UNKNOWN_SOUND in text:
        raise ValueError('直した後の文を1行で指定してください')
    changed = []

    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        if restore:
            entries = rows(recording/LOG)
            if remove or not 1 <= line <= len(entries):
                raise ValueError('復元元のログ行を確認してください')
            entry = entries[line-1]
            saved = entry.get('deleted')
            if not saved or saved['text'] != text or entry.get('after') is not None:
                raise ValueError('削除ログと指定した本文が一致しません')
            if any(t['start'] == saved['start'] and t['speaker'] == saved['speaker'] for t in turns):
                raise ValueError('同じ時刻に同じ話者の発言があります')
            index = next((i for i,t in enumerate(turns) if t['start'] > saved['start']), len(turns))
            turns.insert(index, saved)
            changed.append(dict(line=index+1, start=saved['start'], speaker=saved['speaker'],
                                before=None, after=text, restored_from=line))
            write_draft(stage, turns)
            return
        if not 1 <= line <= len(turns):
            raise ValueError('行番号が文字起こしの範囲外です')
        turn = turns[line-1]
        if turn.get('share') or turn['text'] == UNKNOWN_SOUND:
            raise ValueError(f'{line}行目は発言の行ではありません')
        changed.append(dict(line=line, start=turn['start'], speaker=turn['speaker'], before=turn['text'], after=None if remove else text))
        if remove:
            if turn['text'] != text or turn.get('screens') or len(turns) == 1:
                raise ValueError('削除対象の本文、画面補足、残りの行を確認してください')
            changed[0]['deleted'] = turn
            append_log(recording, why, action='削除前の保存', line=line, snapshot=turn)
            turns.pop(line-1)
        else:
            turn['text'] = text
        write_draft(stage, turns)

    code = revise_output(recording, edit)
    if not code:
        done = changed[0]
        append_log(recording, why, **done)
        print(f"FIX_LINE OK {done['line']}行目 {done['speaker']}\n直す前: {done['before']}\n直した後: {done['after'] or '削除'}", flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('line', type=int, help='transcript.jsonl の1始まりの行番号')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--remove', action='store_true', help='利用者が削除を指定した発言を取り除く')
    mode.add_argument('--restore', action='store_true', help='line に削除ログの行番号、text に元の本文を指定して復元')
    parser.add_argument('text', help='直した後の文。--remove の場合は現在の文')
    parser.add_argument('why', help='何のために直すか。記録に残る')
    args = parser.parse_args()
    try:
        return fix(args.recording.resolve(), args.line, args.text, args.why, remove=args.remove, restore=args.restore)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
