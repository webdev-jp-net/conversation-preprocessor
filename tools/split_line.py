"""発言の区切りと、区切った発言の話者を直す。分割、分け目の移動、割れた発言をまとめることに使う。言葉は変えない。"""
import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

from line_edit import append_log, keep_segments, mark_overlap, own_overlap, place_screens, save_speakers
from local_quality_review import revise_output
from quality import NOT_A_NAME, SPEAKER_PENDING, UNKNOWN_SOUND, rows, write_draft
from reactions import REACTIONS, written
from transcribe import norm, spoken

# 区切り直した行ごとに決め直す項目。ほかの項目は、主になる元の行から引き継ぐ。
DECIDED = ('start', 'end', 'speaker', 'text', 'screens', 'notes', 'segments', 'overlap', 'join_previous',
           'flags', 'alternatives', 'emote')
# 区切り直すときに変えてよい文字。小数点や桁区切り、単位、反応の表記は言葉として扱う。
PUNCTUATION = re.compile(r'[\s、。！？!?…「」『』]|[.,．，](?![0-9A-Za-z０-９])')


def words(text):
    return PUNCTUATION.sub('', text)


def check_parts(old, parts):
    if not isinstance(parts, list) or not parts:
        raise ValueError('区切り直した発言を配列で指定してください')
    for part in parts:
        if not isinstance(part, dict) or not {'text'} <= part.keys() <= {'text', 'speaker', 'start'}:
            raise ValueError('各発言には text と、必要なら speaker、start を指定してください')
        if not isinstance(part['text'], str) or len(part['text'].strip().splitlines()) != 1 or not norm(part['text']):
            raise ValueError('各発言の text を1行で指定してください')
        if 'speaker' in part and (not isinstance(part['speaker'], str) or not part['speaker'].strip()
                                  or NOT_A_NAME.search(part['speaker'])):
            raise ValueError('speaker には話者の名前を指定してください')
        if 'start' in part and (type(part['start']) not in (int, float) or not math.isfinite(part['start'])):
            raise ValueError('start は秒で指定してください')
    before, after = (''.join(words(t['text']) for t in turns) for turns in (old, parts))
    if before != after:
        raise ValueError(f'言葉が変わっています。言葉は fix_line.py で直してください\n今の言葉: {before}\n指定の言葉: {after}')
    if any(sum(t['text'].count(label) for t in parts) < sum(t['text'].count(label) for t in old) for label in REACTIONS):
        raise ValueError('（笑）などの表記の途中では分けられません')
    if len(old) == len(parts) and all(
            words(a['text']) == words(b['text']) and b.get('start', a['start']) == a['start']
            and b.get('speaker', a['speaker']).strip() == a['speaker'] for a, b in zip(old, parts)):
        raise ValueError('変わる所がありません')


def merge(turn, key, values):
    """値を重ねずに加える。"""
    for value in values:
        if value not in turn.setdefault(key, []):
            turn[key].append(value)


