"""リアクション判定。声から拾った候補を話している人の画像と突き合わせ、発言に emote を付ける。"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shlex
import shutil
import subprocess

from emote_listen import listen
from local_quality_review import revise_output
from quality import rows, write_draft
from reactions import EMOTES, mark_emotes
from screen_share import opened
from transcribe import exit_on_signal, has_video, save

CUTS = 6
ROWS = 6
WIDTH, HEIGHT = 240, 135
CONNECTIONS = 8
# 画面共有中は、話している人が画面の右4分の1に映る。
SHARED = 'crop=iw/4:iw/4*9/16:iw*3/4:(ih-oh)/2,'


def candidates(turns, hits):
    """本文に反応の表記がある行は、すでに決まっているので除く。"""
    by_start = {(turn['start'], turn['speaker']): n for n, turn in enumerate(turns, 1)}
    result = []
    for hit in hits:
        n = by_start.get((hit['start'], hit['speaker']))
        if n and not any(f'（{emote}）' in turns[n-1]['text'] for emote in EMOTES):
            result.append(dict(hit, line=n))
    return sorted(result, key=lambda hit: hit['line'])


def shared_lines(turns):
    sharing, result = False, set()
    for n, turn in enumerate(turns, 1):
        if turn.get('share'):
            sharing = turn['share'] == 'start'
        elif sharing:
            result.add(n)
    return result


def strip(video, turn, shared, duration, path):
    """発言の始めから言い終わりの直後までを、時刻順に横へ並べる。"""
    end = min(duration, turn['end']+.5)
    length = end-turn['start']
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', f"{turn['start']:.3f}", *video, '-t', f'{length:.3f}',
                    '-vf', f"{SHARED if shared else ''}scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
                    f'pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,fps={CUTS/length:.6f}:start_time=0:round=up,'
                    f'tile={CUTS}x1:padding=2:color=red', '-frames:v', '1', '-y', str(path)], check=True)
    if not path.is_file():
        raise RuntimeError(f"{turn['start']:.1f}秒の映像を取得できません")


def draw(info, turns, items, folder):
    """候補を1段ずつ並べた画像を、まとめて先に作る。"""
    shared, duration = shared_lines(turns), float(info['duration'])
    paths = [folder/f"line-{item['line']:05d}.png" for item in items]
    with opened(info['source']) as video:
        def cut(pair):
            strip(video, turns[pair[0]['line']-1], pair[0]['line'] in shared, duration, pair[1])
        for pair in zip(items[:1], paths[:1]):
            cut(pair)  # 索引をメモリに載せてから並列に読む
        with ThreadPoolExecutor(CONNECTIONS) as pool:
            list(pool.map(cut, zip(items[1:], paths[1:])))
    for number, start in enumerate(range(0, len(paths), ROWS)):
        page = paths[start:start+ROWS]
        inputs = [value for path in page for value in ('-i', str(path))]
        joined = ''.join(f'[{i}]pad=iw:ih+4:0:0:red[r{i}];' for i in range(len(page)))+''.join(f'[r{i}]' for i in range(len(page)))
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *inputs, '-filter_complex',
                        joined+(f'vstack={len(page)}' if len(page) > 1 else 'copy'), '-frames:v', '1', '-y',
                        str(folder/f'page-{number:03d}.png')], check=True)
        for path in page:
            path.unlink()


def begin(recording, folder):
    """声の候補をそろえてから、画像を用意する。"""
    _, hits = listen(recording)
    turns = rows(recording/'output/transcript.jsonl')
    base = recording/json.loads((recording/'output/metadata.json').read_text())['initial']
    items = candidates(turns, hits)
    state = dict(items=items, decided={})
    if not has_video(base):
        # 突き合わせる画像がないので、はっきり聞こえたものだけを採る。
        state['decided'] = {str(item['line']): {'emote': item['emote']} if item['strength'] == '明瞭'
                            else {'emote': None, 'why': '映像がなく、声だけでは弱い'} for item in items}
        return state
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    if items:
        draw(json.loads((base/'processing.json').read_text()), turns, items, folder)
    return state


def page_of(state):
    start = len(state['decided'])
    return state['items'][start:start+ROWS]


def show(state, turns, folder, command):
    page = page_of(state)
    number = len(state['decided'])//ROWS
    print('EMOTE_REVIEW', f"{len(state['decided'])+1}-{len(state['decided'])+len(page)}/{len(state['items'])}",
          folder/f'page-{number:03d}.png')
    for row, item in enumerate(page, 1):
        turn = turns[item['line']-1]
        print(f"{row}段目", json.dumps(dict(line=item['line'], speaker=turn['speaker'], text=turn['text'], voice=item['emote'],
                                         strength=item['strength'], cue=item['cue']), ensure_ascii=False))
    print(f'1段が1つの発言で、左から時刻順に{CUTS}カット。映っている人の顔と、声の手がかりを突き合わせて emote を決めてください。\n'
          f"値は{'・'.join(EMOTES)}。声の候補と違う値でもかまいません。どれでもないときだけ null にし、why に理由を書いてください。\n"
          '顔が見えないときや、別の人が映っているときは、声の手がかりで決めてください。見る画像はこの1枚だけです。\n'
          f"""答え方 {command} --answer '{{"{page[0]['line']}": {{"emote": "{page[0]['emote']}"}}, "行番号": {{"emote": null, "why": "理由"}}}}'""",
          flush=True)


def accept(state, reply):
    page = {str(item['line']) for item in page_of(state)}
    if not isinstance(reply, dict) or set(reply) != page:
        raise ValueError('表示した行番号のすべてに1回ずつ答えてください: '+'、'.join(sorted(page, key=int)))
    for line, answer in reply.items():
        if not isinstance(answer, dict) or not {'emote'} <= answer.keys() <= {'emote', 'why'}:
            raise ValueError(f'{line}行目は {{"emote": 値}} の形で答えてください')
        if answer['emote'] is None:
            if not isinstance(answer.get('why'), str) or not answer['why'].strip():
                raise ValueError(f'{line}行目に emote を付けない理由を why に書いてください')
        elif answer['emote'] not in EMOTES:
            raise ValueError(f"{line}行目の値は {'・'.join(EMOTES)} か null にしてください")
    state['decided'].update(reply)


def finish(recording, state):
    """決めた値を書き込む。前の判定で付いた値は、本文に表記がある行を除いて置き換える。"""
    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        for turn in turns:
            turn.pop('emote', None)
        mark_emotes(turns)
        by_start = {(turn['start'], turn['speaker']): turn for turn in turns}
        for item in state['items']:
            emote = state['decided'][str(item['line'])]['emote']
            if emote:
                by_start[item['start'], item['speaker']]['emote'] = emote
        write_draft(stage, turns)
        metadata = json.loads((stage/'metadata.json').read_text())
        save(stage/'metadata.json', dict(metadata, reactions_reviewed=True))
    code = revise_output(recording, edit)
    if not code:
        counts = Counter(turn['emote'] for turn in rows(recording/'output/transcript.jsonl') if 'emote' in turn)
        print('EMOTE_REVIEW OK', ' '.join(f'{emote}{counts[emote]}件' for emote in EMOTES),
              recording/'output/transcript.md', flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('--answer', metavar='JSON', help='直前に表示された画像への答え。付けなければ最初から始める')
    args = parser.parse_args()
    exit_on_signal()
    recording = args.recording.resolve()
    work = recording/'work/emote'
    folder, progress = work/'images', work/'review.json'
    command = f'python3 tools/emote_review.py {shlex.quote(str(args.recording))}'
    try:
        if args.answer is None:
            progress.unlink(missing_ok=True)
            state = begin(recording, folder)
        elif not progress.is_file():
            raise ValueError('途中の判定がありません。--answer を付けずに始めてください')
        else:
            state = json.loads(progress.read_text())
        turns = rows(recording/'output/transcript.jsonl')
        if any(not 0 < item['line'] <= len(turns) or turns[item['line']-1]['start'] != item['start'] for item in state['items']):
            raise ValueError('途中で文字起こしが更新されました。--answer を付けずに始め直してください')
        if args.answer is not None:
            try:
                accept(state, json.loads(args.answer))
            except ValueError as exc:
                print('EMOTE_REVIEW 再送してください', exc, flush=True)
                return 0
        save(progress, state)
        if page_of(state):
            show(state, turns, folder, command)
            return 0
        code = finish(recording, state)
        if not code:
            shutil.rmtree(work)
        return code
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
