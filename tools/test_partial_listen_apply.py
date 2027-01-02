"""判別不明音の1行だけを置き換え、他の行と不正な入力を守ることを確認する。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from quality import UNKNOWN_SOUND, rows, write_draft
from line_edit import keep_segments
from partial_listen_apply import apply, replace


def turns():
    return [dict(segment=0, start=0., end=1., speaker='甲', text='はい。', flags=[]),
            dict(segment=1, start=2., end=4., speaker='', text=UNKNOWN_SOUND, flags=[]),
            dict(segment=2, start=5., end=6., speaker='乙', text='次です。', flags=[])]


NOTE = [{'category': '話者', 'detail': '声を確認する'}]
PARTS = [dict(start=2., end=3., speaker='甲', text='そう。', notes=NOTE),
         dict(start=3., end=4., speaker='乙', text='うん。')]


class ReplaceTest(unittest.TestCase):
    def test_a_joined_line_keeps_every_recognized_interval(self):
        windows = [dict(id=0, start=0., end=2.), dict(id=1, start=3., end=5.)]
        fresh = [dict(start=0., end=1.5, segment=0), dict(start=3.5, end=5., segment=0)]
        keep_segments(dict(segment=0, segments=[0, 0, 1]), fresh, windows)
        self.assertEqual([t['segments'] for t in fresh], [[0, 0], [1]])
        self.assertEqual([t['segment'] for t in fresh], [0, 1])

    def test_split(self):
        old = turns()
        new = replace(old, 2, PARTS)
        self.assertEqual([new[0], new[3]], [old[0], old[2]])
        self.assertEqual([(t['speaker'], t['text'], t['segment']) for t in new[1:3]],
                         [('甲', 'そう。', 1), ('乙', 'うん。', 1)])
        self.assertEqual(new[1]['notes'], NOTE)
        self.assertNotIn('notes', new[2])

    def test_empty_parts_remove_only_the_line(self):
        old = turns()
        self.assertEqual(replace(old, 2, []), [old[0], old[2]])

    def test_line_waiting_for_the_original_sound_is_corrected(self):
        waiting = [{'category': '本文・辞書', 'detail': '語を原音で確認する'}]
        old = turns()
        old[2].update(voice='speaker_1', join_previous=True, notes=waiting)
        part = dict(start=5., end=6., speaker='乙', text='次の駅です。', notes=[])
        new = replace(old, 3, [part])
        self.assertEqual((new[2]['text'], new[2]['voice'], new[2]['join_previous']), ('次の駅です。', 'speaker_1', True))
        self.assertNotIn('notes', new[2])
        old[2]['overlap'] = True
        self.assertTrue(replace(old, 3, [part])[2]['overlap'])
        with self.assertRaises(ValueError):
            replace(old, 3, [])
        old[2]['notes'] = [{'category': '本文・辞書', 'detail': '原音確認済み。以後は文脈で判断する'}]
        with self.assertRaises(ValueError):
            replace(old, 3, [part])

    def test_confirmed_speaker_clears_the_pending_mark(self):
        old = turns()
        old[2].update(speaker='', flags=['話者照合待ち'], screens=[{'at': 5.5}])
        part = dict(start=5., end=6., speaker='乙', text='次です。')
        new = replace(old, 3, [part])[2]
        self.assertEqual((new['speaker'], new['flags'], new['screens']), ('乙', [], [{'at': 5.5}]))
        old[2]['screens'] = [{'at': 4.8}, {'at': 5.7}, {'at': 7}]
        first, second = replace(old, 3, [dict(part, end=5.5), dict(part, start=5.5, speaker='甲')])[2:]
        self.assertEqual((first['screens'], second['screens']), ([{'at': 4.8}], [{'at': 5.7}, {'at': 7}]))

    def test_unknown_speaker_is_accepted(self):
        new = replace(turns(), 2, [dict(start=2., end=4., speaker='', text='うん。')])
        self.assertEqual((new[1]['speaker'], new[1]['text']), ('', 'うん。'))

    def test_rejected(self):
        good = dict(start=2., end=4., speaker='', text='うん。')
        for line, parts in ((1, [dict(good, start=0., end=1.)]), (0, [good]), (4, [good]), (1, []),
                            (2, [dict(good, end=3.)]), (2, [dict(good, text='')]),
                            (2, [dict(good, text=UNKNOWN_SOUND)]), (2, [dict(good, text='あ\nい')]),
                            (2, [dict(good, notes=[{'category': '別'}])])):
            with self.subTest(line=line, parts=parts), self.assertRaises(ValueError):
                replace(turns(), line, parts)


class ApplyTest(unittest.TestCase):
    def test_install_only_after_gate(self):
        for code in (2, 0):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as temp:
                recording = Path(temp)
                output = recording/'output'
                output.mkdir()
                (recording/'work/local-only/initial').mkdir(parents=True)
                write_draft(output, turns())
                (output/'speakers.json').write_text('{"甲": [0.5], "丙": [3.0]}')
                (output/'metadata.json').write_text(json.dumps({'initial': 'work/local-only/initial'}))
                with patch('local_quality_review.gate', return_value=code), patch('partial_listen_apply.check_parts') as proof:
                    self.assertEqual(apply(recording, 2, PARTS), code)
                proof.assert_called_once()
                self.assertEqual(len(rows(output/'transcript.jsonl')), 3 if code else 4)
                self.assertEqual('うん。' in (output/'transcript.md').read_text(), not code)
                self.assertEqual('うん。' in (output/'transcript.srt').read_text(), not code)
                self.assertEqual(json.loads((output/'speakers.json').read_text()),
                                 {'甲': [0.5], '丙': [3.0]} if code else {'甲': [0.5], '乙': []})


if __name__ == '__main__':
    unittest.main()
