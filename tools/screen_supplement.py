"""画面補足抽出。画面共有と会話がセットでないとわからない事を、発言に画面とカーソル位置を付けて取り出す。"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from drive_media import media
from local_quality_review import revise_output
from quality import rows, screen_note, screen_path, write_draft
from transcribe import exit_on_signal, has_video


def capture(info, at, folder):
    if not 0 <= at < info['duration']:
        raise ValueError('画面の時刻が録画の範囲外です')
    image = folder/f'{round(at * 1000)}.png'
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', str(at),
                    '-i', media(info['source']), '-frames:v', '1', str(image)], check=True)
    if not image.is_file():
        raise RuntimeError('画面を取得できません')
    return image


def converse(turns, info, folder, saved):
    """Show requested frames to the running agent and return the screens it chose per line."""
    images = {item['at']: saved/screen_path(item) for turn in turns for item in turn.get('screens', [])}
    links: dict = {}
    for line in sys.stdin:
        reply = json.loads(line)
        for at in reply.get('preview', []):
            if at not in images:
                images[at] = capture(info, at, folder)
            print(f'SCREEN_SUPPLEMENT_IMAGE {at} {images[at]}', flush=True)
        for key, screens in reply.get('screens', {}).items():
            if not 1 <= int(key) <= len(turns):
                raise ValueError('画面を付ける発言番号が範囲外です')
            for item in screens:
                screen_note(item, turns[int(key)-1])
                if item['at'] not in images:
                    raise ValueError('未確認の画面です')
            links[int(key)] = sorted(screens, key=lambda item: item['at'])
        if reply.get('done'):
            return links, images
    raise RuntimeError('画面補足抽出が中断されました')


def supplement(stage, base):
    if not has_video(base):
        raise ValueError('映像のない録画は画面補足抽出の対象外です')
    info = json.loads((base/'processing.json').read_text())
    turns = rows(stage/'transcript.jsonl')
    print('SCREEN_SUPPLEMENT', stage/'transcript.jsonl', flush=True)
    with tempfile.TemporaryDirectory() as temporary:
        links, images = converse(turns, info, Path(temporary), stage)
        for number, screens in links.items():
            turns[number-1]['screens'] = screens
        used = {screen_path(item): images[item['at']].read_bytes()
                for turn in turns for item in turn.get('screens', [])}
    for path in (stage/'screens').glob('*.png'):
        path.unlink()
    for name, data in used.items():
        (stage/name).parent.mkdir(exist_ok=True)
        (stage/name).write_bytes(data)
    write_draft(stage, turns)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    args = parser.parse_args()
    exit_on_signal()
    recording = args.recording.resolve()
    try:
        code = revise_output(recording, supplement)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    if not code:
        print('SCREEN_SUPPLEMENT OK', recording/'output/transcript.md', flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
