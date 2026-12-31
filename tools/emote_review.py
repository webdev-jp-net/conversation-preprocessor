"""リアクション判定。声から拾った候補を話している人の画像と突き合わせ、発言に emote を付ける。"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shlex
import shutil
import subprocess

from emote_listen import listen
from local_quality_review import revise_output
from quality import rows, write_draft
from reactions import EMOTES, REACTIONS, mark_emotes, written
from screen_share import opened
from transcribe import exit_on_signal, has_video, save

CUTS = 6
ROWS = 6
TEXT_ROWS = 30
WIDTH, HEIGHT = 240, 135
CONNECTIONS = 8
BEFORE, AFTER = 3, 2
# 画面共有中は、話している人が画面の右4分の1に映る。
SHARED = 'crop=iw/4:iw/4*9/16:iw*3/4:(ih-oh)/2,'


def candidates(turns, hits):
    """本文の表記だけで決まっている行を除く。"""
    by_start = {(turn['start'], turn['speaker']): n for n, turn in enumerate(turns, 1)}
    result = []
    for hit in hits:
        n = by_start.get((hit['start'], hit['speaker']))
        text = turns[n-1]['text'] if n else ''
        if n and text.strip() not in REACTIONS and {sign['emote'] for sign in hit['signs']}-set(written(text)):
            result.append(dict(hit, line=n, now=turns[n-1].get('emote', [])))
    return sorted(result, key=lambda hit: hit['line'])


def means(item):
    """画像が要るかどうかで決め方を分ける。声に複数の様子がある候補は、必ず画像を見る。"""
    kinds = {sign['emote'] for sign in item['signs']}
    if kinds == {'笑'} and any(sign['strength'] == '明瞭' for sign in item['signs']):
        # 前に決めた笑い以外の値があれば、自動で置き換えずに見直す。
        return 'image' if set(item['now'])-{'笑'} else 'voice'
    return 'text' if kinds == {'思案'} else 'image'


def clear(item):
    """はっきり聞こえた様子だけを、順番のまま重複なく返す。"""
    return list(dict.fromkeys(sign['emote'] for sign in item['signs'] if sign['strength'] == '明瞭'))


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
    state = dict(items=items, settled={}, decided={})
    if not has_video(base):
        # 突き合わせる画像がないので、はっきり聞こえたものだけを採る。
        state['items'], state['settled'] = [], {str(item['line']): {'emote': clear(item) or None} for item in items}
        state['voices'] = items
        return state
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    state['voices'] = [item for item in items if means(item) == 'voice']
    state['settled'] = {str(item['line']): {'emote': ['笑']} for item in state['voices']}
    seen = [item for item in items if means(item) == 'image']
    state['items'] = [item for item in items if means(item) == 'text']+seen
    if seen:
        draw(json.loads((base/'processing.json').read_text()), turns, seen, folder)
    return state


def page_of(state):
    left = state['items'][len(state['decided']):]
    texts = [item for item in left if means(item) == 'text']
    return texts[:TEXT_ROWS] if texts else left[:ROWS]


def around(turns, line):
    """候補の前後の会話。画面共有の印は除く。"""
    def quote(part):
        return [f"{turn['speaker']}「{turn['text']}」" for turn in part if not turn.get('share')]
    return dict(before=quote(turns[max(0, line-1-BEFORE):line-1]), after=quote(turns[line:line+AFTER]))


def show(state, turns, folder, command):
    page = page_of(state)
    looked = means(page[0]) == 'image'
    number = sum(means(item) == 'image' for item in state['items'][:len(state['decided'])])//ROWS
    print('EMOTE_REVIEW', f"{len(state['decided'])+1}-{len(state['decided'])+len(page)}/{len(state['items'])}",
          folder/f'page-{number:03d}.png' if looked else '画像なし')
    for row, item in enumerate(page, 1):
        turn = turns[item['line']-1]
        print(f"{row}段目" if looked else '-', json.dumps(dict(line=item['line'], speaker=turn['speaker'], text=turn['text'],
                                         now=item['now'], voice=item['signs'], **around(turns, item['line'])), ensure_ascii=False))
    print((f'1段が1つの発言で、左から時刻順に{CUTS}カット。映っている人の顔と、声の手がかりを突き合わせて emote を決めてください。\n' if looked else
           '声の手がかりと前後の会話から emote を決めてください。画像は要りません。\n')
          + ''.join(f'- {emote}: {meaning}\n' for emote, meaning in EMOTES.items())
          + '声の候補 voice に限らず、声・顔・前後の会話 before・after に合う値を選んで付けます。値は、その時の本人の様子を表します。\n'
          '同時に出ている様子も、途中で切り替わった様子も、すべて付けます。並びは出てきた順です。値ごとに別々の手がかりがあるときだけ足し、迷ったからという理由で並べません。爆笑には笑を重ねません。\n'
          '思案は、本人の中で答えがまだ決まっていないと、セリフか前後の会話から言えるときに付けます。決まっていることを説明する途中の言いよどみや、探し物、名前の思い出しには付けません。\n'
          'どの値を付けても、事実と異なる意味を持たせてしまうときだけ null にし、どの値がどの手がかりと食い違うかを why に書いてください。\n'
          'now は今付いている値です。答えた値に置き換わるので、合っている値は答えにも入れてください。\n'
          'cue は声から聞き取った言葉で、text と違うことがあります。別の人の声だと分かるときは、本人の様子に数えないでください。\n'
          +('顔が見えないときや、別の人が映っているときは、爆笑も含めて声の手がかりで決めてください。見る画像はこの1枚だけです。\n' if looked else '')
          +f"""答え方 {command} --answer '{{"{page[0]['line']}": {{"emote": ["値"]}}, "行番号": {{"emote": null, "why": "食い違う値と手がかり"}}}}'""",
          flush=True)


def accept(state, reply):
    page = {str(item['line']) for item in page_of(state)}
    if not isinstance(reply, dict) or set(reply) != page:
        raise ValueError('表示した行番号のすべてに1回ずつ答えてください: '+'、'.join(sorted(page, key=int)))
    for line, answer in reply.items():
        if not isinstance(answer, dict) or not {'emote'} <= answer.keys() <= {'emote', 'why'}:
            raise ValueError(f'{line}行目は {{"emote": ["値"]}} の形で答えてください')
        if answer['emote'] is None:
            if not isinstance(answer.get('why'), str) or not answer['why'].strip():
                raise ValueError(f'{line}行目に emote を付けない理由を why に書いてください')
        elif (not isinstance(answer['emote'], list) or not answer['emote'] or any(e not in EMOTES for e in answer['emote'])
              or len(set(answer['emote'])) != len(answer['emote']) or {'笑', '爆笑'} <= set(answer['emote'])):
            raise ValueError(f"{line}行目は {'・'.join(EMOTES)} を重複なく並べた配列か null にしてください。爆笑には笑を重ねません")
    state['decided'].update(reply)


def finish(recording, state):
    """決めた値を書き込む。聞くたびに拾う発言が変わるので、今回の候補にない発言の値は残す。"""
    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        by_start = {(turn['start'], turn['speaker']): turn for turn in turns}
        judged = [by_start[item['start'], item['speaker']] for item in state['voices']+state['items']]
        for turn in judged:
            turn.pop('emote', None)
        mark_emotes(turns)
        answers = state['settled'] | state['decided']
        for item, turn in zip(state['voices']+state['items'], judged):
            emotes = answers[str(item['line'])]['emote'] or []
            if emotes:
                turn['emote'] = [e for e in turn.get('emote', []) if e not in emotes]+emotes
        write_draft(stage, turns)
        metadata = json.loads((stage/'metadata.json').read_text())
        save(stage/'metadata.json', dict(metadata, reactions_reviewed=True))
    checked = io.StringIO()
    with redirect_stdout(checked):
        code = revise_output(recording, edit)
    if code:
        print(checked.getvalue(), end='')
    else:
        counts = Counter(emote for turn in rows(recording/'output/transcript.jsonl') for emote in turn.get('emote', []))
        print('EMOTE_REVIEW OK', ' '.join(f'{emote}{counts[emote]}件' for emote in EMOTES),
              recording/'output/transcript.md', flush=True)
    return code


def restore(recording, saved, lines, replace):
    """指定した発言の emote を、控えの値に戻す。発言が控えと同じものに限る。今の値を置き換えるのは、replace で本文も一致した行だけ。"""
    before, changes = rows(saved/'transcript.jsonl'), []

    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        for n in [*lines, *replace]:
            if not 1 <= n <= min(len(turns), len(before)):
                raise ValueError(f'{n}行目はありません')
            old, turn = before[n-1], turns[n-1]
            if any(old[key] != turn[key] for key in ('start', 'end', 'speaker', 'text')):
                raise ValueError(f'{n}行目の発言が控えと違います')
            if 'emote' not in old or turn.get('emote') == old['emote']:
                raise ValueError(f'{n}行目は、控えに値がないか、すでに控えと同じ値です')
            if n in replace and replace[n] != turn['text']:
                raise ValueError(f"{n}行目の本文が指定と違います: {turn['text']}")
            if n not in replace and 'emote' in turn:
                raise ValueError(f'{n}行目は、すでに値があります。置き換えるには --replace で本文も指定してください')
            changes.append(f"{n}行目 {'・'.join(turn.get('emote', [])) or 'なし'} → {'・'.join(old['emote'])} {turn['text']}")
            turn['emote'] = old['emote']
        write_draft(stage, turns)
    checked = io.StringIO()
    with redirect_stdout(checked):
        code = revise_output(recording, edit)
    print(checked.getvalue() if code else '\n'.join([f'EMOTE_REVIEW OK {len(changes)}件を控えから戻しました', *changes]), flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('--answer', metavar='JSON', help='直前に表示された画像への答え。付けなければ最初から始める')
    parser.add_argument('--restore', type=Path, metavar='控え', help='控えた output から emote を戻す。--lines で発言を指定する')
    parser.add_argument('--lines', type=int, nargs='+', default=[], help='控えから戻す発言の行番号')
    parser.add_argument('--replace', type=json.loads, metavar='JSON', default={},
                        help='今の値を控えの値に置き換える発言。{"行番号": "今の本文"} で指定する')
    args = parser.parse_args()
    if not isinstance(args.replace, dict) or not all(n.isdecimal() and isinstance(text, str) for n, text in args.replace.items()):
        parser.error('--replace は {"行番号": "今の本文"} の形で指定してください')
    replace = {int(n): text for n, text in args.replace.items()}
    if bool(args.restore) != bool(args.lines or replace) or args.restore and args.answer is not None:
        parser.error('--restore は --lines か --replace と一緒に、--answer を付けずに指定してください')
    exit_on_signal()
    recording = args.recording.resolve()
    work = recording/'work/emote'
    folder, progress = work/'images', work/'review.json'
    command = f'python3 tools/emote_review.py {shlex.quote(str(args.recording))}'
    try:
        if args.restore:
            return restore(recording, args.restore.resolve(), args.lines, replace)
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
