"""判別不明音の1行だけを置き換え、他の行と不正な入力を守ることを確認する。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import spot_apply
from quality import UNKNOWN_SOUND, rows, write_draft
from spot_apply import apply, replace


def turns():
    return [dict(segment=0, start=0., end=1., speaker='甲', text='はい。', flags=[]),
            dict(segment=1, start=2., end=4., speaker='', text=UNKNOWN_SOUND, flags=[]),
            dict(segment=2, start=5., end=6., speaker='乙', text='次です。', flags=[])]


NOTE = [{'category': '本文・辞書', 'detail': '原音確認済み。Astra の返答「そう。」のまま記載。以後は文脈で判断する'}]
PARTS = [dict(start=2., end=3., speaker='甲', text='そう。', unsure=True),
         dict(start=3., end=4., speaker='乙', text='うん。')]


class ReplaceTest(unittest.TestCase):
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

    def test_unknown_speaker_is_accepted(self):
        new = replace(turns(), 2, [dict(start=2., end=4., speaker='', text='うん。')])
        self.assertEqual((new[1]['speaker'], new[1]['text']), ('', 'うん。'))

    def test_rejected(self):
        good = dict(start=2., end=4., speaker='', text='うん。')
        for line, parts in ((1, [dict(good, start=0., end=1.)]), (0, [good]), (4, [good]), (1, []),
                            (2, [dict(good, end=3.)]), (2, [dict(good, text='')]),
                            (2, [dict(good, text=UNKNOWN_SOUND)]), (2, [dict(good, text='あ\nい')]),
                            (2, [dict(good, notes=NOTE)]), (2, [dict(good, unsure='はい')])):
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
                (output/'speakers.json').write_text('{"甲": []}')
                (output/'metadata.json').write_text(json.dumps({'initial': 'work/local-only/initial'}))
                with patch.object(spot_apply, 'gate', return_value=code):
                    self.assertEqual(apply(recording, 2, PARTS), code)
                self.assertEqual(len(rows(output/'transcript.jsonl')), 3 if code else 4)
                self.assertEqual('うん。' in (output/'transcript.md').read_text(), not code)
                self.assertEqual('うん。' in (output/'transcript.srt').read_text(), not code)
                self.assertEqual('乙' in json.loads((output/'speakers.json').read_text()), not code)


if __name__ == '__main__':
    unittest.main()
