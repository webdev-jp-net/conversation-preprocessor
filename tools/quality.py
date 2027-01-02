"""Validate a single recording. Exit 2 means the draft needs more work."""
import argparse
import ctypes
import hashlib
import os
import sys
import json
import math
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

from reactions import REACTIONS, isolated, mark_emotes, valid
from transcribe import MODELS, cer, has_video, missing, norm, spoken, stamp, save


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


NOTE_CATEGORIES = ('話者', '区切り', '本文・辞書')
HEARD = '原音確認済み'  # この語で始まる申し送りは、音で確かめ終えたことを示す


CONTEXT = '文脈で決定'  # この語で始まる申し送りは、原音を聞かずに決めたことを示す


def validate_notes(notes):
    """Validate optional per-turn handoff notes for original-media review."""
    if not isinstance(notes, list):
        raise ValueError('申し送りは配列で指定してください')
    for note in notes:
        if (not isinstance(note, dict) or not {'category', 'detail'} <= note.keys()
                or note.keys() - {'category', 'detail', 'excerpt'}
                or note['category'] not in NOTE_CATEGORIES
                or not all(isinstance(value, str) and value.strip() for value in note.values())):
            raise ValueError('申し送りには観点・確認内容と、必要に応じて該当語句を指定してください')


def refuse_claims(notes, old):
    """Only the program may say that something was checked against the original sound."""
    if any(note['detail'].startswith((HEARD, CONTEXT)) and note not in old for note in notes):
        raise ValueError(f'「{HEARD}」「{CONTEXT}」はプログラムが付ける印です。申し送りには書けません')


def undecided(turn):
    """通常の発言のうち、話者がまだ決まっていない行かどうか。"""
    if (not spoken(turn) or not norm(turn['text']) or turn['text'] == UNKNOWN_SOUND or 'gap' in turn.get('flags', [])
            or checked(turn)):
        return False
    return (not known_speaker(turn) or SPEAKER_PENDING in turn.get('flags', [])
            or any(note['category'] == '話者' for note in open_notes(turn)))


def known_speaker(turn):
    """話者名を返す。名前の代わりに入っている声の識別子は、名前として扱わない。"""
    speaker = turn.get('speaker', '')
    return '' if speaker == turn.get('voice') else speaker


