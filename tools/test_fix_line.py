"""指定した文が、指定した1行だけに入ることを確認する。"""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import fix_line
from quality import UNKNOWN_SOUND, rows, write_draft


class FixLineTest(unittest.TestCase):
    def test_only_the_given_words_enter_only_the_given_line(self):
        with tempfile.TemporaryDirectory() as temp:
            recording = Path(temp).resolve()
            output = recording/'output'
            output.mkdir()
            (recording/'work/local-only/initial').mkdir(parents=True)
            turns = [dict(start=0., end=1., speaker='甲', text='次の駅です。', flags=[]),
                     dict(start=1., end=2., speaker='乙', text='はい。', flags=[]),
                     dict(start=2., end=3., speaker='', text=UNKNOWN_SOUND, flags=[])]
            write_draft(output, turns)
            (output/'metadata.json').write_text(json.dumps(dict(initial='work/local-only/initial')))
            read = lambda: rows(output/'transcript.jsonl')
            with patch('builtins.print') as shown:
                with patch('local_quality_review.gate', return_value=0):
                    for line, text in ((1, ''), (1, '二行の\n文です。'), (3, '次の役です。'), (9, '次の役です。')):
                        with self.assertRaises(ValueError):
                            fix_line.fix(recording, line, text, '試す')
                    self.assertEqual(read(), turns)
                    self.assertEqual(fix_line.fix(recording, 1, '次の役です。', '役の話をしているため'), 0)
                self.assertEqual(read(), [dict(turns[0], text='次の役です。'), *turns[1:]])
                self.assertIn('直す前: 次の駅です。', shown.call_args.args[0])
                with patch('local_quality_review.gate', return_value=2):
                    self.assertEqual(fix_line.fix(recording, 2, '次の役です。', '試す'), 2)
                self.assertEqual(read()[1]['text'], 'はい。')
                with self.assertRaisesRegex(ValueError, '何のために'):
                    fix_line.fix(recording, 1, '次の役です。', ' ')
            entry, = map(json.loads, (recording/fix_line.LOG).read_text().splitlines())
            self.assertTrue(datetime.fromisoformat(entry.pop('at')).tzinfo)
            self.assertEqual(entry, dict(why='役の話をしているため', line=1, start=0., speaker='甲',
                                         before='次の駅です。', after='次の役です。'))



if __name__ == '__main__':
    unittest.main()
