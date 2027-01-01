"""Review and resolve text-quality findings before a local transcript is released."""
import argparse
import fcntl
import json
import shutil
import tempfile
from pathlib import Path
from contextlib import contextmanager

from local_review import show, update
from quality import gate, install_release, previous_speech, refuse_claims, review_notes, rows, validate_notes, write_draft
from review_pages import pages
from series_dictionary import read_dictionary

CATEGORIES = {
    '話者': ('LOCAL_TEXT', {'lines'}),
    '区切り': ('LOCAL_BOUNDARIES', {'join', 'break'}),
    '本文・辞書': ('LOCAL_TEXT', {'corrections'}),
}


REVIEW_STEPS = (
    '3観点で違和感を列挙',
    '全件の修正候補を作成',
    '別担当が全候補の採否を判定',
    '採用された修正を反映',
)


def show_plan():
    print('QUALITY_PLAN', flush=True)
    for step in (*REVIEW_STEPS, '申し送りの消し忘れ確認', '再査読・機械検査', '成果報告前の確認', '成果物の更新'):
        print(f'- [ ] {step}', flush=True)


def completed(step):
    print(f'QUALITY_STEP - [x] {step}', flush=True)


def send(label, payload):
    print(label, json.dumps(payload, ensure_ascii=False), flush=True)


def report_issues():
    """Capture actual report-worthy issues before publication."""
    while True:
        print('LOCAL_REPORT_CHECK 実際の失敗・未完了・未解決の品質問題を issues に列挙。文字起こしの仕様上の制約は対象外。問題がなければ空配列。', flush=True)
        try:
            reply = json.loads(input())
            if (isinstance(reply, dict) and reply.keys() == {'issues'} and
                    isinstance(reply['issues'], list) and
                    all(isinstance(issue, str) and issue.strip() for issue in reply['issues'])):
                return reply['issues']
        except ValueError:
            pass
        print('LOCAL_REPORT_CHECK {"issues":[]} の形式で再送してください', flush=True)


def context(turns, item):
    # 反応をまたぐ連結を判断できるよう、反応の前の発言から見せる。
    first = previous_speech(turns, min(item['lines'])-1)+1
    return [dict(line=n, speaker=turns[n-1]['speaker'],
                 text=turns[n-1]['text'],
                 join_previous=bool(turns[n-1].get('join_previous')))
            for n in range(max(1, first),
                           min(len(turns), max(item['lines'])+1)+1)]


def collect(turns):
    """Collect every page's findings, independently of submission order."""
    records = [dict(line=n, speaker=t['speaker'], text=t['text'],
                    join_previous=bool(t.get('join_previous')))
               for n, t in enumerate(turns, 1)]
    items = [json.dumps(record, ensure_ascii=False) for record in records]
    criteria = {
        '話者': '呼びかけ・応答・会話の内容と話者の割り当てに違和感がある箇所',
        '区切り': '話者間や単語・文の途中での不自然な分割・連結',
        '本文・辞書': '意味の通らない語句、文脈や辞書との照合で違和感がある表記',
    }
    bounds = [(start+1, end) for start, end in pages(items)]
    order = [(category, start, end) for category in CATEGORIES for start, end in bounds]
    pending = dict.fromkeys(order)
    received = {}
    print('QUALITY_ROLE 違和感収集（軽量モデル可）', flush=True)
    for category in CATEGORIES:
        send('QUALITY_CRITERION', {'category': category, 'criterion': criteria[category]})

    with tempfile.TemporaryDirectory(prefix='quality-scan-') as temp:
        snapshot = Path(temp)/'scan.json'
        snapshot_id = Path(temp).name
        snapshot.write_text(json.dumps({
            'snapshot': snapshot_id,
            'criteria': criteria,
            'pages': [{'start': start, 'end': end} for start,end in bounds],
            'rows': records,
        }, ensure_ascii=False), encoding='utf-8')
        send('QUALITY_SCAN_INPUT', {'snapshot': snapshot_id, 'path': str(snapshot),
                                    'pages': len(bounds), 'criteria': list(CATEGORIES)})
        while pending:
            category, start, end = next(iter(pending))
            send('QUALITY_SCAN_PAGE', {'category': category, 'start': start, 'end': end})
            show('QUALITY_SCAN', items, start-1, end)
            print('違和感の行番号だけを返してください。同じスナップショットの複数ページを scans で一括送信できます。', flush=True)
            try:
                reply = json.loads(input())
                if isinstance(reply, dict) and reply.keys() == {'lines'}:
                    scans = [dict(category=category, start=start, end=end, lines=reply['lines'])]
                    batch = False
                elif (isinstance(reply, dict) and reply.keys() == {'snapshot', 'scans'}
                      and reply['snapshot'] == snapshot_id and isinstance(reply['scans'], list)
                      and reply['scans']):
                    scans = reply['scans']
                    batch = True
                else:
                    raise ValueError('lines または現在の snapshot と scans を指定してください')
            except ValueError as exc:
                print('QUALITY_SCAN 再送', exc, flush=True)
                continue

            accepted = []
            for scan in scans:
                try:
                    if (not isinstance(scan, dict) or scan.keys() != {'category', 'start', 'end', 'lines'}
                            or not isinstance(scan['category'], str) or type(scan['start']) is not int
                            or type(scan['end']) is not int or not isinstance(scan['lines'], list)):
                        raise ValueError('観点・ページ開始行・終了行・lines を指定してください')
                    key = (scan['category'], scan['start'], scan['end'])
                    if key not in pending:
                        raise ValueError('未応答の観点とページを指定してください')
                    proposed = []
                    for numbers in scan['lines']:
                        if (not isinstance(numbers, list) or not numbers
                                or not all(type(n) is int and 1 <= n <= min(scan['end']+1,len(turns)) for n in numbers)
                                or not any(scan['start'] <= n <= scan['end'] for n in numbers)):
                            raise ValueError('表示範囲に関係する行番号の組を指定してください')
                        item = dict(category=scan['category'], lines=sorted(set(numbers)))
                        if item not in proposed:
                            proposed.append(item)
                    received[key] = proposed
                    del pending[key]
                    accepted.append(key)
                except ValueError as exc:
                    print('QUALITY_SCAN 再送', exc, flush=True)
            if batch:
                send('QUALITY_SCAN_BATCH_RESULT', {'accepted': accepted, 'pending': list(pending)})

    findings: list[dict] = []
    for key in order:
        for item in received[key]:
            if item not in findings:
                findings.append(item)
    for n, finding in enumerate(findings, 1):
        finding['id'] = n
        finding['candidate'] = None
    send('QUALITY_DISCREPANCIES', findings)
    return findings