def review_notes(base, draft):
    """Require a decision for every remaining note and every open speaker against the current transcript."""
    from evidence import check_speaker, needs_look
    from local_review import update
    from speaker_look import look
    from speakers import prune_anchors, recording_tracks, voice_owners

    turns = rows(draft/'transcript.jsonl')
    # 応答で申し送りを消しても確認を省けないよう、話者が決まっていない行は応答の前に決める。
    unsettled = {n for n, turn in enumerate(turns, 1) if undecided(turn)}
    spans = recording_tracks(base) if unsettled else []
    owners = voice_owners(turns)
    asked = [n for n, turn in enumerate(turns, 1) if open_notes(turn) or n in unsettled and needs_look(
        base, dict(turn, speaker=known_speaker(turn)), spans, owners)]
    if not asked:
        print('NOTES_CHECK OK（該当なし）', flush=True)
        return False
    before = json.dumps(turns, ensure_ascii=False)
    for n in asked:
        number, turn = str(n), turns[n-1]
        old = turn.get('notes', [])
        validate_notes(old)
        print('NOTES_CHECK', json.dumps({'line': number, **turn}, ensure_ascii=False), flush=True)
        print('現在の本文・話者・区切りと照合し、解消済みは除き、未解決は保持または更新してください。'
              '応答例: ' + json.dumps({'line': number, 'notes': []}, ensure_ascii=False), flush=True)
        if n in unsettled:
            print('話者が決まっていない行です。話者名を speaker に指定してください。'
                  '「話者」の申し送りは残せません。ここで1人に決めます。'
                  '複数人の発言が混ざる行は、主に話している人を指定し、「区切り」の申し送りを残します。'
                  '応答例: ' + json.dumps({'line': number, 'speaker': '名前太郎', 'notes': []}, ensure_ascii=False), flush=True)
            if not known_speaker(turn) and has_video(base):
                try:
                    print('SPEAKER_LOOK', look(base, turn), flush=True)
                except ValueError as exc:
                    print('SPEAKER_LOOK', exc, flush=True)
        while True:
            try:
                reply = json.loads(input())
                if (not isinstance(reply, dict) or not {'line', 'notes'} <= reply.keys() <= {'line', 'notes', 'speaker'}
                        or reply['line'] != number):
                    raise ValueError('表示された行番号と確認後の申し送り一覧を指定してください')
                validate_notes(reply['notes'])
                refuse_claims(reply['notes'], old)
                named = {number: reply['speaker']} if 'speaker' in reply else {}
                if not all(isinstance(name, str) and name.strip() for name in named.values()):
                    raise ValueError('speaker には話者名を指定してください')
                if has_video(base) and any(note['category'] == '話者' for note in open_notes(reply)):
                    raise ValueError('「話者」の申し送りは残せません。ここで話者を1人に決めてください')
                if n in unsettled or named:
                    spans = spans or recording_tracks(base)
                    # 決まっていない行は、今の名前のままにする場合も、名前を答えさせる。
                    speaker = reply.get('speaker', '' if n in unsettled else known_speaker(turn)).strip()
                    check_speaker(base, dict(turn, speaker=speaker), spans, voice_owners(turns), final=True)
                update(turns, {'corrections': {}, 'lines': named, 'notes': {number: reply['notes']}}, n, 'LOCAL_TEXT')
                if named:
                    turns[n-1]['flags'] = [flag for flag in turns[n-1].get('flags', []) if flag != SPEAKER_PENDING]
                break
            except ValueError as exc:
                print('NOTES_CHECK 再送', exc, flush=True)
    changed = json.dumps(turns, ensure_ascii=False) != before
    if changed:
        path = draft/'speakers.json'
        anchors = json.loads(path.read_text()) if path.exists() else {}
        for turn in turns:
            if turn.get('speaker_hint') and turn.get('speaker'):
                anchors.setdefault(turn['speaker'], [])
        prune_anchors(turns, anchors)
        save(path, anchors)
        write_draft(draft, turns)
    print('NOTES_CHECK OK', flush=True)
    return changed


def screen_path(screen):
    at = screen['at']
    if type(at) not in (float, int) or not math.isfinite(at) or at < 0:
        raise ValueError('画面の時刻が不正です')
    return f"screens/{round(at * 1000)}.png"


def screen_note(screen, turn):
    label = stamp(screen['at']).replace(',', '.')
    if screen['at'] < turn['start']:
        label = '発言前の参考画面 ' + label
    elif screen['at'] >= turn['end']:
        label = '発言後の参考画面 ' + label
    if 'cursor' in screen:
        x, y = screen['cursor']
        if any(type(value) is not int or value < 0 for value in (x, y)):
            raise ValueError('カーソル位置が不正です')
        label += f' カーソル 左から{x}px・上から{y}px'
    return f"[{label}]({screen_path(screen)})"


UNKNOWN_SOUND = '［判別不明音］'

SPEAKER_PENDING = '話者照合待ち'
NOT_A_NAME = re.compile('不明|未特定|^話者|^Speaker', re.I)  # 人の名前として受け付けない語
PENDING_READ = 'read_through_pending'  # 言葉を入れた後の通読がまだの成果物の印


def open_notes(turn):
    return [note for note in turn.get('notes', []) if not note['detail'].startswith((HEARD, CONTEXT))]


def needs_check(turn):
    """音声判定で、1行ずつ確かめる行かどうか。"""
    return (turn['text'] == UNKNOWN_SOUND or bool(open_notes(turn)) or bool(turn.get('flags'))
            or spoken(turn) and not turn.get('speaker') and not checked(turn))


def checked(turn):
    """話者を確かめ終えた行かどうか。言葉を聞いた印は、話者を確かめたことにしない。"""
    return any(note['category'] == '話者' and note['detail'].startswith(HEARD) for note in turn.get('notes', []))


