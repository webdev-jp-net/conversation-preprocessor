"""まとめて部分聞き取り。判別不明音を聞いて言葉にする。なければ言葉の疑いを、読みを決めてから1回だけ聞いて片づける。"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from improve import GAP, restore_gaps
from evidence import SILENT, check_speaker, check_voices, context_note, earlier, last, record, solo_voices, unlike
from local_quality_review import revise_output
from partial_listen import hear
from partial_listen_apply import replace
from quality import CONTEXT, HEARD, PENDING_READ, UNKNOWN_SOUND, open_notes, refuse_claims, rows, validate_notes, write_draft
from review_pages import pages
from series_dictionary import load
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


def attempts(base, turns, lines):
    """Hear these lines side by side. Each result is kept as soon as it arrives."""
    with ThreadPoolExecutor(4) as pool:
        heard = dict(zip(lines, pool.map(lambda n: attempt(base, turns[n-1]), lines)))
    if lines and all('error' in result for result in heard.values()):
        raise RuntimeError(f"原音を聞けませんでした: {heard[lines[0]]['error']}")
    return heard


def only_neighbours(turns, n, result):
    """The answer may hold nothing but words the lines around it already have."""
    around = norm(''.join(t['text'] for t in turns[max(0, n-4):n+3] if t is not turns[n-1]))
    return len(norm(result['text'])) > 2 and norm(result['text']) in around


def check_answer(base, turns, n, parts, result, spans, owners):
    """Refuse an answer that drops what was heard or claims more than was done."""
    if parts is None:
        if 'error' not in result:
            raise ValueError(f'{n}行目は聞き取れています。発言を指定してください')
        return
    if 'error' in result:
        raise ValueError(f'{n}行目は聞けていません。null を指定してください')
    replace(turns, n, parts)
    if not parts:
        if not only_neighbours(turns, n, result):
            raise ValueError(f"{n}行目は「{result['text']}」と聞こえています。取り除けません")
        return
    check_voices(base, turns[n-1], parts, spans, owners)
    for part in parts:
        refuse_claims(part.get('notes', []), [])
        if any(note['category'] == '本文・辞書' for note in part.get('notes', [])):
            raise ValueError(f'{n}行目は聞き終えています。言葉の申し送りは残せません。文脈と辞書で決めてください')
        check_speaker(base, part, spans, owners, final=False)


def hear_missing(base, turns, n, parts, result, spans, owners):
    """Hear one person's own voice whose words the first hearing left out. Return whether anything was added."""
    missing = [p for p in parts or [] if isinstance(p, dict) and 'text' in p and p['text'] is None]
    for part in missing:
        alone = [(a, b) for a, b, name in solo_voices(turns[n-1], spans, owners)
                 if name == part.get('speaker') and a < part['end'] and part['start'] < b]
        if not alone:
            raise ValueError(f'{n}行目で text を null にできるのは、1人だけの声が続く部分です')
        found = attempt(base, dict(start=alone[0][0], end=alone[0][1]))
        if 'error' in found:
            raise ValueError(f"{n}行目の{alone[0][0]:.2f}秒からの声は聞けませんでした（{found['error']}）。聞こえている言葉で答えてください")
        extra = {key: found[key] for key in ('start', 'end', 'text')}
        if extra in result.setdefault('more', []):
            raise ValueError(f"{n}行目の{alone[0][0]:.2f}秒からの声は「{found['text']}」と聞き終えています。言葉を書いてください")
        result['more'].append(extra)
    return bool(missing)


def converse(items, check, tag, keep=lambda n, answer: None):
    """Show the items page by page and read one valid decision per line.

    check(n, answer) refuses with ValueError. It may return a new item to show when more was heard.
    """
    result: dict = {}
    lines = list(items)
    for start, end in pages(list(items.values())):
        print(tag, f'{start+1}-{end}/{len(items)}')
        print(*(items[n] for n in lines[start:end]), sep='\n')
        print(tag, '応答待ち', flush=True)
        shown = lines[start:end]
        while True:
            try:
                reply = json.loads(input())
                answers = reply.get('lines') if isinstance(reply, dict) else None
                if not isinstance(answers, dict) or set(answers) != {str(n) for n in shown}:
                    raise ValueError('表示した行番号のすべてに答えてください')
                added = [item for n in shown if (item := check(n, answers[str(n)]))]
                if added:
                    print(*added, sep='\n')
                    raise ValueError('聞き足した言葉を more に示しました。null を言葉に置き換えてください')
                result.update({n: answers[str(n)] for n in shown})
                for n in shown:
                    keep(n, result[n])
                break
            except (ValueError, TypeError, KeyError) as exc:
                print(tag, '再送してください', str(exc), flush=True)
    return result