def candidate_changes(item, changes):
    phase, fields = CATEGORIES[item['category']]
    if not isinstance(changes, dict) or not changes or not changes.keys() <= fields:
        raise ValueError('観点に対応する修正候補を指定してください')
    allowed = set(item['lines'])
    for field, values in changes.items():
        if field in ('lines', 'corrections'):
            if not isinstance(values, dict) or not all(n in {str(i) for i in allowed} for n in values):
                raise ValueError('対象行だけを指定してください')
        elif not isinstance(values, list) or not all(type(n) is int and n in allowed for n in values):
            raise ValueError('対象行だけを指定してください')
    if phase == 'LOCAL_BOUNDARIES':
        changes = {'join': [], 'break': [], **changes}
    else:
        changes = {'corrections': {}, **changes}
    return phase, changes


def apply_candidate(turns, item, changes):
    phase, changes = candidate_changes(item, changes)
    proposed = [turn.copy() for turn in turns]
    update(proposed, changes, len(turns), phase)
    return proposed


def validate_candidate(turns, item, changes):
    phase, normalized = candidate_changes(item, changes)
    if phase == 'LOCAL_BOUNDARIES':
        joins, splits = normalized['join'], normalized['break']
        if (set(joins) & set(splits) or any(n < 2 for n in joins + splits)):
            raise ValueError('有効な発言間の連結・分離を指定してください')
        if (not any(not turns[n-1].get('join_previous') for n in joins)
                and not any(turns[n-1].get('join_previous') for n in splits)):
            raise ValueError('現状と異なる具体的な修正候補が必要です')
        # The speaker assignments may change during adoption. A proposed join
        # is assessed against those assignments only after all candidates exist.
    elif apply_candidate(turns, item, changes) == turns:
        raise ValueError('現状と異なる具体的な修正候補が必要です')


def decision_key(turns, item):
    return item['category'], tuple(item['lines']), signature(context(turns, item))


