"""Text-only review of a copy of the speaker draft."""
import json
from review_pages import pages

from quality import UNKNOWN_SOUND, rows, write_draft, validate_summary, validate_notes
from transcribe import norm
from supplement import compare


def can_join(left, right):
    return (left.get('speaker') and left['speaker'] == right.get('speaker')
            and left['end'] <= right['start']
            and all(norm(t['text']) and not t.get('overlap') and not t.get('reaction')
                    for t in (left, right)))


def show(phase, items, start, end):
    print(phase, f'{start+1}-{end}/{len(items)}')
    if start:
        print('直前', items[start-1])
    print(*items[start:end], sep='\n')
    if end < len(items):
        print('直後', items[end])
    print(phase, '応答待ち', flush=True)


def update(turns, reply, end, phase):
    """Validate the complete reply before changing any already displayed line."""
    required = {'LOCAL_BOUNDARIES': {'join','break'}, 'LOCAL_TEXT': {'corrections'},
                'LOCAL_SUMMARY_READ': {'read'}}[phase]
    if not isinstance(reply,dict) or not required <= reply.keys() <= required | {
            'lines','join','break','corrections','notes'}:
        raise ValueError('応答の項目を確認してください')
    if phase == 'LOCAL_SUMMARY_READ' and reply['read'] is not True:
        raise ValueError('表示範囲を通読して read: true を送ってください')
    proposed: dict[int,dict] = {}
    for field in ('lines','corrections'):
        changes = reply.get(field,{})
        if not isinstance(changes,dict):
            raise ValueError('行番号ごとに指定してください')
        for key,value in changes.items():
            if not key.isdecimal() or not 1 <= int(key) <= end or str(int(key)) != key:
                raise ValueError('表示済みの元の行番号を指定してください')
            i = int(key)-1
            t = proposed.setdefault(i,turns[i].copy())
            if (not norm(t['text']) or t.get('reaction') or t['text'] == UNKNOWN_SOUND
                    or not isinstance(value,str) or len(value.splitlines()) != 1
                    or not norm(value) or UNKNOWN_SOUND in value):
                raise ValueError('本文のある行に話者名または訂正文を指定してください')
            if field == 'lines':
                t['speaker'] = t['speaker_hint'] = value.strip()
            else:
                t['text'] = value.strip()

    notes = reply.get('notes', {})
    if not isinstance(notes, dict):
        raise ValueError('申し送りは行番号ごとに指定してください')
    for key, value in notes.items():
        if not key.isdecimal() or not 1 <= int(key) <= end or str(int(key)) != key:
            raise ValueError('表示済みの元の行番号を指定してください')
        validate_notes(value)
        i = int(key)-1
        t = proposed.setdefault(i, turns[i].copy())
        if value:
            t['notes'] = value
        else:
            t.pop('notes', None)

    def eligible(i):
        return can_join(proposed.get(i-1,turns[i-1]),proposed.get(i,turns[i]))

    join, split = reply.get('join',[]), reply.get('break',[])
    if (not all(isinstance(ids,list) and all(type(n) is int and 2 <= n <= end for n in ids)
                for ids in (join,split)) or set(join).intersection(split)
            or any(not eligible(n-1) for n in join)):
        raise ValueError('連結対象と話者を確認してください')
    for i,t in proposed.items():
        turns[i] = t
    # Speaker changes can invalidate either side of an earlier join.
    for i in range(1,len(turns)):
        if turns[i].get('join_previous') and not eligible(i):
            turns[i].pop('join_previous')
    for n in join:
        turns[n-1]['join_previous'] = True
    for n in split:
        turns[n-1].pop('join_previous',None)


def ask(phase, turns, end):
    while True:
        try:
            reply = json.loads(input())
            if isinstance(reply,dict) and reply.keys() == {'lookup'}:
                ids = reply['lookup']
                if not isinstance(ids,list) or not ids or not all(type(i) is int and 1 <= i <= end for i in ids):
                    raise ValueError('表示済みの行番号を指定してください')
                for i in ids:
                    t = turns[i-1]
                    print('LOOKUP',json.dumps([i,t['speaker'],t['text']],ensure_ascii=False),flush=True)
                continue
            update(turns,reply,end,phase)
            return reply
        except ValueError as exc:
            print(phase,'再送してください',str(exc),flush=True)


def blocks(turns):
    groups: list[list[int]] = []
    for n,t in enumerate(turns,1):
        if not t.get('join_previous'):
            groups.append([])
        groups[-1].append(n)
    return groups


