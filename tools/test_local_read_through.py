"""One command reads a finished edition through and replaces it."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import local_read_through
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
        (self.output/'metadata.json').write_text(json.dumps(dict(initial='work/local-only/initial', audio_reviewed=False, reactions_reviewed=False)))
        (self.output/'summary.txt').write_text('要約\n')

    def run_command(self, reader, code=0):
        with patch('sys.argv', ['local_read_through.py', str(self.recording)]), patch('local_reader.ready'), \
                patch('local_read_through.read_through', reader), \
                patch('local_read_through.gate', return_value=code), redirect_stdout(io.StringIO()) as out:
            return local_read_through.main(), out.getvalue()

    def test_the_read_result_replaces_the_edition(self):
        def reader(turns, stage, dictionary=None):
            self.assertEqual(dictionary, self.recording.parent/'dictionary.tsv')
            turns[0]['text'] = '誤認識です。'
            turns[1]['speaker'] = '甲'
            return '新しい要約'
        self.assertEqual(self.run_command(reader)[0], 0)
        self.assertEqual(rows(self.output/'transcript.jsonl')[0]['text'], '誤認識です。')
        self.assertIn('誤認識です。', (self.output/'transcript.md').read_text())
        self.assertEqual(json.loads((self.output/'speakers.json').read_text()), {'甲': [0.5]})
        self.assertEqual((self.output/'summary.txt').read_text(), '新しい要約\n')

    def test_the_edition_stays_when_reading_or_the_check_fails(self):
        def change(turns, stage, dictionary=None):
            turns[0]['text'] = '誤認識です。'
            return '新しい要約'
        def fail(turns, stage, dictionary=None):
            raise RuntimeError('全体の通読を3回差し戻しても完了できませんでした')
        for reader, code in ((change, 2), (fail, 0)):
            result, text = self.run_command(reader, code)
            self.assertEqual(result, 2)
            self.assertIn('中止', text)
            self.assertEqual(rows(self.output/'transcript.jsonl')[0]['text'], 'ご認識です。')


if __name__ == '__main__':
    unittest.main()
