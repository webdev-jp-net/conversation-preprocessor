"""話者を知りたい発言の画面を、行だけを指定して出す。話者が決まらない行では、どの工程からもこれを呼ぶ。"""
import argparse
import json
import subprocess
from pathlib import Path

from partial_view import view

FOLDER = 'speaker-look'  # 出した画像の置き場所。同じ発言の画像は作り直さない


def look(base, turn):
    """Return a picture of who was on screen during this turn and the second on either side of it."""
    image = base.resolve().parent/FOLDER/f"{round(turn['start']*1000)}-{round(turn['end']*1000)}.png"
    if not image.is_file():
        image.parent.mkdir(exist_ok=True)
        try:
            # 表示は声より遅れて切り替わるため、前後1秒を含める。
            view(base, max(0, turn['start']-1), turn['end']+1, image)
        except (OSError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
            raise ValueError(f'画面を出せませんでした: {exc}') from exc
    return image


def main():
    from quality import rows
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('line', type=int, help='transcript.jsonl の1始まりの行番号')
    args = parser.parse_args()
    try:
        output = args.recording.resolve()/'output'
        turns = rows(output/'transcript.jsonl')
        if not 1 <= args.line <= len(turns):
            raise ValueError('行番号が文字起こしの範囲外です')
        print(look(output.parent/json.loads((output/'metadata.json').read_text())['initial'], turns[args.line-1]))
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