def shown_item(base, turns, n, spans, owners, **more):
    turn = turns[n-1]
    before = earlier(base, turn)
    return json.dumps(dict(line=n, start=turn['start'], end=turn['end'], speaker=turn['speaker'], text=turn['text'],
                           notes=open_notes(turn), **more, **({'earlier': before} if before and 'heard' not in more else {}),
                           **surroundings(turns, n, spans, owners)), ensure_ascii=False)


def fill(base, turns):
    """Put words to every unknown sound by what was heard.

    Return the turns and the gaps that turned out to hold no words.
    """
    turns, gaps = mark_gaps(base, turns)
    lines = [n for n, t in enumerate(turns, 1) if t['text'] == UNKNOWN_SOUND]
    if not lines:
        return turns, []
    heard = attempts(base, turns, lines)
    spans, owners = recording_tracks(base), voice_owners(turns)
    # 言葉のない音は、判断を挟まずに取り除く。
    decided: dict = {n: [] for n in lines if heard[n].get('sound') in SILENT}

    def check(n, parts):
        if hear_missing(base, turns, n, parts, heard[n], spans, owners):
            return shown_item(base, turns, n, spans, owners, heard=heard[n])
        check_answer(base, turns, n, parts, heard[n], spans, owners)

    decided.update(converse({n: shown_item(base, turns, n, spans, owners, heard=heard[n])
                             for n in lines if n not in decided}, check, 'PARTIAL_LISTEN_ALL'))
    silent = [[turns[n-1]['start'], turns[n-1]['end']] for n in lines
              if decided[n] == [] and any(turns[n-1] is gap for gap in gaps)]
    for n in reversed(lines):
        parts = decided[n]
        if parts is None:
            continue
        turns = replace(turns, n, parts)
        sound = heard[n].get('text', '')+''.join(more['text'] for more in heard[n].get('more', []))
        if parts and unlike(''.join(part['text'] for part in parts), sound):
            turns[n-1]['notes'] = [*turns[n-1].get('notes', []), context_note(sound)]
    # 抜けの候補は、言葉が聞き取れたものだけを本文に入れる。聞けなかったものは、次の実行でまた候補になる。
    return [t for t in turns if not any(t is gap for gap in gaps)], silent


def check_reading(turn, answer, once=True):
    """A reading names the words in doubt and every other candidate, before anything is heard."""
    if not isinstance(answer, dict) or answer.keys() != {'text', 'choices'}:
        raise ValueError('text と choices を指定してください')
    text, choices = answer['text'], answer['choices']
    if not isinstance(text, str) or not norm(text) or len(text.splitlines()) != 1 or UNKNOWN_SOUND in text:
        raise ValueError('本文を1行で指定してください')
    if not isinstance(choices, list) or not choices:
        raise ValueError(f"「{turn['text']}」の疑いのある言葉を、choices に1つ以上指定してください")
    for choice in choices:
        if not isinstance(choice, dict) or choice.keys() != {'word', 'others'} or not isinstance(choice['others'], list):
            raise ValueError('choices には word と others を指定してください')
        words = [choice['word'], *choice['others']]
        if not all(isinstance(word, str) and norm(word) for word in words) or len(set(map(norm, words))) != len(words):
            raise ValueError('候補には、互いに違う言葉を指定してください')
        if choice['word'] not in text or once and text.count(choice['word']) != 1:
            raise ValueError(f"「{choice['word']}」を text の中に{'1回だけ' if once else ''}入れてください")


def match(reading, heard):
    """Return the text the sound supports, or None unless exactly one candidate is heard for every word."""
    text = reading['text']
    for choice in reading['choices']:
        hits = [word for word in (choice['word'], *choice['others']) if norm(word) in norm(heard)]
        if len(hits) != 1 or text.count(choice['word']) != 1:
            return None
        text = text.replace(choice['word'], hits[0])
    return text