def review(draft, stage, supplement=None, *, check=None):
    turns = rows(draft/'transcript.jsonl')
    anchors = json.loads((draft/'speakers.json').read_text())
    for left,right in zip(turns,turns[1:]):
        right.pop('join_previous', None)
        if (can_join(left,right) and right['start'] - left['end'] <= 0.5
                and not left['text'].rstrip().endswith(tuple('。！？!?…」』'))):
            right['join_previous'] = True

    def boundary(i,t):
        eligible = i > 1 and can_join(turns[i-2],t)
        mark = '+' if t.get('join_previous') else '-' if eligible else ' '
        return f"{i}{mark} {t['speaker']} {json.dumps(t['text'], ensure_ascii=False)}"

    items = [boundary(i,t) for i,t in enumerate(turns,1)]
    for start,end in pages(items):
        show('LOCAL_BOUNDARIES',items,start,end)
        ask('LOCAL_BOUNDARIES',turns,end)
        if end < len(items):
            for i in (end-1,end):
                items[i] = boundary(i+1,turns[i])

    if check:
        check('発言の区切りのための全文通読')
        check('発言の区切りの修正反映')

    hints = compare(supplement,turns,stage)
    for phase in ('LOCAL_TEXT','LOCAL_SUMMARY_READ'):
        groups = blocks(turns)
        def display(keys):
            first = turns[keys[0]-1]
            prior = turns[keys[0]-2] if keys[0] > 1 else None
            parts = {str(n):turns[n-1]['text'] for n in keys}
            text = ''.join(parts.values())
            span = str(keys[0]) if len(keys)==1 else f'{keys[0]}-{keys[-1]}'
            item = dict(line=span,speaker=first['speaker'],text=text)
            handoff = {str(n): turns[n-1]['notes'] for n in keys if turns[n-1].get('notes')}
            if handoff:
                item['notes'] = handoff
            if phase == 'LOCAL_TEXT':
                if len(keys)>1:
                    item['parts'] = parts
                if (prior and prior['speaker'] != first['speaker'] and norm(prior['text'])
                        and norm(text) and not prior['text'].rstrip().endswith(tuple('。！？!?'))):
                    item['check_boundary'] = True
                notes = {k:hints[k] for k in parts if k in hints}
                if notes:
                    item['candidates'] = notes
            return json.dumps(item,ensure_ascii=False)

        items = [display(keys) for keys in groups]
        for start,end in pages(items):
            show(phase,items,start,end)
            if phase == 'LOCAL_TEXT':
                print('原音なしでは判断できない箇所は notes に行番号ごとの申し送りを記録。'
                      '例: {"corrections":{},"notes":{"35":[{"category":"本文・辞書",'
                      '"detail":"原音で語句を確認する"}]}}', flush=True)
            ask(phase,turns,groups[end-1][-1])
            if end < len(groups):
                # Only the last displayed block and the following boundary can
                # affect the next page's context. Keep original line IDs stable.
                last = groups[end-1][-1]
                items[end-1] = display(blocks(turns[:last])[-1])
                items[end] = display(groups[end])

        if check:
            if phase == 'LOCAL_TEXT':
                check('誤認識訂正のための全文通読')
                check('誤認識の訂正反映')
            else:
                check('要約作成のための全文通読')

    print('LOCAL_SUMMARY 全範囲の通読チェック完了。会議全体を200文字以内で要約してください。', flush=True)
    while True:
        try:
            reply = json.loads(input())
            if not isinstance(reply, dict) or reply.keys() != {'summary'}:
                raise ValueError('会議全体の要約だけを送ってください')
            summary = validate_summary(reply['summary'])
            print(f'LOCAL_SUMMARY_CHECK OK ({len(summary)}/200文字)', flush=True)
            break
        except ValueError as exc:
            print('LOCAL_SUMMARY 再送してください', str(exc), flush=True)

    for t in turns:
        if t.get('speaker_hint'):
            anchors.setdefault(t['speaker'],[])
    for name,times in list(anchors.items()):
        spans = [(t['start'],t['end']) for t in turns if t['speaker']==name]
        if spans:
            anchors[name] = [at for at in times if any(a<=at<=b for a,b in spans)]
        else:
            del anchors[name]
    (stage/'speakers.json').write_text(json.dumps(anchors,ensure_ascii=False)+'\n')
    write_draft(stage,turns)
    if check:
        check('会議全体の要約作成（200文字以内）')
    return summary
