"""Text-only review of a copy of the speaker draft."""
import json
import shutil

from quality import UNKNOWN_SOUND, rows, write_draft
from transcribe import norm
from supplement import compare


def can_join(left, right):
    return (left.get('speaker') and left['speaker'] == right.get('speaker')
            and left['end'] <= right['start']
            and all(norm(t['text']) and not t.get('overlap') and not t.get('reaction')
                    for t in (left, right)))


def pages(items, limit=3200):
    start = size = 0
    for i, item in enumerate(items):
        length = len(item) + 1
        if i > start and size + length > limit:
            yield start, i
            start = i
            size = 0
        size += length
    if start < len(items):
        yield start, len(items)


def show(phase, items, start, end):
    print(phase, f'{start+1}-{end}/{len(items)}')
    if start:
        print('直前', items[start-1])
    print(*items[start:end], sep='\n')
    if end < len(items):
        print('直後', items[end])
    print(phase, '応答待ち', flush=True)


def ask(phase, fields):
    while True:
        try:
            answer = json.loads(input())
            if isinstance(answer, dict) and answer.keys() == fields:
                return answer
        except json.JSONDecodeError:
            pass
        print(phase, '応答を再送してください', sorted(fields), flush=True)


def review(draft, stage, supplement=None):
    turns = rows(draft/'transcript.jsonl')
    lines = {str(i): t for i, t in enumerate(turns, 1)}
    eligible = set()
    for i, (left, right) in enumerate(zip(turns, turns[1:]), 2):
        right.pop('join_previous', None)
        if can_join(left, right):
            eligible.add(i)
            if (right['start'] - left['end'] <= 0.5
                    and not left['text'].rstrip().endswith(tuple('。！？!?…」』'))):
                right['join_previous'] = True

    def boundary(i, t):
        mark = '+' if t.get('join_previous') else '-' if i in eligible else ' '
        return f"{i}{mark} {t['speaker']} {json.dumps(t['text'], ensure_ascii=False)}"

    items = [boundary(i, t) for i, t in enumerate(turns, 1)]
    for start, end in pages(items):
        show('LOCAL_BOUNDARIES', items, start, end)
        while True:
            reply = ask('LOCAL_BOUNDARIES', {'join', 'break'})
            if (all(isinstance(ids, list) and all(type(i) is int and start < i <= end
                    and i in eligible for i in ids) for ids in reply.values())
                    and not set(reply['join']).intersection(reply['break'])):
                break
            print('今回の範囲の連結可能な行番号を指定してください', flush=True)
        for i in reply['join']:
            turns[i-1]['join_previous'] = True
        for i in reply['break']:
            turns[i-1].pop('join_previous', None)

    blocks: list[list[str]] = []
    for key, t in lines.items():
        if not t.get('join_previous'):
            blocks.append([])
        blocks[-1].append(key)

    hints = compare(supplement, turns, stage)

    def block_text(keys):
        return ''.join(lines[k]['text'] for k in keys)

    def display(i):
        keys = blocks[i]
        first = lines[keys[0]]
        prior = lines[blocks[i-1][-1]] if i else None
        check = bool(prior and prior['speaker'] != first['speaker']
                     and norm(prior['text']) and norm(first['text'])
                     and not prior['text'].rstrip().endswith(tuple('。！？!?')))
        notes = {k:hints[k] for k in keys if k in hints}
        return json.dumps(dict(**(dict(candidates=notes) if notes else {}), speaker=first['speaker'], check_boundary=check,
            text=block_text(keys), parts={k:lines[k]['text'] for k in keys}), ensure_ascii=False)

    items = [display(i) for i in range(len(blocks))]
    for start, end in pages(items):
        show('LOCAL_TEXT', items, start, end)
        # Include both sides of a word split at a page boundary.
        allowed = {k for keys in blocks[max(0,start-1):end] for k in keys}
        while True:
            edits = ask('LOCAL_TEXT', {'corrections'})['corrections']
            if isinstance(edits, dict) and all(
                    k in allowed and norm(lines[k]['text']) and isinstance(v, str) and norm(v)
                    and len(v.splitlines()) == 1 and UNKNOWN_SOUND not in v for k, v in edits.items()):
                break
            print('今回の範囲と直前の発言の本文だけを指定してください', flush=True)
        for k, text in edits.items():
            lines[k]['text'] = text.strip()
        for i in range(max(0,start-1), min(len(blocks),end+1)):
            items[i] = display(i)

    shutil.copyfile(draft/'speakers.json', stage/'speakers.json')
    write_draft(stage, turns)
    items = [json.dumps([lines[keys[0]]['speaker'], block_text(keys)], ensure_ascii=False)
             for keys in blocks if norm(block_text(keys))]
    summary = ''
    for start, end in pages(items):
        if summary:
            print('ここまでの要約', json.dumps(summary, ensure_ascii=False))
        show('LOCAL_SUMMARY', items, start, end)
        while True:
            reply = ask('LOCAL_SUMMARY', {'summary'})['summary']
            if isinstance(reply, str) and reply.strip():
                summary = reply.strip()
                break
            print('ここまでの会話内容の要約を送ってください', flush=True)
    return summary
