"""文字にできなかった声を通読の前に聞き取り、本文を抜けのない会話にする。"""
import json
from concurrent.futures import ThreadPoolExecutor

from improve import GAP, restore_gaps
from partial_listen import hear
from partial_listen_apply import replace
from quality import UNKNOWN_SOUND, publication_turns, rows
from review_pages import pages
from speakers import recording_tracks, voice_owners, voices_in

SHORTEST_GAP = .5


def mark(base, turns):
    """Return the turns with a marked row for every voice that has no words, and which rows are gaps."""
    original = rows(base/'transcript.jsonl')
    turns = publication_turns([t for t in turns if t['text'] != GAP], original)
    restore_gaps(base, original, turns)
    turns = [t for t in turns if t['text'] != GAP or t['end']-t['start'] >= SHORTEST_GAP]
    gaps = [t for t in turns if t['text'] == GAP]
    for turn in gaps:
        turn.update(text=UNKNOWN_SOUND, flags=[])
    return turns, gaps


def attempt(base, turn):
    try:
        return hear(base, turn['start'], turn['end'])
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        return {'error': str(exc)}


def describe(turns, n, heard, spans, owners):
    turn = turns[n-1]
    near = [[t['speaker'], t['text']] for t in turns[max(0, n-3):n-1]], [[t['speaker'], t['text']] for t in turns[n:n+2]]
    return json.dumps(dict(line=n, start=turn['start'], end=turn['end'], heard=heard, voices=voices_in(turn, spans, owners),
                           before=near[0], after=near[1]), ensure_ascii=False)


def answers(turns, items, heard):
    """Read one decision per displayed line; nothing changes until all of them are valid."""
    result: dict = {}
    lines = list(heard)
    for start, end in pages(items):
        print('LOCAL_LISTEN', f'{start+1}-{end}/{len(items)}')
        print(*items[start:end], sep='\n')
        print('LOCAL_LISTEN 応答待ち', flush=True)
        shown = lines[start:end]
        while True:
            try:
                reply = json.loads(input())
                parts = reply.get('lines') if isinstance(reply, dict) else None
                if not isinstance(parts, dict) or set(parts) != {str(n) for n in shown}:
                    raise ValueError('表示した行番号のすべてに答えてください')
                for n in shown:
                    if parts[str(n)] is None:
                        if 'error' not in heard[n]:
                            raise ValueError(f'{n}行目は聞き取れています。発言か [] を指定してください')
                    else:
                        replace(turns, n, parts[str(n)])
                result.update({n: parts[str(n)] for n in shown})
                break
            except (ValueError, TypeError, KeyError) as exc:
                print('LOCAL_LISTEN 再送してください', str(exc), flush=True)
    return result


def fill(base, turns):
    """Return the turns with heard words in place, and whether anything had to be heard."""
    turns, gaps = mark(base, turns)
    lines = [n for n, t in enumerate(turns, 1) if t['text'] == UNKNOWN_SOUND]
    if lines:
        with ThreadPoolExecutor(4) as pool:
            heard = dict(zip(lines, pool.map(lambda n: attempt(base, turns[n-1]), lines)))
        if all('error' in result for result in heard.values()):
            print('LOCAL_LISTEN 聞き取れないため、印を残して続けます', heard[lines[0]]['error'], flush=True)
        else:
            spans, owners = recording_tracks(base), voice_owners(turns)
            decided = answers(turns, [describe(turns, n, heard[n], spans, owners) for n in lines], heard)
            for n in reversed(lines):
                if decided[n] is None:
                    continue
                turns = replace(turns, n, decided[n])
                for turn in turns[n-1:n-1+len(decided[n])]:
                    if turn['speaker']:
                        turn['speaker_hint'] = turn['speaker']
    # 抜けの候補は、言葉が聞き取れたものだけを本文に入れる。
    return [t for t in turns if not any(t is gap for gap in gaps)], bool(lines)
