"""画面補足抽出が、選んだ画面だけを発言に付け、失敗時に元の文字起こしを守ることを確認する。"""
import json
import shutil
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from local_quality_review import revise_output
from quality import rows, write_draft
from screen_supplement import supplement
from transcribe import ROOT, save


class ScreenSupplementTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.recording = Path(temporary.name)
        base = self.recording/'work/initial'
        shutil.copytree(ROOT/'tests/results/baseline', base)
        info = json.loads((base/'processing.json').read_text())
        info['source'] = str(ROOT/'tests/fixtures/sample.mp4')
        info.pop('cer')
        save(base/'processing.json', info)
        self.output = self.recording/'output'
        self.output.mkdir()
        write_draft(self.output, [dict(segment=0, start=.674, end=5.822, speaker='Kyoko',
                                       text=(ROOT/'tests/fixtures/ref.txt').read_text().strip())])
        save(self.output/'speakers.json', {'Kyoko': [1.0]})
        save(self.output/'metadata.json', dict(initial='work/initial', audio_reviewed=False))

    def run_with(self, *replies):
        with patch('sys.stdin', StringIO('\n'.join(map(json.dumps, replies)))):
            return revise_output(self.recording, supplement)

    def images(self):
        return sorted(path.name for path in self.output.glob('screens/*.png'))

    def test_chosen_screens_are_attached(self):
        subtitles = (self.output/'transcript.srt').read_bytes()
        self.assertEqual(self.run_with(
            {'preview': [1, 2, 3]},
            {'screens': {'1': [{'at': 2, 'cursor': [12, 18]}, {'at': 1}]}, 'done': True}), 0)
        self.assertEqual(rows(self.output/'transcript.jsonl')[0]['screens'],
                         [{'at': 1}, {'at': 2, 'cursor': [12, 18]}])
        self.assertEqual(self.images(), ['1000.png', '2000.png'])
        self.assertIn('screens/2000.png', (self.output/'transcript.md').read_text())
        self.assertEqual((self.output/'transcript.srt').read_bytes(), subtitles)

        self.assertEqual(self.run_with({'done': True}), 0)
        self.assertEqual(self.images(), ['1000.png', '2000.png'])
        self.assertEqual(self.run_with({'screens': {'1': [{'at': 2}]}, 'done': True}), 0)
        self.assertEqual(self.images(), ['2000.png'])

    def test_failure_keeps_the_transcript(self):
        before = {path.name: path.read_bytes() for path in self.output.iterdir()}
        for replies, error in (([{'screens': {'1': [{'at': 1}]}, 'done': True}], ValueError),
                               ([{'preview': [99]}], ValueError), ([{'preview': [1]}], RuntimeError)):
            with self.subTest(replies=replies), self.assertRaises(error):
                self.run_with(*replies)
        self.assertEqual({path.name: path.read_bytes() for path in self.output.iterdir()}, before)


if __name__ == '__main__':
    unittest.main()