def fill_candidates(turns, findings, rejected=None):
    """Fill every candidate before exposing the first adoption decision."""
    print('QUALITY_ROLE 修正候補作成（違和感収集とは別担当）', flush=True)
    rejected = {} if rejected is None else rejected
    reused = []
    pending = {}
    for item in findings:
        cached = rejected.get(decision_key(turns, item))
        if cached is not None:
            item['candidate'] = cached
            reused.append(item['id'])
        else:
            pending[item['id']] = item
    while pending:
        item = next(iter(pending.values()))
        send('QUALITY_CANDIDATE', item)
        send('QUALITY_CONTEXT', context(turns, item))
        print('候補を1件ずつ、または {"candidates":[...]} で複数件まとめて送信できます。', flush=True)
        try:
            reply = json.loads(input())
            batch = isinstance(reply, dict) and reply.keys() == {'candidates'}
            candidates = reply['candidates'] if batch else [reply]
            if not isinstance(candidates, list) or not candidates:
                raise ValueError('候補の配列が必要です')
        except ValueError as exc:
            print('QUALITY_CANDIDATE 再送', exc, flush=True)
            continue
        accepted = []
        for entry in candidates:
            try:
                if (not isinstance(entry, dict) or entry.keys() != {'id', 'candidate'}
                        or type(entry['id']) is not int or entry['id'] not in pending):
                    raise ValueError('未登録の対象IDと具体的な修正候補を指定してください')
                target = pending[entry['id']]
                validate_candidate(turns, target, entry['candidate'])
                target['candidate'] = entry['candidate']
                del pending[entry['id']]
                accepted.append(entry['id'])
            except ValueError as exc:
                send('QUALITY_CANDIDATE 再送', {'id': entry.get('id') if isinstance(entry, dict) else None,
                                                 'reason': str(exc)})
        if batch:
            send('QUALITY_CANDIDATE_BATCH_RESULT', {'accepted': accepted, 'pending': list(pending)})
    if any(item['candidate'] is None for item in findings):
        raise RuntimeError('未記入の修正候補があります')
    send('QUALITY_CANDIDATE_REUSE', {'ids': reused, 'new': len(findings)-len(reused)})
    send('QUALITY_CANDIDATES_READY', findings)


def decide_candidates(turns, findings, rejected=None):
    """A different reviewer decides only after the complete candidate list exists."""
    print('QUALITY_ROLE 採否判定（修正候補作成とは別担当）', flush=True)
    proposed = [turn.copy() for turn in turns]
    rejected = {} if rejected is None else rejected
    decisions = []
    reused = []
    for item in findings:
        key = decision_key(proposed, item)
        if rejected.get(key) == item['candidate']:
            decisions.append({'id': item['id'], 'adopt': False})
            reused.append(item['id'])
            continue
        send('QUALITY_DECISION', item)
        send('QUALITY_CONTEXT', context(proposed, item))
        send('QUALITY_NOTES', {n: proposed[n-1]['notes'] for n in item['lines']
                               if proposed[n-1].get('notes')})
        print('原音なしでは判断できない箇所は notes に対象行ごとの申し送りを記録。'
              'category は「話者」「区切り」「本文・辞書」のいずれか、detail は確認内容、excerpt は任意の該当語句。'
              f'例: {{"id":{item["id"]},"adopt":false,"notes":{{"{item["lines"][0]}":'
              f'[{{"category":"{item["category"]}","detail":"原音で確認する内容"}}]}}}}。'
              '既存の未解決事項も一覧に残してください。', flush=True)
        while True:
            try:
                reply = json.loads(input())
                if (not isinstance(reply, dict) or not {'id', 'adopt'} <= reply.keys()
                        or reply.keys() - {'id', 'adopt', 'notes'}
                        or reply['id'] != item['id'] or type(reply['adopt']) is not bool):
                    raise ValueError('対象IDと採否を指定してください')
                notes = reply.get('notes', {})
                if not isinstance(notes, dict) or not notes.keys() <= {str(n) for n in item['lines']}:
                    raise ValueError('申し送りは対象行ごとに指定してください')
                for line, entries in notes.items():
                    validate_notes(entries)
                    refuse_claims(entries, proposed[int(line)-1].get('notes', []))
                if reply['adopt']:
                    proposed = apply_candidate(proposed, item, item['candidate'])
                    rejected.pop(key, None)
                else:
                    rejected[key] = item['candidate']
                for line, entries in notes.items():
                    turn = proposed[int(line)-1]
                    if entries:
                        turn['notes'] = entries
                    else:
                        turn.pop('notes', None)
                decisions.append(reply)
                send('QUALITY_DECIDED', reply)
                break
            except ValueError as exc:
                print('QUALITY_DECISION 再送', exc, flush=True)
    send('QUALITY_DECISION_REUSE', {'ids': reused, 'new': len(findings)-len(reused)})
    send('QUALITY_DECISIONS_READY', decisions)
    return proposed


def signature(turns):
    return json.dumps(turns, ensure_ascii=False, sort_keys=True)


MAX_ROUNDS = 5


def review_state(turns):
    """Track only the fields read by the three review passes."""
    return tuple((t['text'], t['speaker'], bool(t.get('join_previous'))) for t in turns)