SHARE_TEXT = {'start': '［画面共有開始］', 'end': '［画面共有終了］'}


def previous_speech(turns, i):
    """i 番目の行がつながる相手の位置。反応は発言の途中に入るため飛ばす。前に発言がなければ直前の行。"""
    j = i-1
    while j >= 0 and turns[j]['text'].strip() in REACTIONS:
        j -= 1
    return j if j >= 0 else i-1


def continues(left, right):
    """right を left の続きとして1つの発言にまとめられるかどうか。"""
    return (bool(left.get('speaker')) and left['speaker'] == right.get('speaker')
            and left['end'] <= right['start']
            and not any(t.get('overlap') or t.get('share') or t['text'] == UNKNOWN_SOUND for t in (left, right)))


def joined(turns):
    """続きの行を1発言1行にまとめる。元の行ごとの認識区間は segments に残す。"""
    display: list[dict] = []
    shown: list[dict] = []  # 各行が入っている display の要素
    for i,t in enumerate(turns):
        left = previous_speech(turns, i)
        if i and t.get('join_previous') and continues(turns[left], t):
            # 間にある本人の反応は発言の中に入れ、別の人の反応は発言の後に残す。
            block = shown[left]
            at = next(n for n,d in enumerate(display) if d is block)+1
            own = [d for d in display[at:] if d.get('speaker') == t['speaker']]
            display[at:] = [d for d in display[at:] if d.get('speaker') != t['speaker']]
            for part in (*own, t):
                block['text'] += part['text']
                block['end'] = max(block['end'], part['end'])
                for key in ('screens', 'notes', 'alternatives', 'flags', 'emote'):
                    if part.get(key):
                        have = block.get(key, [])
                        block[key] = have + [v for v in part[key] if key == 'screens' or v not in have]
                if 'segment' in part:
                    parts = block.get('segments', [block['segment']] if 'segment' in block else [])
                    block['segments'] = parts + part.get('segments', [part['segment']])
                if 'recognized_interval' in part and 'recognized_interval' in block:
                    x, y = block['recognized_interval'], part['recognized_interval']
                    block['recognized_interval'] = [min(x[0], y[0]), max(x[1], y[1])]
            shown.append(block)
        else:
            display.append(t.copy())
            shown.append(display[-1])
    last = None
    for t in display:
        t.pop('join_previous', None)
        if t.get('share') or isolated(t):
            continue
        # まとめた発言の途中に入った別の人の声は、同時の発言になる。
        if last and 'segments' in last and t['start'] < last['end'] and t.get('speaker') != last.get('speaker'):
            t['overlap'] = True
        if last is None or t['end'] > last['end']:
            last = t
    return display


def render(turns):
    paragraphs, cues = [], []
    groups: list[tuple[float,float,list[str]]] = []
    display = joined(turns)
    for turn in display:
        start, end = stamp(turn['start']), stamp(turn['end'])
        speaker = turn.get('speaker') or '→'.join(turn.get('speakers', [])) or '話者未特定'
        text = turn['text']
        if turn.get('share'):
            text = f'{text[:-1]}：{speaker}］'
        # 言葉がまだない音は、誰の声か判定できていれば名前を出す。
        bare = turn.get('share') or text == UNKNOWN_SOUND and speaker == '話者未特定'
        label = '' if bare else '　' + speaker
        paragraphs.append(f"**{start[:8]}{label}**  \n{text}")
        if turn.get('screens'):
            links = '・'.join(screen_note(item, turn) for item in turn['screens'])
            paragraphs[-1] += f'  \n［画面参照 {links}］'
        line = text if bare else f'{speaker}　{text}'
        if groups and turn['start']<groups[-1][1]:
            a,b,lines=groups[-1]
            groups[-1]=(a,max(b,turn['end']),lines+[line])
        else:
            groups.append((turn['start'],turn['end'],[line]))
    for i,(a,b,lines) in enumerate(groups,1):
        cues.append(f"{i}\n{stamp(a)} --> {stamp(b)}\n"+'\n'.join(lines)+'\n')
    return '\n\n'.join(paragraphs)+'\n', '\n'.join(cues)


