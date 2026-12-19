"""Verify first-pass publication order using the local synthetic fixture."""
from argparse import Namespace
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import transcribe


class TwoPassTest(unittest.TestCase):
    def test_changed_source_uses_fixed_paths(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)/'work'
            base = work/'initial'
            base.mkdir(parents=True)
            (work/'draft').mkdir()
            (work/'reactions.json').touch()
            (work/'listening-sample.jsonl').touch()
            args = Namespace(video=Path(td)/'recording.mp4')
            with patch.object(transcribe, 'process', side_effect=OSError):
                with self.assertRaises(OSError):
                    transcribe.refresh_source(base, args)
            self.assertTrue((work/'draft').exists())
            self.assertTrue((work/'reactions.json').exists())
            with patch.object(transcribe, 'process'):
                transcribe.refresh_source(base, args)
            self.assertEqual(set(work.iterdir()), {base, work/'listening-sample.jsonl'})
            self.assertEqual(json.loads((base/'processing.json').read_text())['status'], 'complete')

    def test_local_only(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)/'work'
            video = Path(td)/'source/recording.mp4'
            video.parent.mkdir()
            video.write_bytes((transcribe.ROOT/'tests/fixtures/sample.mp4').read_bytes())
            command = [sys.executable, str(transcribe.ROOT/'tools/transcribe.py'), str(video), '--local-only']
            for _ in range(2):
                subprocess.run(command, check=True, stdin=subprocess.DEVNULL)
            self.assertEqual(list(work.iterdir()), [work/'local-only'])
            base = work/'local-only'
            self.assertTrue((base/'draft/transcript.md').is_file())
            lines = (base/'initial/transcript.jsonl').read_text().splitlines()
            self.assertTrue(lines)
            for line in lines:
                row = json.loads(line)
                self.assertEqual([c['model'] for c in row['candidates']], [transcribe.DIALOGUE]*2)
                self.assertEqual([c['condition'] for c in row['candidates']], ['raw','raw2'])
                self.assertEqual(row['text'], row['candidates'][0]['text'])
            self.assertEqual(subprocess.run(command+['--codex']).returncode, 2)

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
