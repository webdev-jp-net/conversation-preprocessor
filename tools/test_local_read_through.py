"""One command reads a finished edition through and replaces it."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import local_read_through
import local_reader
import local_review
from quality import rows, write_draft


class LocalReadThroughTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.recording = Path(tmp.name).resolve()/'series/2026-01-01_0900'
        base = self.recording/'work/local-only/initial'
        base.mkdir(parents=True)
        (base/'processing.json').write_text('{}')
        self.output = self.recording/'output'
        self.output.mkdir()
        write_draft(self.output, [dict(start=0, end=1, speaker='甲', text='ご認識です。'),
                                  dict(start=1, end=2, speaker='乙', text='はい。')])
        (self.output/'speakers.json').write_text('{"甲":[0.5],"乙":[1.5]}')
        (self.output/'metadata.json').write_text(json.dumps(dict(read_through_pending=True, initial='work/local-only/initial', audio_reviewed=False, reactions_reviewed=False)))
        (self.output/'summary.txt').write_text('要約\n')

    def run_command(self, reader, code=0):
        with patch('sys.argv', ['local_read_through.py', str(self.recording)]), patch('local_reader.ready'), \
                patch('local_read_through.read_through', reader), \
                patch('local_read_through.gate', return_value=code), redirect_stdout(io.StringIO()) as out:
            return local_read_through.main(), out.getvalue()

    def test_the_read_result_replaces_the_edition(self):
        def reader(turns, stage, dictionary=None, supplement=None):
            self.assertEqual(dictionary, self.recording.parent/'dictionary.tsv')
            turns[0]['text'] = '誤認識です。'
            turns[1]['speaker'] = '甲'
            return '新しい要約'
        self.assertEqual(self.run_command(reader)[0], 0)
        self.assertEqual(rows(self.output/'transcript.jsonl')[0]['text'], '誤認識です。')
        self.assertIn('誤認識です。', (self.output/'transcript.md').read_text())
        self.assertEqual(json.loads((self.output/'speakers.json').read_text()), {'甲': [0.5]})
        self.assertEqual((self.output/'summary.txt').read_text(), '新しい要約\n')
        self.assertNotIn('read_through_pending', json.loads((self.output/'metadata.json').read_text()))

    def test_the_edition_stays_when_reading_or_the_check_fails(self):
        def change(turns, stage, dictionary=None, supplement=None):
            turns[0]['text'] = '誤認識です。'
            return '新しい要約'
        def fail(turns, stage, dictionary=None, supplement=None):
            raise RuntimeError('全体の通読を3回差し戻しても完了できませんでした')
        for reader, code in ((change, 2), (fail, 0)):
            result, text = self.run_command(reader, code)
            self.assertEqual(result, 2)
            self.assertIn('中止', text)
            self.assertEqual(rows(self.output/'transcript.jsonl')[0]['text'], 'ご認識です。')

    def run_steps(self, *replies, screen=lambda folder, session: {}, session='s'):
        """Dedicated readers do nothing; the starting agent gives the replies."""
        self.steps = []
        def read_once(turns, folder, instruction, dictionary=None, summary=''):
            self.steps.append(instruction)
            return '要約'
        feed = [reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False) for reply in replies]
        with patch.dict('os.environ', {'CLAUDE_CODE_SESSION_ID': session or ''}), \
                patch('builtins.input', side_effect=[*feed, EOFError]), \
                patch('local_reader.unread', screen), patch('local_review.read_once', read_once):
            if not session:
                os.environ.pop('CLAUDE_CODE_SESSION_ID')
            return self.run_command(local_review.read_through)

    def test_the_starting_agent_does_the_third_step(self):
        source = self.recording/'source'
        source.mkdir()
        (source/'transcript.txt').write_text('別の聞き取り')
        seen = {}
        def screen(folder, session):
            seen.update({path.name: path.read_text() for path in folder.iterdir()})
            return {}
        code, text = self.run_steps({'corrections': {'1': '誤認識です。'}}, screen=screen)
        self.assertEqual(code, 0)
        self.assertEqual(rows(self.output/'transcript.jsonl')[0]['text'], '誤認識です。')
        first, second, third, fourth = local_reader.instructions()
        self.assertEqual(self.steps, [first, second, fourth])
        self.assertIn(third, text)
        self.assertEqual(json.loads(seen['transcript.json'])[0]['text'], 'ご認識です。')
        self.assertEqual(seen['supplement.txt'], '別の聞き取り')

    def test_unread_lines_and_bad_replies_are_sent_back(self):
        states = iter([{'transcript.json': 1}, {}, {}])
        code, text = self.run_steps('{', {'summary': '要約'}, {}, {'corrections': {'9': 'ない行'}}, {},
                                    screen=lambda *args: next(states))
        self.assertEqual(code, 0)
        self.assertEqual(text.count('LOCAL_MAIN_READ 再送'), 4)
        self.assertIn('画面に出ていない行', text)
        self.assertIn('反映できなかった分だけ', text)

    def test_the_edition_stays_when_the_starting_agent_does_not_answer(self):
        code, text = self.run_steps()
        self.assertEqual(code, 2)
        self.assertIn('既存の成果物を維持', text)

    def test_an_open_speaker_keeps_the_edition_until_it_is_settled(self):
        turns = rows(self.output/'transcript.jsonl')
        turns[1]['speaker'] = ''
        write_draft(self.output, turns)
        (self.output/'speakers.json').write_text('{"甲":[0.5]}')
        answer = {'line': '2', 'speaker': '乙', 'notes': []}
        with patch('speakers.recording_tracks', return_value=[]), patch('speaker_look.look', return_value='view.png'):
            code, text = self.run_steps({}, dict(answer, speaker='不明'))
            self.assertEqual(code, 2)
            self.assertIn('SPEAKER_LOOK view.png', text)
            self.assertIn('既存の成果物を維持', text)
            self.assertEqual(rows(self.output/'transcript.jsonl')[1]['speaker'], '')
            self.assertEqual(self.run_steps({}, answer)[0], 0)
        self.assertEqual(rows(self.output/'transcript.jsonl')[1]['speaker'], '乙')

    def test_a_missing_session_record_is_stated(self):
        code, text = self.run_steps({}, session=None)
        self.assertEqual(code, 0)
        self.assertIn('確かめられません', text)


if __name__ == '__main__':
    unittest.main()
