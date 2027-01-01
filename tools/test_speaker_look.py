"""行を渡すだけで前後1秒を含む画面が出ること、同じ画面を作り直さないことを確認する。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import speaker_look


class SpeakerLookTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()/'initial'
        self.base.mkdir()

    def test_the_picture_covers_a_second_on_either_side_and_is_made_once(self):
        with patch.object(speaker_look, 'view', side_effect=lambda base, a, b, image: image.write_bytes(b'x')) as view:
            first = speaker_look.look(self.base, dict(start=.5, end=2.))
            self.assertEqual(speaker_look.look(self.base, dict(start=.5, end=2.)), first)
        self.assertEqual(view.call_args.args, (self.base, 0, 3., first))
        self.assertEqual(view.call_count, 1)
        self.assertTrue(first.is_file())

    def test_a_picture_that_cannot_be_made_is_reported(self):
        with patch.object(speaker_look, 'view', side_effect=OSError('切断')), self.assertRaisesRegex(ValueError, '画面を出せませんでした: 切断'):
            speaker_look.look(self.base, dict(start=5., end=6.))


if __name__ == '__main__':
    unittest.main()