def longest_deletion(source: str, result: str) -> int:
    """Count consecutive deletions in a minimum-cost character alignment."""
    if source == result:
        return 0
    # Each cell holds edit cost, trailing deletions and longest deletion.
    previous=[(j,0,0) for j in range(len(result)+1)]
    for i,c in enumerate(source,1):
        current=[(i,i,i)]
        for j,d in enumerate(result,1):
            diag,_,peak=previous[j-1]
            above,run,prior=previous[j]
            left,_,other=current[-1]
            # Prefer a substitution over deleting and reinserting nearby text.
            current.append(min(((diag+(c!=d),0,peak),
                                (above+1,run+1,max(prior,run+1)),
                                (left+1,0,other)),key=lambda item:item[0]))
        previous=current
    return previous[-1][2]


def unrecorded_spans(base, turns, log):
    spans = [(s['start'] + log['offset'], s['end'] + log['offset'])
             for label in ('default', '100ms')
             for s in json.loads((base/'evidence'/f'vad-{label}.json').read_text())['regions']]
    return sorted({(a, b) for a, b in missing(spans, [t for t in turns if spoken(t)])
                   if b-a >= .09999})


def confirmed_silence(base, log):
    path = base/'confirmed-silence.json'
    if not path.exists() or not log.get('run_key'):
        return set()
    data = json.loads(path.read_text())
    if data.get('run_key') != log['run_key']:
        return set()
    return {tuple(span) for span in data['spans']}


def confirm_silence(base, draft, times):
    if draft == base:
        raise ValueError('確認済みの下書きを指定してください')
    log = json.loads((base/'processing.json').read_text())
    if not log.get('run_key'):
        raise ValueError('一次認識の識別情報がありません')
    gaps = set(unrecorded_spans(base, rows(draft/'transcript.jsonl'), log))
    approved = {tuple(span) for span in times}
    if not approved <= gaps:
        raise ValueError('確認済み区間は現在検出されている未収録区間を指定してください')
    save(base/'confirmed-silence.json', {
        'run_key': log['run_key'],
        'spans': sorted(confirmed_silence(base, log) | approved),
    })