def review(draft, *, trigger=(), max_rounds=MAX_ROUNDS):
    """Repeat full scans until no fixable findings remain or the round limit is reached."""
    turns = rows(draft/'transcript.jsonl')
    seen = set()
    rounds = 0
    rejected: dict = {}
    send('QUALITY_REVIEW_START', list(trigger))
    while True:
        state = review_state(turns)
        if state in seen:
            send('QUALITY_REVIEW_UNRESOLVED', ['修正によって同じ状態に戻りました'])
            return False
        seen.add(state)
        findings = collect(turns)
        completed(REVIEW_STEPS[0])
        if not findings:
            for step in REVIEW_STEPS[1:]:
                completed(step + '（該当なし）')
            break
        fill_candidates(turns, findings, rejected)
        completed(REVIEW_STEPS[1])
        proposed = decide_candidates(turns, findings, rejected)
        completed(REVIEW_STEPS[2])
        turns[:] = proposed
        completed(REVIEW_STEPS[3])
        rounds += 1
        if review_state(turns) == state or rounds >= max_rounds:
            break
        print('QUALITY_RESCAN 全観点の再査読を開始', flush=True)
        show_plan()

    anchors = json.loads((draft/'speakers.json').read_text())
    names = {t['speaker'] for t in turns if t.get('speaker')}
    for name in names:
        anchors.setdefault(name, [])
    anchors = {name: [at for at in times if any(t['speaker']==name and t['start']<=at<=t['end']
                                               for t in turns)]
               for name, times in anchors.items() if name in names}
    (draft/'speakers.json').write_text(json.dumps(anchors, ensure_ascii=False)+'\n')
    write_draft(draft, turns)
    print('QUALITY_REVIEW_OK', flush=True)
    return True


def before_report(base, draft, reference=None, *, always=False, max_rounds=MAX_ROUNDS):
    """The report gate invokes the same routine for reported or machine failures."""
    previous = set()
    if not always:
        review_notes(base, draft)
    code = gate(base, draft, reference, local_only=True)
    issues = [] if always else report_issues()
    if always or code or issues:
        if not always:
            show_plan()
        while True:
            state = (signature(rows(draft/'transcript.jsonl')), code)
            if state in previous:
                send('QUALITY_REVIEW_UNRESOLVED', issues or ['機械検査が未解決です'])
                return 2
            previous.add(state)
            trigger = [*issues, *(['機械検査不合格'] if code else [])]
            if not review(draft, trigger=trigger, max_rounds=max_rounds):
                return 2
            review_notes(base, draft)
            code = gate(base, draft, reference, local_only=True)
            issues = report_issues()
            if not code and not issues:
                completed('申し送りの消し忘れ確認')
                completed('再査読・機械検査')
                completed('成果報告前の確認')
                break
    print('LOCAL_REPORT_READY', flush=True)
    return 0


@contextmanager
def recording_lock(recording):
    lock_path = recording/'work/local-only/quality-review.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('同じ録画の品質改善が実行中です') from exc
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def output_version(output):
    return tuple((str(path.relative_to(output)), path.stat().st_ino, path.stat().st_mtime_ns,
                  path.stat().st_size)
                 for path in [output, *sorted(output.rglob('*'))])


def revise_output(recording, edit):
    """Edit a copy of the transcript, then replace the original only if it passes the check."""
    output = recording/'output'
    with recording_lock(recording):
        version = output_version(output)
        metadata = json.loads((output/'metadata.json').read_text())
        base = recording/metadata['initial']
        with tempfile.TemporaryDirectory(dir=base.parent) as temporary:
            stage = Path(temporary)/'output'
            shutil.copytree(output, stage)
            edit(stage, base)
            code = gate(base, stage, local_only=not metadata.get('audio_reviewed'))
            if code:
                return code
            if output_version(output) != version:
                raise RuntimeError('実行中に成果物が別の処理で更新されました')
            install_release(stage, output)
    return 0


def main():
    parser = argparse.ArgumentParser(description='既存の文字起こしを査読し、品質を改善する')
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('--max-rounds', type=int, default=MAX_ROUNDS, help='査読の周回の上限')
    args = parser.parse_args()
    if args.max_rounds < 1:
        parser.error('--max-rounds は1以上を指定してください')
    recording = args.recording.resolve()
    output = recording/'output'
    if not (output/'metadata.json').is_file():
        parser.error('文字起こしを指定してください')
    base = recording/json.loads((output/'metadata.json').read_text())['initial']
    if not (base/'processing.json').is_file():
        parser.error('一次認識データがありません')
    try:
        with recording_lock(recording):
            version = output_version(output)
            show_plan()
            read_dictionary(recording.parent/'dictionary.tsv')
            with tempfile.TemporaryDirectory(dir=base.parent) as temp:
                draft = Path(temp)/'output'
                shutil.copytree(output, draft)
                code = before_report(base, draft, always=True, max_rounds=args.max_rounds)
                if not code:
                    if output_version(output) != version:
                        raise RuntimeError('実行中に成果物が別の処理で更新されました')
                    install_release(draft, output)
                    (output/'transcript.md').read_text(encoding='utf-8')
                    print(output, flush=True)
                    completed('成果物の更新')
                return code
    except RuntimeError as exc:
        send('QUALITY_REVIEW_UNRESOLVED', [str(exc)])
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
