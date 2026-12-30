"""録画の1区間の画面を0.5秒刻みで1枚に並べ、見た記録を残す。"""
import argparse
import json
import subprocess
from pathlib import Path

from drive_media import media
from evidence import record


def view(recording, start, end, image):
    recording = Path(recording).resolve()
    base = recording/json.loads((recording/'output/metadata.json').read_text())['initial']
    info = json.loads((base/'processing.json').read_text())
    if not 0 <= start < end <= info['duration']:
        raise ValueError('開始・終了秒が録画の範囲外です')
    lines = int((end-start)*2/3)+1
    Path(image).unlink(missing_ok=True)
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', str(start), '-t', str(end-start),
                    '-i', media(info['source']), '-vf', f'fps=2,scale=640:-2,tile=3x{lines}',
                    '-frames:v', '1', str(image)], check=True)
    if not Path(image).is_file():
        raise ValueError('区間が短く、画面を取り出せませんでした。前後1秒を含めて指定してください')
    record(base, 'seen', start, end)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('start', type=float)
    parser.add_argument('end', type=float)
    parser.add_argument('image', type=Path, help='一時フォルダに作る画像')
    args = parser.parse_args()
    try:
        view(args.recording, args.start, args.end, args.image)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(args.image)


if __name__ == '__main__':
    main()