def divide(old, parts):
    """元の行を parts の区切りで作り直す。指定のない時刻は、元の行の中の文字の位置から決める。"""
    check_parts(old, parts)
    sizes = [len(words(t['text'])) for t in old]
    letters = [(n, i) for n, size in enumerate(sizes) for i in range(size)]

    def time(n, i):
        a, b = old[n]['start'], old[n]['end']
        return b if i == sizes[n] else a if i == 0 else round(a+(b-a)*i/sizes[n], 3)

    fresh: list[dict] = []
    estimated, owners, counts, at = [], [], [], 0
    for i, part in enumerate(parts):
        mine = letters[at:at+len(words(part['text']))]
        at += len(mine)
        count = Counter(n for n, _ in mine)
        # 行の数が同じなら順番どおりに、違えば言葉が最も多く来た行に対応させる。
        owner = i if len(old) == len(parts) else count.most_common(1)[0][0]
        if 'speaker' not in part and len(old) != len(parts) and len({old[n]['speaker'] for n in count}) > 1:
            raise ValueError(f"「{part['text']}」は話者の違う行にまたがっています。speaker を指定してください")
        turn = {key: value for key, value in old[owner].items() if key not in DECIDED}
        turn.update(start=part.get('start', time(*mine[0])), end=max(time(n, at_end+1) for n, at_end in dict(mine).items()),
                    speaker=part.get('speaker', old[owner]['speaker']).strip(), text=part['text'].strip(), flags=[])
        if 'speaker' in part:
            turn['speaker_hint'] = turn['speaker']
        if 'segment' in turn:
            turn['segment'] = None
        # 行の途中で分けたら、次の発言の指定された開始までを前の発言にする。
        if fresh and 'start' in part and (mine[0][1] > 0 or fresh[-1]['speaker'] == turn['speaker'] and fresh[-1]['end'] > turn['start']):
            fresh[-1]['end'] = turn['start']
        estimated.append('start' not in part and mine[0][1] > 0)
        fresh.append(turn)
        owners.append(owner)
        counts.append(count)
    lo, hi = min(t['start'] for t in old), max(t['end'] for t in old)
    if any(not lo <= t['start'] < t['end'] <= hi for t in fresh):
        raise ValueError(f'start は {lo}〜{hi} 秒の中で、順に並ぶように指定してください')
    for n, source in enumerate(old):
        holders = [i for i, count in enumerate(counts) if n in count]
        homes = [i for i, owner in enumerate(owners) if owner == n] or [max(holders, key=lambda i: counts[i][n])]
        shown = written(source['text'])
        for i in homes:
            turn, named = fresh[i], 'speaker' in parts[i]
            merge(turn, 'flags', [f for f in source.get('flags', []) if not named or f != SPEAKER_PENDING])
            if source.get('alternatives'):
                merge(turn, 'alternatives', source['alternatives'])
            # 分けて別の人の発言にした部分には、元の人の声の識別と様子を付けない。
            if len(homes) > 1 and turn['speaker'] != source['speaker']:
                turn.pop('voice', None)
            elif emotes := [e for e in source.get('emote', []) if e not in shown]:
                merge(turn, 'emote', emotes)
        for i in holders:
            # 本文の表記から付いた様子は、その表記がある発言に付ける。
            if emotes := [e for e in written(fresh[i]['text']) if e in shown and e in source.get('emote', [])]:
                merge(fresh[i], 'emote', emotes)
        for note in source.get('notes', []):
            # 区切りの疑いはこの操作で、話者の疑いは名前の指定で片づく。
            i = next((i for i in holders if note.get('excerpt') and note['excerpt'] in fresh[i]['text']), holders[0])
            if note['category'] != '区切り' and not (note['category'] == '話者' and 'speaker' in parts[i]):
                merge(fresh[i], 'notes', [note])
    place_screens(fresh, sorted((s for t in old for s in t.get('screens', [])), key=lambda s: s['at']))
    return fresh, estimated


def split(recording, lines, parts, why):
    why = why.strip()
    if not why:
        raise ValueError('何のために直すかを指定してください')
    done: dict = {}

    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        if not lines or lines != sorted(set(lines)) or not 1 <= lines[0] <= lines[-1] <= len(turns):
            raise ValueError('行番号を、小さい順に重複なく指定してください')
        old = [turns[n-1] for n in lines]
        for n, turn in zip(lines, old):
            if not spoken(turn) or turn['text'] == UNKNOWN_SOUND or not norm(turn['text']):
                raise ValueError(f'{n}行目は発言の行ではありません')
        fresh, estimated = divide(old, parts)
        segments = [s for t in old for s in t.get('segments', [t.get('segment')])]
        keep_segments(dict(segments=segments), fresh, rows(base/'transcript.jsonl'))
        rest = [(n, t) for n, t in enumerate(turns, 1) if n not in lines]
        # 同じ時刻に始まる行どうしは、元の順番のままにする。
        placed = [t for _, t in sorted([*rest, *((lines[0], t) for t in fresh)], key=lambda item: (item[1]['start'], item[0]))]
        if not any(own_overlap(turns, t) for t in old):
            for turn in fresh:
                if other := own_overlap(placed, turn):
                    raise ValueError(f"「{turn['text']}」が、同じ{turn['speaker']}の「{other['text']}」と時刻が重なります")
        for turn in fresh:
            mark_overlap(placed, turn)
        done.update(lines=lines, before=old, after=fresh, estimated=estimated,
                    now=[next(i for i, t in enumerate(placed, 1) if t is turn) for turn in fresh])
        write_draft(stage, placed)
        save_speakers(stage, placed, [turn['speaker'] for turn in fresh])

    code = revise_output(recording, edit)
    if not code:
        append_log(recording, why, action='区切り直し', **done)
        print('SPLIT_LINE OK', flush=True)
        for n, turn, guess in zip(done['now'], done['after'], done['estimated']):
            print(f"{n}行目 {turn['start']}秒{'（推定）' if guess else ''} {turn['speaker']}「{turn['text']}」", flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('lines', help='transcript.jsonl の1始まりの行番号。複数なら 10,11 のように並べる')
    parser.add_argument('parts', help='区切り直した発言の JSON 配列。text と、必要なら speaker、start')
    parser.add_argument('why', help='何のために直すか。記録に残る')
    args = parser.parse_args()
    try:
        return split(args.recording.resolve(), [int(n) for n in args.lines.split(',')], json.loads(args.parts), args.why)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