def check(base: Path, draft: Path, reference=None, *, check_deletions=False, check_gaps=False):
    issues: dict[str, list] = defaultdict(list)
    log = json.loads((base/'processing.json').read_text())
    video = has_video(base)
    duration = float(log['duration'])
    if log['status'] != 'complete' or not Path(log['source']).is_file() or not 0 < duration < math.inf:
        issues['原本または処理状態'].append('全体')
    original = rows(base/'transcript.jsonl')
    turns = rows(draft/'transcript.jsonl')
    if not original or not any(norm(t['text']) and t['text'] != UNKNOWN_SOUND
                               and spoken(t) for t in turns):
        issues['空の文字起こし'].append('全体')
    unrecognized = {r['id'] for r in original if not norm(r['text'])}
    ids = {r['id'] for r in original}
    if len(ids) != len(original):
        issues['重複ID'].append('原データ')
    for i, (a,b) in enumerate(log['windows']):
        ev = base/'evidence'/f'{i:05}'
        raw = json.loads((ev/'review.json').read_text())
        if raw['id'] != i or i not in ids:
            issues['認識区間欠落'].append(i)
        if i in unrecognized and (norm(raw['text']) or any(
                norm(c['text']) for c in raw.get('candidates', []) if c.get('source') == raw.get('selected'))):
            issues['認識区間欠落'].append(i)
        conditions = ['raw']
        if i in log['reanalyzed'] or (log.get('pipeline')!='two-pass' and raw['reasons']):
            conditions += ['gain','clean','shift']
            if video and not (ev/'frame.png').is_file():
                issues['画面欠落'].append(i)
        for cond in conditions:
            models=log.get('models') or MODELS
            if cond=='clean':
                models=[c['model'] for c in raw.get('candidates',[]) if c['condition']=='clean'] or models
            for model in models[:1]:
                path = ev/f'{cond}-{model}.json'
                if not path.is_file() or json.loads(path.read_text()).get('stop') != 'complete':
                    issues['認識失敗'].append(f'{i}/{cond}/{model}')
    # A transcript must account for each original interval, including very short replies.
    by_id: dict = defaultdict(list)
    last = 0.0
    last_start = 0.0
    previous_speech: dict | None = None
    ongoing: list[dict] = []  # まだ続いている発言
    sharing = False
    speakers = json.loads((draft/'speakers.json').read_text()) if (draft/'speakers.json').exists() else {}
    if draft != base:
        owners: dict = {}
        for name, times in speakers.items():
            for x in times:
                if not isinstance(x,(int,float)) or not 0 <= x < duration or not any(
                        t['speaker']==name and t['start']<=x<=t['end'] for t in turns):
                    issues['話者照合時刻の不一致'].append(name)
                if x in owners and owners[x]!=name:
                    issues['同時刻の話者矛盾'].append(x)
                owners[x]=name
    for n,t in enumerate(turns,1):
        try:
            validate_notes(t.get('notes', []))
        except ValueError:
            issues['申し送りの書式不正'].append(n)
        a,b = t['start'],t['end']
        reaction = isolated(t)
        share = t.get('share')
        ongoing = [other for other in ongoing if a < other['end']]
        # 直前の発言が終わっていれば、まだ続いている発言のすべてと別の人であること。
        others = [previous_speech] if previous_speech in ongoing else ongoing
        simultaneous = (t.get('overlap') is True and bool(t.get('speaker'))
                        and all(other.get('speaker') and other['speaker'] != t['speaker'] for other in others))
        if (not 0 <= a < b <= duration or a < last_start or stamp(a) == stamp(b)
                or (spoken(t) and a < last and not simultaneous)):
            issues['時刻逆転・重複・範囲外'].append(n)
        last_start = a
        if 'emote' in t and not valid(t):
            issues['emoteの値不正'].append(n)
        if share:
            if (t['text'] != SHARE_TEXT.get(share) or not t.get('speaker', '').strip()
                    or (share == 'start') == sharing):
                issues['画面共有の印の不正'].append(n)
            sharing = share == 'start'
            continue
        if not reaction:
            last = max(last,b)
            previous_speech = t
            ongoing.append(t)
            key = t.get('segment',t.get('id'))
            # 続きをまとめた行は、元の行ごとの区間を segments に持つ。
            for part in t.get('segments', [key]):
                # null は、後から足した、認識した区間に由来しない発言。
                if part is None and 'segment' in t:
                    continue
                by_id[part].append(t)
                if part not in ids:
                    issues['存在しない区間'].append(n)
        name=t.get('speaker','').strip()
        if t['text'] == UNKNOWN_SOUND:
            if reaction or key not in unrecognized or name and t.get('speakers'):
                issues['判別不明音の対応ずれ'].append(n)
            continue
        if 'speakers' in t:
            issues['話者の並びの残り'].append(n)
        anchors=speakers.get(name,[])
        if not name or NOT_A_NAME.search(name) or not any(
            isinstance(x,(int,float)) and 0<=x<duration for x in anchors):
            issues['話者未確認'].append(n)
        if not norm(t['text']):
            if not reaction and (key in unrecognized or t['text'].strip()):
                issues['聞き直し'].append(n)
            else:
                issues['空の文字起こし'].append(n)
        elif t.get('flags') or re.search(
                '不明瞭|聞き取|要確認|音切れ|候補[：:]|［|…{2}|／',t['text']):
            issues['聞き直し'].append(n)
        if n>1 and name==turns[n-2].get('speaker') and norm(t['text'])==norm(turns[n-2]['text']) and len(norm(t['text']))>8:
            issues['重複候補'].append(n)
    if any(t['text'] == UNKNOWN_SOUND and (t.get('speaker') or t.get('speakers')) for t in turns):
        from evidence import unsupported_names
        for n in unsupported_names(base, turns):
            issues['根拠のない話者名'].append(n)
    for r in original:
        group=by_id[r['id']]
        if not group and r['id'] in unrecognized:
            continue
        if group and r['id'] not in unrecognized and not any(norm(t['text']) for t in group):
            issues['空の文字起こし'].append(r['id'])
        if not group or any(
                t['start']>r['end']+.3 or t['end']<r['start']-.3 if 'segments' in t
                else t['start']<r['start']-.3 or t['end']>r['end']+.3 for t in group):
            issues['発話欠落・対応ずれ'].append(r['id'])
        if draft != base:
            for c in r.get('candidates',[]):
                if c.get('source') and not (base/c['source']).is_file():
                    issues['候補ファイル欠落'].append(r['id'])
            # Compare within the interval too: a single broad timestamp can hide lost words.
            text=norm(''.join(t['text'] for t in group))
            prior=norm(re.sub(r'［[^］]*］','',r['text']))
            if len(group)<len(r['text'].split('／')):
                issues['発話交替の欠落'].append(r['id'])
            if check_deletions and longest_deletion(prior,text)>=4:
                issues['区間内の脱落候補'].append(r['id'])
    if check_gaps:
        approved = confirmed_silence(base, log)
        for a, b in unrecorded_spans(base, turns, log):
            if (a, b) not in approved:
                issues['発話検出の未収録'].append(stamp(a))
    if draft!=base and log.get('cer') and not reference:
        issues['検証素材の正解文未指定'].append('--reference')
    if draft==base:
        issues['原音照合前'].append('一次認識')
    else:
        for turn in turns:
            if not video:
                if turn.get('screens'):
                    issues['音声素材への画面参照'].append(turn['start'])
                continue
            for screen in turn.get('screens', []):
                path = draft / screen_path(screen)
                with path.open('rb') as file:
                    header = file.read(24)
                if header[:8] != b'\x89PNG\r\n\x1a\n' or screen['at'] >= log['duration']:
                    raise ValueError(f'画面参照が不正です {path}')
                if 'cursor' in screen:
                    x, y = screen['cursor']
                    if x >= int.from_bytes(header[16:20], 'big') or y >= int.from_bytes(header[20:24], 'big'):
                        raise ValueError(f'カーソルが画面外です {path}')
        md,srt=render(turns)
        for name,expected in [('transcript.md',md),('transcript.srt',srt)]:
            if (draft/name).read_text()!=expected:
                issues['出力不一致'].append(name)
    if reference:
        gold=reference.read_text()
        if not norm(gold) or cer(gold,''.join(t['text'] for t in turns if spoken(t) and t['text'] != UNKNOWN_SOUND))>0:
            issues['正解文と相違'].append('検証素材')
    return dict(issues)


