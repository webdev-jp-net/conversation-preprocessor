"""画面共有判定。録画のどの区間が画面共有中かを画像で絞り込み、開始と終了の印を本文に入れる。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, redirect_stdout
from functools import lru_cache
from http.client import HTTPException
import io
import json
import math
from pathlib import Path
import pickle
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen

from drive_media import media, serve
from local_quality_review import output_version, recording_lock
from quality import SHARE_TEXT, gate, install_release, rows, write_draft
from review_pages import pages
from transcribe import exit_on_signal, has_video, save, stamp

CELLS = 100
COLUMNS = 10
WIDTH, HEIGHT, LINE = 16, 9, 2
ZOOM = 4  # 渡した画像を開き直さずに読める大きさ
RED = b'\xff\0\0'
FINEST = .1
BLOCK = 1024*1024
CONNECTIONS = 8
MAX_SHIFT = 10


@contextmanager
def opened(source):
    """ffmpeg の入力指定を返す。Drive の録画は読んだ範囲をメモリに持ち、索引の読み直しを省く。"""
    url = media(source)
    if not url.startswith('http://'):
        yield ['-i', url]
        return
    size = json.loads(Path(source).read_text())['size']

    @lru_cache(maxsize=64)
    def block(number):
        first = number*BLOCK
        last = min(size, first+BLOCK)-1
        with urlopen(Request(url, headers={'Range': f'bytes={first}-{last}'}), timeout=60) as response:
            data = response.read()
        if len(data) != last-first+1:
            raise OSError('録画の部分取得が途中で切れました')
        return data

    def read(start, end):
        first = start//BLOCK
        try:
            data = b''.join(block(number) for number in range(first, end//BLOCK+1))
        except (OSError, HTTPException):
            return b''  # serve が接続を閉じ、ffmpeg の失敗として扱われる
        return data[start-first*BLOCK:end+1-first*BLOCK]

    server, address = serve(size, read)
    try:
        yield ['-request_size', str(BLOCK), '-i', address]
    finally:
        server.shutdown()
        server.server_close()


def decode(video, start, length=None):
    """start から length 秒のフレームを (時刻, 16x9 の RGB) で返す。length がなければ直前のキーフレーム1枚。"""
    seek = (['-skip_frame', 'nokey', '-noaccurate_seek', '-ss', f'{start:.6f}'] if length is None
            else ['-ss', f'{start:.6f}', '-t', f'{length:.6f}'])
    result = subprocess.run(
        ['ffmpeg', '-nostdin', '-hide_banner', '-nostats', '-v', 'info', *seek, *video, '-map', '0:V:0',
         '-vf', f'scale={WIDTH}:{HEIGHT}:flags=area,format=rgb24,showinfo=checksum=0', '-fps_mode', 'passthrough',
         *(['-frames:v', '1'] if length is None else []), '-f', 'rawvideo', 'pipe:1'], capture_output=True)
    if result.returncode:
        raise RuntimeError('映像を読み取れません ' + result.stderr.decode(errors='replace')[-300:])
    times = re.findall(rb'\bn: *\d+ .*?pts_time:(-?[\d.]+)', result.stderr)
    length = WIDTH*HEIGHT*3
    if len(result.stdout) != len(times)*length:
        raise RuntimeError('映像のフレーム数と時刻の数が一致しません')
    return [(start+float(at), result.stdout[i*length:(i+1)*length]) for i, at in enumerate(times)]


def shown(video, at):
    """at に表示されているフレーム。なければ手前へ戻って探す。"""
    for back in (2, 10, 60):
        start = max(0, at-back)
        frames = decode(video, start, at-start+.001)
        if frames:
            return frames[-1]
    raise RuntimeError(f'{at:.1f}秒付近の映像を取得できません')


def spread(start, end):
    count = min(CELLS, math.ceil(round((end-start)/FINEST, 6))+1)
    return [start+(end-start)*i/max(1, count-1) for i in range(count)]


def between(video, start, end):
    """区間を1回で読み、等間隔の各時刻に表示されているフレームを重複なしで返す。"""
    before = max(0, start-.5)
    frames = decode(video, before, end-before+.01)
    if not frames:
        raise RuntimeError(f'{start:.1f}秒から{end:.1f}秒の映像を取得できません')
    cells, index = [], 0
    for at in spread(start, end):
        while index+1 < len(frames) and frames[index+1][0] <= at+.001:
            index += 1
        if not cells or cells[-1] is not frames[index]:
            cells.append(frames[index])
    return cells


def overview(video, duration):
    """全編を等間隔に並べる。長い録画は離れた位置だけを読む。"""
    times = spread(0, duration)
    step = times[1]-times[0]
    if step < 1:
        return between(video, 0, duration)

    def cell(at):
        if at < duration:
            try:
                found = decode(video, at)
            except RuntimeError:
                found = []
            if found and abs(found[0][0]-at) <= step/4:
                return found[0]
        return shown(video, at)

    first = cell(times[0])  # 索引をメモリに載せてから並列に読む
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        return [first, *pool.map(cell, times[1:])]


class Film:
    """区間ごとのカットを取り出す。一度取り出したものは folder に置いて使い回す。"""
    def __init__(self, source, duration, folder, stack):
        self.source, self.duration, self.folder, self.stack = source, duration, folder, stack
        self.video = None

    def cut(self, start=None, end=None):
        kept = self.folder/('cells.pickle' if start is None else f'cells-{start:.3f}-{end:.3f}.pickle')
        if kept.is_file():
            return pickle.loads(kept.read_bytes())
        if self.video is None:
            self.video = self.stack.enter_context(opened(self.source))
        cells = overview(self.video, self.duration) if start is None else between(self.video, start, end)
        kept.write_bytes(pickle.dumps(cells))
        return cells


def draw(cells, path):
    lines = math.ceil(len(cells)/COLUMNS)
    width, height = COLUMNS*(WIDTH+LINE)+LINE, lines*(HEIGHT+LINE)+LINE
    canvas = bytearray(RED*(width*height))
    for number, (_, pixels) in enumerate(cells):
        row, column = divmod(number, COLUMNS)
        for y in range(HEIGHT):
            left = ((row*(HEIGHT+LINE)+LINE+y)*width+column*(WIDTH+LINE)+LINE)*3
            canvas[left:left+WIDTH*3] = pixels[y*WIDTH*3:(y+1)*WIDTH*3]
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{width}x{height}',
                    '-i', 'pipe:0', '-vf', f'scale=iw*{ZOOM}:ih*{ZOOM}:flags=neighbor',
                    '-frames:v', '1', '-y', str(path)], input=canvas, check=True)


def ask(accept):
    """accept が受け付けるまで、理由を示して再送を求める。"""
    while True:
        line = sys.stdin.readline()
        if not line:
            raise RuntimeError('画面共有判定の応答が中断されました')
        try:
            return accept(json.loads(line))
        except json.JSONDecodeError:
            reason = 'JSON を1行で返してください'
        except ValueError as exc:
            reason = str(exc)
        print('SCREEN_SHARE_RETRY', reason, flush=True)


def look(cells, folder, ends=None):
    """画像を渡し、カットごとの共有の有無を受け取る。ends は前段で答えた両端。"""
    start, end = cells[0][0], cells[-1][0]
    path = folder/f'share-{start:.3f}-{end:.3f}.png'
    if not path.is_file():
        draw(cells, path)
    print('SCREEN_SHARE_IMAGE', json.dumps(dict(
        path=str(path), cells=len(cells), start=round(start, 3), end=round(end, 3),
        step=round((end-start)/max(1, len(cells)-1), 3)), ensure_ascii=False), flush=True)
    print('画像を開き、画面共有中のカット番号の範囲を返してください（左上から右へ時刻順、横10列、1始まり、両端を含む）。'
          '例: {"shared": [[2, 93]]}　なければ {"shared": []}\n'
          '見る画像はこの1枚だけです。開くのは1回とし、録画からの切り出しや画像の拡大・加工はしないでください。', flush=True)

    def accept(reply):
        if not isinstance(reply, dict) or reply.keys() != {'shared'} or not isinstance(reply['shared'], list):
            raise ValueError('{"shared": [[開始, 終了], ...]} の形式で返してください')
        flags = [False]*len(cells)
        last = 0
        for span in reply['shared']:
            if (not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span)
                    or not last < span[0] <= span[1] <= len(cells)):
                raise ValueError(f'範囲は1から{len(cells)}までの整数で、重ならないよう時刻順に指定してください')
            last = span[1]
            flags[span[0]-1:last] = [True]*(last-span[0]+1)
        if ends and (flags[0], flags[-1]) != ends:
            words = ['共有中' if shared else '共有なし' for shared in ends]
            raise ValueError(f'前の画像の答えと矛盾しています。最初のカットは{words[0]}、最後のカットは{words[1]}でした。'
                             '前の答えが誤りなら、中断して最初から実行し直してください')
        return flags
    return ask(accept)


def narrow(film, times, flags, folder):
    """共有の有無が変わった所を、間隔が0.1秒以下になるまで割り直す。"""
    for start, end, was, shared in zip(times, times[1:], flags, flags[1:]):
        if was == shared:
            continue
        cells = film.cut(start, end) if round(end-start, 3) > FINEST else []
        if len(cells) > 2:
            yield from narrow(film, [at for at, _ in cells], look(cells, folder, (was, shared)), folder)
        else:
            yield end, shared


def position(turns, after, at, duration):
    """after の行の直後に並ぶ範囲へ時刻を収める。同時刻では印が先に並ぶ。"""
    low = round(turns[after-1]['start']+.001, 3) if after else 0
    high = max(0, round(duration-.1, 3))
    if after < len(turns):
        high = min(high, turns[after]['start'])
    if low > high:
        raise ValueError(f'{after}行目の直後には印を置けません。隣の行を指定してください')
    return min(max(round(at, 3), low), high)


def place(turns, changes, duration, reply):
    """位置と名前の答えを検査し、開始と終了が交互に並ぶ印にする。"""
    if (not isinstance(reply, dict) or not {'marks'} <= reply.keys() <= {'marks', 'handovers'}
            or not all(isinstance(entries, list) for entries in reply.values())):
        raise ValueError('{"marks": [{"after": 行番号, "speaker": "名前"}, ...]} の形式で返してください')
    marks, handovers = reply['marks'], reply.get('handovers', [])
    for entry in [*marks, *handovers]:
        if (not isinstance(entry, dict) or entry.keys() != {'after', 'speaker'}
                or type(entry['after']) is not int or not 0 <= entry['after'] <= len(turns)):
            raise ValueError(f'after は0から{len(turns)}までの行番号、speaker は名前で指定してください')
        name = entry['speaker']
        if (not isinstance(name, str) or not name.strip() or name != name.strip() or '\n' in name
                or re.search('不明|未特定|^話者|^Speaker', name, re.I)):
            raise ValueError('speaker には共有した人の名前を会話から読んで必ず書いてください')
    if len(marks) != len(changes):
        raise ValueError(f'marks は見つかった切り替わりと同じ{len(changes)}件を同じ順に指定してください')
    if any(a['after'] > b['after'] for a, b in zip(marks, marks[1:])):
        raise ValueError('marks の after は時刻順に指定してください')
    places = []
    for (at, _), mark in zip(changes, marks):
        placed = position(turns, mark['after'], at, duration)
        if abs(placed-at) > MAX_SHIFT:
            raise ValueError(f'{mark["after"]}行目の直後は、測った時刻 {stamp(at)} から{MAX_SHIFT}秒より離れています')
        places.append(placed)
    queue = []
    for entry in handovers:
        if not entry['after']:
            raise ValueError('交代は共有中の行の後に指定してください')
        queue.append((position(turns, entry['after'], turns[entry['after']-1]['end'], duration), entry['speaker']))
    if any(a[0] >= b[0] for a, b in zip(queue, queue[1:])):
        raise ValueError('handovers は時刻順に、別々の位置を指定してください')

    result = []

    def add(kind, at, name):
        result.append(dict(start=at, end=round(at+.1, 3), speaker=name, text=SHARE_TEXT[kind], share=kind, flags=[]))

    holder = ''
    for i, ((_, shared), at, mark) in enumerate(zip(changes, places, marks)):
        if not shared:
            if mark['speaker'] != holder:
                raise ValueError(f'{i+1}件目の終了は{holder}の共有です。途中で交代したなら handovers に書いてください')
            add('end', at, holder)
            continue
        holder = mark['speaker']
        add('start', at, holder)
        until = places[i+1] if i+1 < len(places) else math.inf
        while queue and at < queue[0][0] < until:
            moment, name = queue.pop(0)
            if name == holder:
                raise ValueError(f'交代の前後がどちらも{name}です')
            add('end', moment, holder)
            add('start', moment, name)
            holder = name
    if queue:
        raise ValueError('handovers は共有中の位置だけに指定してください')
    return result


def locate(turns, changes, duration):
    """本文を全ページ渡し終えてから、印の位置と共有した人の名前を受け取る。"""
    items = [f'{n} {stamp(t["start"])} {t.get("speaker") or "話者未特定"} {" ".join(t["text"].split())}'
             for n, t in enumerate(turns, 1)]

    def proceed(reply):
        if reply != {'next': True}:
            raise ValueError('本文をまだ渡し終えていません。{"next": true} で次のページへ進んでください')

    for start, end in list(pages(items)) or [(0, 0)]:
        print('SCREEN_SHARE_TEXT', f'{start+1}-{end}/{len(items)}', '行番号 時刻 話者 本文')
        print(*items[start:end], sep='\n')
        if end < len(items):
            print('次のページあり {"next": true} を返してください', flush=True)
            ask(proceed)
    print('最終ページ')
    print('SCREEN_SHARE_CHANGES', json.dumps(
        [dict(time=stamp(at), kind='開始' if shared else '終了') for at, shared in changes], ensure_ascii=False))
    print('切り替わりごとに、印の直前に来るセリフの行番号（先頭より前は0）と、会話から読んだ共有した人の名前を同じ順で返してください。'
          '例: {"marks": [{"after": 12, "speaker": "名前"}], "handovers": [{"after": 40, "speaker": "次の人"}]}　'
          'handovers は共有中に別の人へ交代した場合だけ書きます\n'
          '位置と名前は、ここまでに渡した本文だけで決めてください。確認のために録画や画像を見ないでください。', flush=True)
    return ask(lambda reply: place(turns, changes, duration, reply))


def judge(base, turns, folder):
    """画面共有の区間を判定し、metadata の値と印の行を返す。"""
    if not has_video(base):
        return 'not_applicable', []
    info = json.loads((base/'processing.json').read_text())
    duration = float(info['duration'])
    turns = [turn for turn in turns if not turn.get('share')]
    folder.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        film = Film(info['source'], duration, folder, stack)
        cells = film.cut()
        flags = look(cells, folder)
        if not any(flags):
            return 'none', []
        changes = [(0, True)] if flags[0] else []
        changes.extend(narrow(film, [at for at, _ in cells], flags, folder))
    return 'marked', locate(turns, changes, duration)


def apply(turns, marks):
    """既存の印を除いてから新しい印を入れる。"""
    return sorted([*marks, *(turn for turn in turns if not turn.get('share'))], key=lambda turn: turn['start'])


class Paused(Exception):
    """次の答えを待つため、ここまでの答えを残していったん終わる。"""


class Answers:
    """これまでの答えを順に渡し、尽きたら Paused にする。表示は最後の答えより後だけを残す。"""
    def __init__(self, lines, shown):
        self.lines, self.shown = iter(lines), shown

    def readline(self):
        line = next(self.lines, None)
        if line is None:
            raise Paused
        self.shown.seek(0)
        self.shown.truncate()
        return line+'\n'


def run(recording, folder, state):
    """答えを最初からたどり直して続きへ進む。切り出し済みの画像は folder のものを使う。"""
    output = recording/'output'
    metadata = json.loads((output/'metadata.json').read_text())
    base = recording/metadata['initial']
    with tempfile.TemporaryDirectory(dir=base.parent) as temporary:
        stage = Path(temporary)/'output'
        shutil.copytree(output, stage)
        turns = rows(stage/'transcript.jsonl')
        shown, given = io.StringIO(), sys.stdin
        try:
            with redirect_stdout(shown):
                sys.stdin = Answers(state['answers'], shown)
                metadata['screen_share'], marks = judge(base, turns, folder)
        finally:
            sys.stdin = given
            print(shown.getvalue(), end='')
        write_draft(stage, apply(turns, marks))
        save(stage/'metadata.json', metadata)
        code = gate(base, stage, local_only=base.parent.name == 'local-only')
        if code:
            return code
        if output_version(output) != state['version']:
            raise RuntimeError('実行中に成果物が別の処理で更新されました')
        install_release(stage, output)
    print('SCREEN_SHARE OK', metadata['screen_share'], output, flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='source と output を含む録画ディレクトリ')
    parser.add_argument('--answer', metavar='JSON', help='直前に表示された依頼への答え。付けなければ最初から始める')
    args = parser.parse_args()
    exit_on_signal()
    recording = args.recording.resolve()
    folder = recording/'work/screen-share'
    progress = folder/'state.json'
    paused = False
    try:
        with recording_lock(recording):
            try:
                version = output_version(recording/'output')
                if args.answer is None:
                    shutil.rmtree(folder, ignore_errors=True)
                    folder.mkdir(parents=True)
                    state = dict(version=version, answers=[])
                elif not progress.is_file():
                    raise ValueError('途中の判定がありません。--answer を付けずに始めてください')
                else:
                    state = json.loads(progress.read_text())
                    if json.loads(json.dumps(version)) != state['version']:
                        raise ValueError('途中で成果物が更新されました。--answer を付けずに始め直してください')
                    state['answers'].append(' '.join(args.answer.split()))
                state['version'] = version
                return run(recording, folder, state)
            except Paused:
                save(progress, state)
                paused = True
                print(f"答え方 python3 tools/screen_share.py {shlex.quote(str(args.recording))} --answer '答えの JSON'", flush=True)
                return 0
            finally:
                if not paused:
                    shutil.rmtree(folder, ignore_errors=True)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