def settle(base, turns, terms):
    """Settle every doubted wording: read first, and hear once only where the candidates differ.

    Change the turns in place and return how each line was settled, to be recorded once the output passes its check.
    """
    lines = [n for n, t in enumerate(turns, 1) if doubts_words(t)]
    if not lines:
        return []
    spans, owners = recording_tracks(base), voice_owners(turns)

    def kept(n):
        entry = last(base, 'reading', turns[n-1]['start'], turns[n-1]['end'])
        return entry if entry and entry['was'] == turns[n-1]['text'] else None

    unread = [n for n in lines if not kept(n)]
    # 読みは受け付けたページごとに残す。聞いた後に書き換えられないようにするため。
    converse({n: shown_item(base, turns, n, spans, owners) for n in unread},
             lambda n, answer: check_reading(turns[n-1], answer), 'PARTIAL_LISTEN_READ',
             lambda n, answer: record(base, 'reading', turns[n-1]['start'], turns[n-1]['end'],
                                      was=turns[n-1]['text'], **answer))
    readings = {n: kept(n) for n in lines}
    split = [n for n in lines if any(choice['others'] for choice in readings[n]['choices'])]
    heard = attempts(base, turns, split)
    done, rest, extra = {}, {}, {}
    for n in lines:
        if n not in split:
            words = '」「'.join(choice['word'] for choice in readings[n]['choices'])
            done[n] = (readings[n]['text'], 'context', dict(
                category='本文・辞書', detail=f'{CONTEXT}。原音は聞いていない。選んだ言葉は「{words}」'))
        elif 'error' not in heard[n]:
            text = match(readings[n], heard[n]['text'])
            # 疑った言葉が合っていても、行全体が音と違えば、ほかの誤りや抜けがある。
            if text and not unlike(text, heard[n]['text']):
                done[n] = (text, 'match', None)
            else:
                reading = {key: readings[n][key] for key in ('text', 'choices')}
                rest[n] = shown_item(base, turns, n, spans, owners, reading=reading, heard=heard[n])

    def check_final(n, answer):
        notes = answer.pop('notes', []) if isinstance(answer, dict) else []
        check_reading(turns[n-1], answer, once=False)
        validate_notes(notes)
        refuse_claims(notes, [])
        if any(note['category'] == '本文・辞書' for note in notes):
            raise ValueError(f'{n}行目の言葉は、ここで1つに決めてください')
        if any(choice['others'] for choice in answer['choices']):
            raise ValueError(f'{n}行目は聞き終えています。others を空にして、言葉を1つに決めてください')
        extra[n] = notes

    for n, answer in converse(rest, check_final, 'PARTIAL_LISTEN_DECIDE').items():
        sound = heard[n]['text']
        known = all(norm(c['word']) in norm(sound) or norm(c['word']) in terms for c in answer['choices'])
        done[n] = (answer['text'], 'again', None if known else context_note(sound))
    for n, (text, how, note) in done.items():
        turn = turns[n-1]
        notes = [old for old in turn['notes'] if old['category'] != '本文・辞書' or old['detail'].startswith((HEARD, CONTEXT))]
        turn.update(text=text, notes=[*notes, *extra.get(n, []), *([note] if note else [])])
        if not turn['notes']:
            del turn['notes']
    return [(turns[n-1]['start'], turns[n-1]['end'], how) for n, (_, how, _) in done.items()]


def words_added(before, after):
    spoken_at = lambda turns: {t['start'] for t in turns if t['text'] != UNKNOWN_SOUND}
    return bool(spoken_at(after)-spoken_at(before))


def edit(stage, base, silent, settled, dictionary):
    before = rows(stage/'transcript.jsonl')
    metadata = json.loads((stage/'metadata.json').read_text())
    if metadata.get(PENDING_READ) and not (mark_gaps(base, before)[1] or any(t['text'] == UNKNOWN_SOUND for t in before)):
        raise ValueError('言葉を入れた後の通読が済んでいません。先に通読改善を行ってください')
    turns, found = fill(base, before)
    if not any(t['text'] == UNKNOWN_SOUND for t in before) and not words_added(before, turns):
        settled.extend(settle(base, turns, {norm(row[0]) for row in load(dictionary)}))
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
        settled: list = []
        code = revise_output(recording, lambda stage, base: edit(stage, base, silent, settled, recording.parent/'dictionary.tsv'))
        base = recording/json.loads((recording/'output/metadata.json').read_text())['initial']
        for start, end, how in settled if not code else ():
            record(base, 'settled', start, end, how=how)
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