# Keep these findings available for correction without blocking the whole recording.
ADVISORY = {
    '聞き直し', '話者未確認', '区間内の脱落候補', '重複候補', '発話検出の未収録',
    '画面欠落', '候補ファイル欠落',
}


def has_blockers(issues):
    return bool(issues.keys() - ADVISORY)


def gate(base, draft, reference=None, *, check_deletions=False, check_gaps=False, local_only=False):
    try:
        issues=check(base,draft,reference,check_deletions=check_deletions,check_gaps=check_gaps)
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
        issues={'検査不能':[str(exc)]}
    if local_only:
        issues = {label: items for label, items in issues.items() if label not in ADVISORY}
    for label,items in issues.items():
        prefix = '参考 ' if label in ADVISORY else ''
        print(f'{prefix}{label} ({len(items)})', *items)
    if has_blockers(issues):
        print('保留')
        return 2
    print('出力可（確認項目あり）' if issues else '自動検査通過')
    return 0


def run_by_a_tool():
    """A script written on the spot skips every check on words and speakers, so it may not replace a transcript."""
    main = getattr(sys.modules['__main__'], '__file__', None)
    return bool(main) and (Path(main).resolve().parent == Path(__file__).resolve().parent or 'unittest' in Path(main).parts)


def fingerprint(output):
    return hashlib.sha256((output/'transcript.jsonl').read_bytes()).hexdigest()


