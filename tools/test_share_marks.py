"""画面共有の印が、検査・表示・通読・出力を通っても発言と混ざらないことを確かめる。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import reader_double
from local_review import review, update
from quality import SHARE_TEXT, publish, render, rows, write_draft
import test_quality
from transcribe import spoken


def mark(kind, start, speaker='名前太郎'):
    return dict(start=start, end=start+.1, speaker=speaker, text=SHARE_TEXT[kind], share=kind, flags=[])


class ShareMarksTest(unittest.TestCase):
    setUp = test_quality.QualityTest.setUp
    write = test_quality.QualityTest.write
    issues = test_quality.QualityTest.issues

    def test_marks_pass_the_gate_without_counting_as_speech(self):
        before = self.issues()
        self.turns += [mark('start', 1.0), mark('end', 5.0)]
        self.write()
        self.assertEqual(self.issues(), before)
        self.assertEqual([spoken(t) for t in self.turns], [True, False, False])

    def test_broken_marks_are_reported(self):
        for marks in ([mark('end', 1.0)], [mark('start', 1.0), mark('start', 2.0)],
                      [mark('start', 1.0, '')], [dict(mark('start', 1.0), text='共有')]):
            with self.subTest(marks=marks):
                self.turns[1:] = marks
                self.write()
                self.assertIn('画面共有の印の不正', self.issues())

    def test_render_names_the_sharer_and_never_joins_across(self):
        turns = [dict(start=0, end=1, speaker='名前太郎', text='技'), mark('start', 1),
                 dict(start=2, end=3, speaker='名前太郎', text='術', join_previous=True)]
        md, srt = render(turns)
        self.assertIn('**00:00:01**  \n［画面共有開始：名前太郎］', md)
        self.assertIn('\n［画面共有開始：名前太郎］\n', srt)
        self.assertNotIn('技術', md)
        self.assertEqual(md.count('［画面共有開始：名前太郎］'), 1)

    def test_render_still_joins_speech_after_a_reaction(self):
        md, _ = render([dict(start=0, end=1, speaker='名前太郎', text='（うなずき）', reaction=True),
                        dict(start=2, end=3, speaker='名前太郎', text='します。', join_previous=True)])
        self.assertIn('（うなずき）します。', md)

    def test_corrections_cannot_rewrite_a_mark(self):
        turns = [mark('start', 1)]
        for field in ('lines', 'corrections'):
            with self.assertRaises(ValueError):
                update(turns, {'corrections': {}, field: {'1': '別の文'}}, 1, 'LOCAL_TEXT')

    def test_review_places_marks_before_the_dedicated_reader(self):
        with tempfile.TemporaryDirectory() as td:
            draft, stage = Path(td), Path(td)/'stage'
            stage.mkdir()
            write_draft(draft, [dict(start=i, end=i+1, speaker='甲', text=text) for i, text in enumerate('技術')])
            (draft/'speakers.json').write_text('{}')
            answers = [{'join': [], 'break': []}, {'corrections': {}}]
            checked = []
            with patch('builtins.input', side_effect=map(json.dumps, answers)), \
                    patch('local_reader.launch', reader_double.play), patch('local_reader.ready'):
                review(draft, stage, check=lambda step, skipped=False: checked.append((step, skipped)),
                       share=lambda turns: ('marked', [turns[0], mark('start', 1, '甲'), turns[1]]))
            result = rows(stage/'transcript.jsonl')
            self.assertEqual([t.get('share') for t in result], [None, 'start', None])
            self.assertNotIn('join_previous', result[2])
            steps = [step for step, _ in checked]
            self.assertLess(steps.index('画面共有の判定'), steps.index('専任の担当による全体の通読'))

    def test_publish_records_the_verdict(self):
        output = self.base.parent/'output'
        def verdict():
            return json.loads((output/'metadata.json').read_text()).get('screen_share')
        publish(self.base, self.draft, output, '簡易版', screen_share='none')
        self.assertEqual(verdict(), 'none')
        publish(self.base, self.draft, output, '簡易版')
        self.assertIsNone(verdict())
        self.turns += [mark('start', 1.0)]
        self.write()
        publish(self.base, self.draft, output, '簡易版', screen_share='marked')
        self.assertEqual(verdict(), 'marked')
        self.assertEqual([t.get('share') for t in rows(output/'transcript.jsonl')], [None, 'start'])


if __name__ == '__main__':
    unittest.main()
