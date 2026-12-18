"""Verify first-pass publication order using the local synthetic fixture."""
from argparse import Namespace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import transcribe


class TwoPassTest(unittest.TestCase):
    def test_default_skips_enhancement(self):
        with tempfile.TemporaryDirectory() as td:
            args = Namespace(video=transcribe.ROOT/'tests/fixtures/sample.mp4', audit=False,
                             words=None, track=0, initial_only=False, reference=None,
                             repair_segments=[])
            with patch.object(transcribe,'repair') as repair:
                transcribe.process(args,Path(td),{})
                repair.assert_not_called()

    def test_primary_saved_before_repair(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            args = Namespace(video=transcribe.ROOT/'tests/fixtures/sample.mp4', audit=False,
                             words=None, track=0, initial_only=False, reference=None,
                             repair_segments=[0])
            captured = []
            def observe(folder, rows, *rest):
                saved = [json.loads(line) for line in (folder/'transcript.jsonl').read_text().splitlines()]
                self.assertTrue(saved)
                self.assertEqual(saved,json.loads(json.dumps(rows)))
                self.assertTrue(all([c['condition'] for c in row['candidates']]==['raw'] for row in rows))
                captured.append(len(saved))
            with patch.object(transcribe,'repair',side_effect=observe):
                transcribe.process(args,out,{})
            self.assertEqual(len(captured),1)


if __name__=='__main__':
    unittest.main()