def one_line_per_speech(turns, md):
    """transcript.jsonl の1行と transcript.md の1発言が、同じ順に1対1で一致しなければ止める。"""
    speeches = [render([{k: v for k, v in t.items() if k != 'join_previous'}])[0] for t in turns]
    if any(t.get('join_previous') for t in turns) or '\n'.join(speeches) != md:
        raise ValueError('transcript.jsonl の行と transcript.md の発言が一致しません')


def install_release(stage: Path, dest: Path) -> None:
    if not run_by_a_tool():
        raise RuntimeError('文字起こしは tools/ のコマンドで直してください。その場で書いた処理からは置き換えられません')
    # 利用者に渡す発言データも、本文と同じ1発言1行にする。
    turns = rows(stage/'transcript.jsonl') if (stage/'transcript.jsonl').is_file() else []
    if any(t.get('join_previous') for t in turns):
        write_draft(stage, joined(turns))
        turns = rows(stage/'transcript.jsonl')
    if turns:
        one_line_per_speech(turns, (stage/'transcript.md').read_text())
    install_tree(stage, dest, 'output')
    if (dest.parent/'work/local-only').is_dir() and (dest/'transcript.jsonl').is_file():
        (dest.parent/'work/local-only/transcript.sha256').write_text(fingerprint(dest)+'\n')


def rewritten(output):
    """Tell whether the transcript was changed by anything but the tools since they last wrote it."""
    path = output.parent/'work/local-only/transcript.sha256'
    return path.is_file() and path.read_text().strip() != fingerprint(output)


def install_tree(stage: Path, dest: Path, kind: str) -> None:
    if dest.is_symlink():
        raise ValueError('出力先がシンボリックリンクです')
    if not dest.exists():
        stage.rename(dest)
        return

    # Only replace a managed output tree. Never remove unrelated user files.
    if kind not in ('output', 'draft') or dest.name != kind or not dest.is_dir():
        raise ValueError(f'既存の出力先は {kind} ディレクトリに限ります')
    files = {'transcript.jsonl', 'transcript.md', 'transcript.srt', 'speakers.json', 'summary.txt'}
    if kind == 'draft':
        files.remove('summary.txt')
    else:
        files.add('metadata.json')
    for entry in dest.rglob('*'):
        relative = entry.relative_to(dest)
        if entry.is_symlink():
            raise ValueError(f'出力先にリンクがあります {relative}')
        parts = relative.parts
        if kind == 'output' and entry.is_dir() and parts == ('screens',):
            continue
        if entry.is_file() and (len(parts) == 1 and parts[0] in files
                                or kind == 'output' and len(parts) == 2 and parts[0] == 'screens'
                                and re.fullmatch(r'[0-9]+[.]png', parts[1])):
            continue
        raise ValueError(f'出力先に管理対象外のファイルがあります {relative}')

    # Exchange directories atomically. TemporaryDirectory then removes the old release.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        result = libc.renamex_np(os.fsencode(stage), os.fsencode(dest), 2)  # RENAME_SWAP
    elif sys.platform.startswith('linux'):
        result = libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(dest), 2)  # RENAME_EXCHANGE
    else:
        raise OSError('この環境では成果物の一括置換に対応していません')
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(dest))


def write_draft(dest, turns):
    for turn in turns:
        validate_notes(turn.get('notes', []))
    mark_emotes(turns)
    md,srt=render(turns)
    (dest/'transcript.jsonl').write_text(''.join(json.dumps(t,ensure_ascii=False)+'\n' for t in turns))
    (dest/'transcript.md').write_text(md)
    (dest/'transcript.srt').write_text(srt)


