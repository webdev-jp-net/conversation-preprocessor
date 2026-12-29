"""まとめて部分聞き取り。判別不明音を、なければ言葉の原音確認が残る行を、まとめて聞いて直す。"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from improve import GAP, restore_gaps
from local_quality_review import revise_output
from partial_listen import hear
from partial_listen_apply import replace
from quality import UNKNOWN_SOUND, open_notes, rows, write_draft
from review_pages import pages
from speakers import prune_anchors, recording_tracks, surroundings, voice_owners
from transcribe import exit_on_signal, save

SHORTEST_GAP = .5


def mark_gaps(base, turns):
    """Add a marked row for every voice the transcript has no words for, and return those rows."""
    turns = list(turns)
    restore_gaps(base, rows(base/'transcript.jsonl'), turns)
    turns = [t for t in turns if t['text'] != GAP or t['end']-t['start'] >= SHORTEST_GAP]
    gaps = [t for t in turns if t['text'] == GAP]
    for turn in gaps:
        turn.update(text=UNKNOWN_SOUND, flags=[])
    return turns, gaps


def doubts_words(turn):
    return any(note['category'] == '本文・辞書' for note in open_notes(turn))


def attempt(base, turn):
    try:
        return hear(base, turn['start'], turn['end'])
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        return {'error': str(exc)}


def answers(turns, items, heard):
    """Read one decision per displayed line; nothing changes until all of them are valid."""
    result: dict = {}
    lines = list(heard)
    for start, end in pages(items):
        print('PARTIAL_LISTEN_ALL', f'{start+1}-{end}/{len(items)}')
        print(*items[start:end], sep='\n')
        print('PARTIAL_LISTEN_ALL 応答待ち', flush=True)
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
                        changed = replace(turns, n, parts[str(n)])
                        if any(map(doubts_words, changed[n-1:n-1+len(parts[str(n)])])):
                            raise ValueError(f'{n}行目は聞き終えています。言葉の申し送りを外すか、原音確認済みに書き換えてください')
                result.update({n: parts[str(n)] for n in shown})
                break
            except (ValueError, TypeError, KeyError) as exc:
                print('PARTIAL_LISTEN_ALL 再送してください', str(exc), flush=True)
    return result


def fill(base, turns):
    """Return the turns with every unknown sound, or else every doubted wording, settled by what was heard."""
    gaps: list = []
    if any(t['text'] == UNKNOWN_SOUND for t in turns):
        turns, gaps = mark_gaps(base, turns)
        lines = [n for n, t in enumerate(turns, 1) if t['text'] == UNKNOWN_SOUND]
    else:
        lines = [n for n, t in enumerate(turns, 1) if doubts_words(t)]
    if not lines:
        return turns
    with ThreadPoolExecutor(4) as pool:
        heard = dict(zip(lines, pool.map(lambda n: attempt(base, turns[n-1]), lines)))
    if all('error' in result for result in heard.values()):
        raise RuntimeError(f"原音を聞けませんでした: {heard[lines[0]]['error']}")
    spans, owners = recording_tracks(base), voice_owners(turns)
    items = [json.dumps(dict(line=n, start=turns[n-1]['start'], end=turns[n-1]['end'], speaker=turns[n-1]['speaker'],
                             text=turns[n-1]['text'], notes=open_notes(turns[n-1]), heard=heard[n],
                             **surroundings(turns, n, spans, owners)), ensure_ascii=False) for n in lines]
    decided = answers(turns, items, heard)
    for n in reversed(lines):
        if decided[n] is not None:
            turns = replace(turns, n, decided[n])
    # 抜けの候補は、言葉が聞き取れたものだけを本文に入れる。
    return [t for t in turns if not any(t is gap for gap in gaps)]


def edit(stage, base):
    turns = fill(base, rows(stage/'transcript.jsonl'))
    write_draft(stage, turns)
    anchors = json.loads((stage/'speakers.json').read_text())
    for turn in turns:
        if turn['speaker']:
            anchors.setdefault(turn['speaker'], [])
    prune_anchors(turns, anchors)
    save(stage/'speakers.json', anchors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    recording = parser.parse_args().recording.resolve()
    exit_on_signal()
    try:
        code = revise_output(recording, edit)
    except (OSError, RuntimeError, ValueError, KeyError, EOFError) as exc:
        parser.error(str(exc))
    if not code:
        turns = rows(recording/'output/transcript.jsonl')
        print('PARTIAL_LISTEN_ALL OK', f"残り 判別不明音{sum(t['text'] == UNKNOWN_SOUND for t in turns)}件",
              f'言葉の疑い{sum(map(doubts_words, turns))}件', recording/'output/transcript.md', flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
