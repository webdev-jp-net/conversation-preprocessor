"""Text-only review of a copy of the speaker draft."""
import json
import os
import shutil
from review_pages import pages

from quality import UNKNOWN_SOUND, continues, previous_speech, rows, write_draft, refuse_claims, validate_summary, validate_notes
from transcribe import norm, spoken
from supplement import compare
import local_reader


def can_join(left, right):
    return continues(left, right) and all(norm(t['text']) and spoken(t) for t in (left, right))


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
    required = {'LOCAL_BOUNDARIES': {'join','break'}, 'LOCAL_TEXT': {'corrections'}}[phase]
    if not isinstance(reply,dict) or not required <= reply.keys() <= required | {
            'lines','join','break','corrections','notes'}:
        raise ValueError('応答の項目を確認してください')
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
            if (not norm(t['text']) or not spoken(t) or t['text'] == UNKNOWN_SOUND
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
        refuse_claims(value, turns[i].get('notes', []))
        t = proposed.setdefault(i, turns[i].copy())
        if value:
            t['notes'] = value
        else:
            t.pop('notes', None)

    def eligible(i):
        left = previous_speech(turns,i)
        return can_join(proposed.get(left,turns[left]),proposed.get(i,turns[i]))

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


READER_ATTEMPTS = 3


# Putting senseless words right takes an understanding of the whole meeting.
MAIN_STEP = 3


def read_through(turns, stage, dictionary=None, supplement=None):
    """Dedicated readers grasp the meeting as its summary and correct the transcript in that light.

    With a supplement given, even an empty one, the agent that started the command does MAIN_STEP itself.
    """
    summary = ''
    for number, instruction in enumerate(local_reader.instructions(), 1):
        if number == MAIN_STEP and supplement is not None:
            main_read(turns, stage/'main', instruction, dictionary, summary, supplement)
            continue
        summary = read_once(turns, stage/f'reader-{number}', instruction, dictionary, summary) or summary
    return summary


def read_once(turns, folder, instruction, dictionary=None, summary=''):
    """Apply one reader's corrections and return the summary it was asked for."""
    # The program hands over the instruction itself; nothing here waits on the reviewing agent.
    prompt, token = local_reader.prepare(folder, turns, instruction, dictionary, summary)
    print('LOCAL_READER_INSTRUCTION', json.dumps(instruction, ensure_ascii=False))
    for attempt in range(1, READER_ATTEMPTS+1):
        print(f'LOCAL_READER 専任の担当が全体を通読しています（{attempt}回目）', flush=True)
        try:
            session, answer = local_reader.launch(folder, prompt)
            result = local_reader.collect(folder, token, session, answer)
            if 'summary' in instruction:
                result['summary'] = validate_summary(result['summary'])
            break
        except (ValueError, RuntimeError) as exc:
            # Sent back: a fresh reader starts again from the same instruction.
            print('LOCAL_READER 差し戻し', str(exc), flush=True)
    else:
        raise RuntimeError(f'全体の通読を{READER_ATTEMPTS}回差し戻しても完了できませんでした')
    apply_result(turns, result)
    return result['summary']


def main_read(turns, folder, instruction, dictionary=None, summary='', supplement=''):
    """The agent that started the command reads the whole meeting itself and corrects it."""
    folder.mkdir(parents=True, exist_ok=True)
    lines = [dict(line=n, start=t['start'], speaker=t['speaker'], text=t['text'],
                  join_previous=bool(t.get('join_previous')),
                  **({'notes': [note['detail'] for note in t['notes']]} if t.get('notes') else {}))
             for n, t in enumerate(turns, 1)]
    (folder/'transcript.json').write_text(
        '[\n' + ',\n'.join(json.dumps(line, ensure_ascii=False) for line in lines) + '\n]\n', encoding='utf-8')
    if dictionary and dictionary.is_file():
        shutil.copyfile(dictionary, folder/'dictionary.tsv')
    if supplement.strip():
        (folder/'supplement.txt').write_text(supplement, encoding='utf-8')
    print('LOCAL_MAIN_READ 起動したあなた自身が読んで直す。担当やサブエージェントに任せない。', instruction)
    for name, use in (('transcript.json', '本文'), ('dictionary.tsv', '辞書'),
                      ('supplement.txt', '間違いも多い別の聞き取り。会話の意味と音の両方に合うときだけ手掛かりにする')):
        if (folder/name).is_file():
            print('LOCAL_MAIN_READ_FILE', folder/name, use)
    print('LOCAL_MAIN_READ_SUMMARY', json.dumps(summary, ensure_ascii=False))
    print('Read（なければ cat や sed）で全部を開いて読み終えてから、直した内容を1行の JSON で送る。'
          '例: {"corrections":{"35":"誤認識です。"},"lines":{"12":"名前太郎"},"join":[13],"break":[]}')
    session = local_reader.running_session()
    if not session:
        print('LOCAL_MAIN_READ 注意: セッション記録がない環境のため、全行を開いたかを確かめられません')
    while True:
        print('LOCAL_MAIN_READ 応答待ち', flush=True)
        try:
            result = json.loads(input())
            if not isinstance(result, dict) or not result.keys() <= local_reader.FIELDS - {'token', 'summary'}:
                raise ValueError('corrections・lines・join・break だけを指定してください')
            result = local_reader.checked(result)
            missing = local_reader.unread(folder, session) if session else {}
            if missing:
                raise ValueError('画面に出ていない行があります。Read で開いて読んでから送り直してください: '
                                 + json.dumps(missing, ensure_ascii=False))
        except EOFError:
            raise RuntimeError('起動したエージェントが直した内容を返さなかったため、既存の成果物を維持します') from None
        except ValueError as exc:
            print('LOCAL_MAIN_READ 再送', exc, flush=True)
            continue
        if not apply_result(turns, result, 'LOCAL_MAIN_READ'):
            return
        print('LOCAL_MAIN_READ 再送 反映できなかった分だけを直して送ってください。取り下げる場合は {} を送ってください', flush=True)


def apply_result(turns, result, label='LOCAL_READER'):
    """Apply one reading's corrections, show each change, and return what was refused."""
    names = {t['speaker'] for t in turns if t.get('speaker')}
    changes = [({'lines': {key: value}}, 'lines', [int(key)]) for key, value in result['lines'].items()]
    # A word split over neighbouring lines is corrected on all of them or on none.
    run: dict[str,str] = {}
    for key in sorted(result['corrections'], key=int):
        if run and int(key) != int(next(reversed(run))) + 1:
            changes.append(({'corrections': run}, 'corrections', [int(k) for k in run]))
            run = {}
        run[key] = result['corrections'][key]
    if run:
        changes.append(({'corrections': run}, 'corrections', [int(k) for k in run]))
    changes += [({'break': [n]}, 'break', [n]) for n in result['break']]
    changes += [({'join': [n]}, 'join', [n]) for n in result['join']]
    applied = dict.fromkeys(('lines','corrections','break','join'), 0)
    rejected = []
    for change, field, numbers in changes:
        before = [(n, turns[n-1]['speaker'], turns[n-1]['text'], bool(turns[n-1].get('join_previous')))
                  for n in numbers if 1 <= n <= len(turns)]
        try:
            if field == 'lines' and not set(change['lines'].values()) <= names:
                raise ValueError('本文に出ている話者名を指定してください')
            update(turns, {'corrections': {}, **change}, len(turns), 'LOCAL_TEXT')
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            rejected.append({'field': field, 'lines': numbers, 'reason': str(exc)})
            continue
        applied[field] += len(numbers)
        for n, speaker, text, joined in before:
            t = turns[n-1]
            was, now = ((speaker, t['speaker']) if field == 'lines' else (text, t['text'])
                        if field == 'corrections' else (joined, bool(t.get('join_previous'))))
            if was != now:
                print(f'{label}_CHANGE', json.dumps(
                    {'line': n, 'field': field, 'before': was, 'after': now}, ensure_ascii=False))
    print(f'{label}_APPLIED', json.dumps(applied, ensure_ascii=False))
    print(f'{label}_REJECTED', json.dumps(rejected, ensure_ascii=False), flush=True)
    if result['summary']:
        print(f'{label}_SUMMARY', json.dumps(result['summary'], ensure_ascii=False), flush=True)
    return rejected


def blocks(turns):
    groups: list[list[int]] = []
    for n,t in enumerate(turns,1):
        # 反応をまたぐ連結は、反応の話者と混ざらないよう別の項目で見せる。
        if not t.get('join_previous') or previous_speech(turns,n-1) != n-2:
            groups.append([])
        groups[-1].append(n)
    return groups


def review(draft, stage, supplement=None, *, check=None, dictionary=None, share=None):
    turns = rows(draft/'transcript.jsonl')
    anchors = json.loads((draft/'speakers.json').read_text())
    # The read-through comes after the interactive passes; find out now whether it can run.
    local_reader.ready()
    for i,right in enumerate(turns[1:],1):
        right.pop('join_previous', None)
        at = previous_speech(turns,i)
        left = turns[at]
        if (can_join(left,right) and right['start'] - max(t['end'] for t in turns[at:i]) <= 0.5
                and not left['text'].rstrip().endswith(tuple('。！？!?…」』'))):
            right['join_previous'] = True

    def boundary(i,t):
        eligible = i > 1 and can_join(turns[previous_speech(turns,i-1)],t)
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
        show('LOCAL_TEXT',items,start,end)
        print('原音なしでは判断できない箇所は notes に行番号ごとの申し送りを記録。'
              '例: {"corrections":{},"notes":{"35":[{"category":"本文・辞書",'
              '"detail":"原音で語句を確認する"}]}}', flush=True)
        ask('LOCAL_TEXT',turns,groups[end-1][-1])
        if end < len(groups):
            # Only the last displayed block and the following boundary can
            # affect the next page's context. Keep original line IDs stable.
            last = groups[end-1][-1]
            items[end-1] = display(blocks(turns[:last])[-1])
            items[end] = display(groups[end])

    if check:
        check('誤認識訂正のための全文通読')
        check('誤認識の訂正反映')
    if share:
        status, turns = share(turns)
        # 印で分かれた発言はつながない。
        for left, right in zip(turns, turns[1:]):
            if left.get('share'):
                right.pop('join_previous', None)
        if check:
            check('画面共有の判定', skipped=status == 'not_applicable')
    summary = read_through(turns, stage, dictionary)
    if check:
        check('専任の担当による全体の通読')

    for t in turns:
        if t.get('speaker_hint'):
            anchors.setdefault(t['speaker'],[])
    for name,times in list(anchors.items()):
        spans = [(t['start'],t['end']) for t in turns if t['speaker']==name and spoken(t)]
        if spans:
            anchors[name] = [at for at in times if any(a<=at<=b for a,b in spans)]
        else:
            del anchors[name]
    (stage/'speakers.json').write_text(json.dumps(anchors,ensure_ascii=False)+'\n')
    write_draft(stage,turns)
    if check:
        check('会議全体の要約作成（200文字以内）')
    return summary