def publication_turns(turns, windows):
    # Keep the original recognition windows in work/ for inspection and resumption.
    result: list[dict] = []
    for turn in turns:
        if norm(turn['text']):
            result.append(turn.copy())
        elif (turn['text'].strip() and result and spoken(result[-1])
              and result[-1].get('segment') == turn.get('segment')):
            result[-1]['text'] += turn['text']
    if windows:
        retained = {t.get('segment') for t in result if spoken(t)}
        for window in windows:
            if not norm(window['text']) and window['id'] not in retained:
                result.append(dict(segment=window['id'], start=window['start'], end=window['end'],
                                   speaker='', text=UNKNOWN_SOUND, flags=[]))
        result.sort(key=lambda t: t['start'])
    return result


def validate_summary(summary):
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError('会議全体の要約が必要です')
    summary = " ".join(summary.split())
    if len(summary) > 200:
        raise ValueError(f'要約は200文字以内です（現在{len(summary)}文字）')
    return summary


def publish(base, draft, dest, summary=None, *, screen_share=None):
    if summary is not None:
        summary = validate_summary(summary)
    if dest.exists() and (base.is_relative_to(dest) or draft.is_relative_to(dest)):
        raise ValueError('入力データを含む出力先は置き換えられません')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        stage=Path(temp)/'release'
        stage.mkdir()
        original = rows(draft/'transcript.jsonl')
        windows = rows(base/'transcript.jsonl')
        turns = publication_turns(original, windows)
        if turns == original:
            for name in ['transcript.jsonl','transcript.md','transcript.srt','speakers.json']:
                shutil.copyfile(draft/name,stage/name)
        else:
            write_draft(stage, turns)
            speakers = json.loads((draft/'speakers.json').read_text())
            kept = {}
            for name, times in speakers.items():
                intervals = [(t['start'], t['end']) for t in turns if t['speaker'] == name]
                if intervals:
                    kept[name] = [at for at in times if any(a <= at <= b for a,b in intervals)]
            (stage/'speakers.json').write_text(json.dumps(kept, ensure_ascii=False)+'\n')
        for turn in turns:
            for screen in turn.get('screens', []):
                path = screen_path(screen)
                (stage/'screens').mkdir(exist_ok=True)
                if not (stage/path).exists():
                    shutil.copyfile(draft/path, stage/path)
        if summary:
            summary = " ".join(summary.split())
            (stage/"summary.txt").write_text(summary + "\n", encoding="utf-8")
        recording = dest.parent
        metadata_file = dest/'metadata.json'
        metadata = json.loads(metadata_file.read_text()) if metadata_file.is_file() else {
            'audio_reviewed': False,
            'reactions_reviewed': False,
        }
        metadata['initial'] = str(base.relative_to(recording))
        if screen_share:
            metadata['screen_share'] = screen_share
        elif not any(turn.get('share') for turn in turns):
            metadata.pop('screen_share', None)
        save(stage/'metadata.json', metadata)
        install_release(stage, dest)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('base',type=Path)
    p.add_argument('--draft',type=Path)
    p.add_argument('--reference',type=Path)
    p.add_argument('--check-gaps',action='store_true',help='発話検出と本文の100ミリ秒以上の空白を確認')
    p.add_argument('--confirm-silence', type=float, nargs=2, action='append',
                   metavar=('START', 'END'), help='原音で発言なしと確認した未収録区間を記録（秒）')
    p.add_argument('--check-deletions',action='store_true')
    p.add_argument('--render',action='store_true')
    args=p.parse_args()
    base=args.base.resolve()
    draft=args.draft.resolve() if args.draft else base
    if args.render:
        if draft==base:
            p.error('原データとは別の改訂先を指定してください')
        review_notes(base, draft)
        write_draft(draft, rows(draft/'transcript.jsonl'))
    if args.confirm_silence:
        confirm_silence(base, draft, args.confirm_silence)
    code=gate(base,draft,args.reference,check_deletions=args.check_deletions,check_gaps=args.check_gaps or bool(args.confirm_silence))
    return code


if __name__=='__main__':
    raise SystemExit(main())
