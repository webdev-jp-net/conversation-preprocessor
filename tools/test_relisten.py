"""話者の確かめで、同じ行の声を黙って二度聞けないことを確認する。"""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import relisten
from evidence import totals


class RelistenTest(unittest.TestCase):
    def test_one_line_is_heard_once_unless_the_reply_was_lost(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            base = root/'work/initial'
            base.mkdir(parents=True)
            (root/'output').mkdir()
            (root/'output/transcript.jsonl').write_text(json.dumps(dict(start=1., end=2., speaker='', text='はい。'))+'\n')

            def run(*more):
                shown = io.StringIO()
                with patch('sys.argv', ['relisten.py', str(base), '0', '3', *more]), patch('sys.stdout', shown), \
                        patch('sys.stderr', shown), patch.object(relisten, 'playback', return_value=b'RIFF'):
                    try:
                        relisten.main()
                    except SystemExit:
                        pass
                return shown.getvalue()
            self.assertIn('範囲外', run('--line', '2'))
            self.assertEqual(run('--line', '1'), 'UklGRg==\n')
            self.assertIn('聞き終えています', run('--line', '1'))
            self.assertEqual(run('--line', '1', '--again'), 'UklGRg==\n')
            self.assertIn('聞き終えています', run('--line', '1', '--again'))
            self.assertEqual(totals(base)['voices'], 2)


if __name__ == '__main__':
    unittest.main()
