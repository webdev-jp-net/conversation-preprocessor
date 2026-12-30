"""Quality-review report gate and candidate generation."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from local_quality_review import before_report, collect, fill_candidates, decide_candidates, recording_lock, output_version
from local_review import update
from quality import render, rows, write_draft


class LocalQualityReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.draft = Path(tmp.name)
        self.turns = [dict(start=0,end=1,speaker='甲',text='ご認識です。')]
        write_draft(self.draft, self.turns)
        (self.draft/'speakers.json').write_text('{"甲":[]}')

    def run_review(self, replies, *, gate_codes=(0,0), always=False):
        with patch('local_quality_review.gate', side_effect=gate_codes), \
                patch('builtins.input', side_effect=map(json.dumps,replies)), \
                redirect_stdout(io.StringIO()) as output:
            code = before_report(self.draft, self.draft, always=always)
        return code, output.getvalue()

    def test_report_issue_triggers_scan_candidate_decision_and_rescan(self):
        replies = [
            {'issues':['誤認識が残っている']},
            {'lines':[]}, {'lines':[]}, {'lines':[[1]]},
            {'id':1,'outside_scope':'原音が必要'},
            {'id':1,'candidate':{'corrections':{'1':'ご認識です。'}}},
            {'id':1,'candidate':{'corrections':{'1':'誤認識です。'}}},
            {'id':1,'adopt':True},
            {'lines':[]}, {'lines':[]}, {'lines':[]},
            {'issues':[]},
        ]
        code, output = self.run_review(replies)
        self.assertEqual(code,0)
        self.assertEqual(output.count('QUALITY_CRITERION'),6)
        self.assertEqual(output.count('QUALITY_CANDIDATE 再送'),2)
        self.assertIn('LOCAL_REPORT_READY',output)
        self.assertLess(output.index('QUALITY_STEP - [x] 全件の修正候補を作成'), output.index('QUALITY_STEP - [x] 別担当が全候補の採否を判定'))
        self.assertLess(output.index('QUALITY_DECISIONS_READY'), output.index('QUALITY_STEP - [x] 採用された修正を反映'))
        self.assertEqual(rows(self.draft/'transcript.jsonl')[0]['text'],'誤認識です。')

    def test_round_limit_stops_rescan_and_releases_adopted_changes(self):
        replies = [
            {'lines': []}, {'lines': []}, {'lines': [[1]]},
            {'id': 1, 'candidate': {'corrections': {'1': '誤認識です。'}}},
            {'id': 1, 'adopt': True},
            {'lines': []}, {'lines': []}, {'lines': [[1]]},
            {'id': 1, 'candidate': {'corrections': {'1': '誤認識でした。'}}},
            {'id': 1, 'adopt': True},
            {'issues': []},
        ]
        with patch('local_quality_review.gate', side_effect=(0, 0)), \
                patch('builtins.input', side_effect=map(json.dumps, replies)), \
                redirect_stdout(io.StringIO()) as output:
            code = before_report(self.draft, self.draft, always=True, max_rounds=2)
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().count('QUALITY_CRITERION'), 6)
        self.assertEqual(output.getvalue().count('QUALITY_RESCAN'), 1)
        self.assertIn('LOCAL_REPORT_READY', output.getvalue())
        self.assertEqual(rows(self.draft/'transcript.jsonl')[0]['text'], '誤認識でした。')

    def test_notes_only_are_saved_without_rescan(self):
        note = {'category': '本文・辞書', 'detail': '原音で語句を確認する'}
        replies = [
            {'lines': []}, {'lines': []}, {'lines': [[1]]},
            {'id': 1, 'candidate': {'corrections': {'1': '誤認識です。'}}},
            {'id': 1, 'adopt': False, 'notes': {'1': [note]}},
            {'line': '1', 'notes': [note]},
            {'issues': []},
        ]
        code, output = self.run_review(replies, always=True)
        self.assertEqual(code, 0)
        self.assertEqual(output.count('QUALITY_CRITERION'), 3)
        self.assertNotIn('QUALITY_RESCAN', output)
        self.assertIn('LOCAL_REPORT_READY', output)
        self.assertEqual(rows(self.draft/'transcript.jsonl'), [dict(self.turns[0], notes=[note])])

    def test_all_candidates_must_be_filled_before_decisions(self):
        turns = [dict(self.turns[0]), dict(start=1,end=2,speaker='乙',text='確認します。')]
        findings = [
            dict(id=1,category='本文・辞書',lines=[1],candidate=None),
            dict(id=2,category='話者',lines=[2],candidate=None),
        ]
        replies = [
            {'id':1,'candidate':{'corrections':{'1':'誤認識です。'}}},
            {'id':2,'adopt':False},
            {'id':2,'candidate':{}},
            {'id':2,'candidate':{'lines':{'2':'甲'}}},
            {'id':1,'adopt':True}, {'id':2,'adopt':False},
        ]
        with patch('builtins.input', side_effect=map(json.dumps,replies)), redirect_stdout(io.StringIO()) as output:
            fill_candidates(turns,findings)
            self.assertEqual(turns[0]['text'],'ご認識です。')
            proposed = decide_candidates(turns,findings)
            self.assertEqual(turns[0]['text'],'ご認識です。')
        self.assertEqual(output.getvalue().count('QUALITY_CANDIDATE 再送'),2)
        self.assertLess(output.getvalue().index('QUALITY_CANDIDATES_READY'),output.getvalue().index('QUALITY_DECISION '))
        self.assertEqual(proposed[0]['text'],'誤認識です。')
        self.assertEqual(proposed[1]['speaker'],'乙')

    def test_machine_failure_starts_review_even_without_report_issues(self):
        replies: list[dict[str, object]] = [
            {'issues':[]},
            {'lines':[]}, {'lines':[]}, {'lines':[]},
            {'issues':[]},
        ]
        code, output = self.run_review(replies,gate_codes=(2,2))
        self.assertEqual(code,2)
        self.assertIn('QUALITY_REVIEW_START',output)
        self.assertNotIn('LOCAL_REPORT_READY',output)

    def test_standalone_starts_with_scan_even_if_no_report_issue(self):
        replies: list[dict[str, object]] = [
            {'lines':[]}, {'lines':[]}, {'lines':[]},
            {'issues':[]},
        ]
        code, output = self.run_review(replies,always=True)
        self.assertEqual(code,0)
        self.assertLess(output.index('QUALITY_SCAN'),output.index('LOCAL_REPORT_CHECK'))
        self.assertIn('LOCAL_REPORT_READY',output)

    def test_collector_returns_only_line_numbers_and_cannot_exclude_candidate(self):
        replies = [
            {'lines':[]}, {'lines':[]},
            {'findings':[], 'uncertain':[]},
            {'lines':[[1]]},
            {'id':1,'candidate':{'corrections':{'1':'誤認識です。'}}},
            {'id':1,'adopt':False},
            {'issues':[]},
        ]
        code, output = self.run_review(replies,always=True)
        self.assertEqual(code,0)
        self.assertIn('QUALITY_SCAN 再送',output)
        self.assertIn('QUALITY_CANDIDATES_READY',output)
        self.assertEqual(rows(self.draft/'transcript.jsonl'),self.turns)

    def test_cross_speaker_boundary_candidate_is_kept_until_decision(self):
        turns = [dict(self.turns[0]), dict(start=1,end=2,speaker='乙',text='確認します。')]
        for adopt_speaker in (True, False):
            with self.subTest(adopt_speaker=adopt_speaker):
                findings = [
                    dict(id=1,category='話者',lines=[2],candidate=None),
                    dict(id=2,category='区切り',lines=[1,2],candidate=None),
                ]
                replies = [
                    {'id':1,'candidate':{'lines':{'2':'甲'}}},
                    {'id':2,'candidate':{'join':[2]}},
                    {'id':1,'adopt':adopt_speaker},
                    {'id':2,'adopt':True},
                ]
                if not adopt_speaker:
                    replies.append({'id':2,'adopt':False})
                with patch('builtins.input', side_effect=map(json.dumps,replies)), redirect_stdout(io.StringIO()) as output:
                    fill_candidates(turns,findings)
                    proposed = decide_candidates(turns,findings)
                self.assertNotIn('QUALITY_CANDIDATE 再送',output.getvalue())
                self.assertEqual(bool(proposed[1].get('join_previous')),adopt_speaker)
                self.assertEqual('QUALITY_DECISION 再送' in output.getvalue(),not adopt_speaker)

    def test_rejected_candidate_is_reused_only_with_identical_context(self):
        turns = [dict(self.turns[0]), dict(start=1,end=2,speaker='乙',text='確認します。')]
        cache: dict = {}
        def item():
            return dict(id=1,category='本文・辞書',lines=[1],candidate=None)

        with redirect_stdout(io.StringIO()):
            first = [item()]
            with patch('builtins.input', side_effect=map(json.dumps,[
                {'id':1,'candidate':{'corrections':{'1':'誤認識です。'}}},
                {'id':1,'adopt':False},
            ])):
                fill_candidates(turns,first,cache)
                decide_candidates(turns,first,cache)
            same = [item()]
            with patch('builtins.input', side_effect=AssertionError('既判定の応答が要求された')):
                fill_candidates(turns,same,cache)
                decide_candidates(turns,same,cache)
            self.assertEqual(same[0]['candidate'],first[0]['candidate'])
            turns[1]['text'] = '文字起こしの間違いを話しています。'
            changed = [item()]
            with patch('builtins.input', side_effect=map(json.dumps,[
                {'id':1,'candidate':{'corrections':{'1':'誤認識です。'}}},
                {'id':1,'adopt':True},
            ])) as response:
                fill_candidates(turns,changed,cache)
                result = decide_candidates(turns,changed,cache)
            self.assertEqual(response.call_count,2)
            self.assertEqual(result[0]['text'],'誤認識です。')

    def test_batch_keeps_valid_candidates_and_retries_only_invalid_id(self):
        turns = [dict(self.turns[0]), dict(start=1,end=2,speaker='乙',text='確認します。')]
        findings = [
            dict(id=1,category='本文・辞書',lines=[1],candidate=None),
            dict(id=2,category='話者',lines=[2],candidate=None),
        ]
        replies = [
            {'candidates':[
                {'id':1,'candidate':{'corrections':{'1':'誤認識です。'}}},
                {'id':2,'candidate':{}},
            ]},
            {'candidates':[{'id':2,'candidate':{'lines':{'2':'甲'}}}]},
        ]
        with patch('builtins.input', side_effect=map(json.dumps,replies)) as response, redirect_stdout(io.StringIO()) as output:
            fill_candidates(turns,findings)
        self.assertEqual(response.call_count,2)
        self.assertIn('"accepted": [1], "pending": [2]',output.getvalue())
        self.assertIn('"accepted": [2], "pending": []',output.getvalue())
        self.assertTrue(all(item['candidate'] for item in findings))

    def test_recording_lock_excludes_another_run_and_releases(self):
        recording = self.draft/'recording'
        (recording/'work/local-only').mkdir(parents=True)
        with recording_lock(recording):
            with self.assertRaisesRegex(RuntimeError,'実行中'):
                with recording_lock(recording):
                    self.fail('重複起動')
        with recording_lock(recording):
            pass

    def test_output_version_detects_updates(self):
        before = output_version(self.draft)
        (self.draft/'transcript.md').write_text('別の成果物')
        self.assertNotEqual(output_version(self.draft),before)

    def test_parallel_scan_results_use_current_snapshot_and_all_pages(self):
        turns = [dict(self.turns[0]), dict(start=1,end=2,speaker='乙',text='確認します。')]
        output = io.StringIO()
        actions = []

        def respond():
            info = json.loads(next(line.split(' ',1)[1] for line in output.getvalue().splitlines()
                                   if line.startswith('QUALITY_SCAN_INPUT ')))
            snapshot = json.loads(Path(info['path']).read_text())
            self.assertEqual(len(snapshot['rows']),2)
            self.assertEqual(snapshot['pages'],[{'start':1,'end':1},{'start':2,'end':2}])
            actions.append(1)
            if len(actions)==1:
                return json.dumps({'snapshot':'old','scans':[]})
            if len(actions)==2:
                return json.dumps({'snapshot':info['snapshot'],'scans':[
                    {'category':'本文・辞書','start':2,'end':2,'lines':[[2]]},
                    {'category':'話者','start':1,'end':1,'lines':[[1]]},
                ]})
            return json.dumps({'snapshot':info['snapshot'],'scans':[
                {'category':'話者','start':2,'end':2,'lines':[]},
                {'category':'区切り','start':1,'end':1,'lines':[]},
                {'category':'区切り','start':2,'end':2,'lines':[]},
                {'category':'本文・辞書','start':1,'end':1,'lines':[]},
            ]})

        with patch('local_quality_review.pages', return_value=[(0,1),(1,2)]), \
                patch('builtins.input',side_effect=respond),redirect_stdout(output):
            findings = collect(turns)
        self.assertEqual(len(actions),3)
        self.assertIn('QUALITY_SCAN 再送',output.getvalue())
        self.assertEqual([(item['category'],item['lines']) for item in findings],
                         [('話者',[1]),('本文・辞書',[2])])

    def test_joins_follow_a_reaction_reassigned_to_someone_else(self):
        def turn(start, text, **extra):
            return dict(start=start, end=start+1, speaker='甲', text=text, **extra)
        for extra in ({}, {'segment':0}):  # 認識した区間に由来する反応の行も同じ扱い
            turns = [turn(0,'昨日は'), turn(.5,'（笑）',**extra), turn(1,'晴れ。',join_previous=True),
                     turn(2,'ご認識です。')]
            self.assertIn('昨日は（笑）晴れ。', render(turns)[0])
            update(turns, {'corrections':{'4':'誤認識です。'}}, 4, 'LOCAL_TEXT')
            self.assertTrue(turns[2].get('join_previous'))
            if not extra:
                turns[1]['speaker'] = '乙'
            else:
                update(turns, {'corrections':{},'lines':{'2':'乙'}}, 4, 'LOCAL_TEXT')
            md, srt = render(turns)
            self.assertIn('甲**  \n昨日は晴れ。\n\n**00:00:00　乙**  \n（笑）', md)
            self.assertIn('甲　昨日は晴れ。\n乙　（笑）', srt)
            update(turns, {'join':[],'break':[3]}, 4, 'LOCAL_BOUNDARIES')
            update(turns, {'join':[3],'break':[]}, 4, 'LOCAL_BOUNDARIES')
            self.assertTrue(turns[2]['join_previous'])
            update(turns, {'corrections':{},'lines':{'1':'丙'}}, 4, 'LOCAL_TEXT')
            self.assertNotIn('join_previous', turns[2])


if __name__=='__main__':
    unittest.main()
