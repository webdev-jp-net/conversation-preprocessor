"""まとめて部分聞き取り。判別不明音を、なければ言葉の原音確認が残る行を、まとめて聞いて直す。"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from improve import GAP, restore_gaps
from evidence import SILENT, check_speaker, record
from local_quality_review import revise_output
from partial_listen import hear
from partial_listen_apply import replace
from quality import HEARD, PENDING_READ, UNKNOWN_SOUND, open_notes, rows, write_draft
from review_pages import pages
from speakers import prune_anchors, recording_tracks, surroundings, voice_owners
from transcribe import exit_on_signal, norm, save

SHORTEST_GAP = .5
HEARD_GAPS = 'heard-gaps.json'  # 聞いて言葉がなかった区間。一次認識をやり直すと一緒に消える


def heard_gaps(base):
    path = base/HEARD_GAPS
    return json.loads(path.read_text()) if path.is_file() else []


def mark_gaps(base, turns):
    """Add a marked row for every voice still without words, and return those rows."""
    known = heard_gaps(base)
    turns = list(turns)
    restore_gaps(base, rows(base/'transcript.jsonl'), turns)
    turns = [t for t in turns if t['text'] != GAP or t['end']-t['start'] >= SHORTEST_GAP
             and not any(a <= t['start'] and t['end'] <= b for a, b in known)]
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


def only_neighbours(turns, n, result):
    """A widened interval can return nothing but words the lines around it already hold."""
    turn = turns[n-1]
    around = norm(''.join(t['text'] for t in turns[max(0, n-4):n+3] if t is not turn))
    return (result['start'] < turn['start'] or result['end'] > turn['end']) and norm(result['text']) in around


def check_answer(base, turns, n, parts, result, spans, owners):
    """Refuse an answer that drops what was heard or claims more than was done."""
    if parts is None:
        if 'error' not in result:
            raise ValueError(f'{n}行目は聞き取れています。発言を指定してください')
        return
    if 'error' in result:
        raise ValueError(f'{n}行目は聞けていません。null を指定してください')
    changed = replace(turns, n, parts)
    if not parts and not only_neighbours(turns, n, result):
        raise ValueError(f"{n}行目は「{result['text']}」と聞こえています。取り除けません")
    if any(map(doubts_words, changed[n-1:n-1+len(parts)])):
        raise ValueError(f'{n}行目は聞き終えています。言葉の申し送りを外すか、原音確認済みに書き換えてください')
    for part in parts:
        if any(note['category'] != '本文・辞書' and note['detail'].startswith(HEARD) for note in part.get('notes', [])):
            raise ValueError(f'{n}行目の話者と区切りは、ここでは確認済みにできません')
        if turns[n-1]['text'] == UNKNOWN_SOUND or part['speaker'] != turns[n-1]['speaker']:
            check_speaker(base, part, spans, owners, final=False)


def answers(base, turns, items, heard, spans, owners):
    """Read one decision per displayed line; nothing changes until all of them are valid."""
    result: dict = {}
    lines = list(items)
    for start, end in pages(list(items.values())):
        print('PARTIAL_LISTEN_ALL', f'{start+1}-{end}/{len(items)}')
        print(*(items[n] for n in lines[start:end]), sep='\n')
        print('PARTIAL_LISTEN_ALL 応答待ち', flush=True)
        shown = lines[start:end]
        while True:
            try:
                reply = json.loads(input())
                parts = reply.get('lines') if isinstance(reply, dict) else None
                if not isinstance(parts, dict) or set(parts) != {str(n) for n in shown}:
                    raise ValueError('表示した行番号のすべてに答えてください')
                for n in shown:
                    check_answer(base, turns, n, parts[str(n)], heard[n], spans, owners)
                result.update({n: parts[str(n)] for n in shown})
                break
            except (ValueError, TypeError, KeyError) as exc:
                print('PARTIAL_LISTEN_ALL 再送してください', str(exc), flush=True)
    return result


def fill(base, turns):
    """Settle every unknown sound, or else every doubted wording, by what was heard.

    Return the turns and the gaps that turned out to hold no words.
    """
    turns, gaps = mark_gaps(base, turns)
    lines = [n for n, t in enumerate(turns, 1) if t['text'] == UNKNOWN_SOUND] or [
        n for n, t in enumerate(turns, 1) if doubts_words(t)]
    if not lines:
        return turns, []
    with ThreadPoolExecutor(4) as pool:
        heard = dict(zip(lines, pool.map(lambda n: attempt(base, turns[n-1]), lines)))
    if all('error' in result for result in heard.values()):
        raise RuntimeError(f"原音を聞けませんでした: {heard[lines[0]]['error']}")
    spans, owners = recording_tracks(base), voice_owners(turns)
    for n in lines:
        if 'error' not in heard[n]:
            record(base, 'heard', turns[n-1]['start'], turns[n-1]['end'], sound=heard[n]['sound'])
    # 言葉のない音は、判断を挟まずに取り除く。
    decided: dict = {n: [] for n in lines if turns[n-1]['text'] == UNKNOWN_SOUND and heard[n].get('sound') in SILENT}
    items = {n: json.dumps(dict(line=n, start=turns[n-1]['start'], end=turns[n-1]['end'], speaker=turns[n-1]['speaker'],
                             text=turns[n-1]['text'], notes=open_notes(turns[n-1]), heard=heard[n],
                             **surroundings(turns, n, spans, owners)), ensure_ascii=False)
             for n in lines if n not in decided}
    if items:
        decided.update(answers(base, turns, items, heard, spans, owners))
    silent = [[turns[n-1]['start'], turns[n-1]['end']] for n in lines
              if decided[n] == [] and any(turns[n-1] is gap for gap in gaps)]
    for n in reversed(lines):
        if decided[n] is not None:
            turns = replace(turns, n, decided[n])
    # 抜けの候補は、言葉が聞き取れたものだけを本文に入れる。聞けなかったものは、次の実行でまた候補になる。
    return [t for t in turns if not any(t is gap for gap in gaps)], silent


def words_added(before, after):
    spoken_at = lambda turns: {t['start'] for t in turns if t['text'] != UNKNOWN_SOUND}
    return bool(spoken_at(after)-spoken_at(before))


def edit(stage, base, silent):
    before = rows(stage/'transcript.jsonl')
    metadata = json.loads((stage/'metadata.json').read_text())
    if metadata.get(PENDING_READ) and not (mark_gaps(base, before)[1] or any(t['text'] == UNKNOWN_SOUND for t in before)):
        raise ValueError('言葉を入れた後の通読が済んでいません。先に通読改善を行ってください')
    turns, found = fill(base, before)
    # 言葉が入ったら、通読改善が済むまで先の工程へ進ませない。
    if words_added(before, turns):
        save(stage/'metadata.json', dict(metadata, **{PENDING_READ: True}))
    silent.extend(found)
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
        silent: list = []
        code = revise_output(recording, lambda stage, base: edit(stage, base, silent))
        base = recording/json.loads((recording/'output/metadata.json').read_text())['initial']
        if not code and silent:
            save(base/HEARD_GAPS, heard_gaps(base)+silent)
    except (OSError, RuntimeError, ValueError, KeyError, EOFError) as exc:
        parser.error(str(exc))
    if not code:
        turns = rows(recording/'output/transcript.jsonl')
        gaps = mark_gaps(base, turns)[1]
        print('PARTIAL_LISTEN_ALL OK', f"残り 判別不明音{sum(t['text'] == UNKNOWN_SOUND for t in turns)}件",
              f'文字のない声{len(gaps)}件',
              f'言葉の疑い{sum(map(doubts_words, turns))}件', recording/'output/transcript.md', flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
