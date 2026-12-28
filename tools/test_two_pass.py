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
import reader_double


class TwoPassTest(unittest.TestCase):
    def test_local_review_preserves_timing_and_speaker_boundaries(self):
        from local_review import review
        from quality import rows, write_draft
        with tempfile.TemporaryDirectory() as td:
            draft = Path(td)
            stage = draft/'stage'
            stage.mkdir()
            turns = [dict(start=i, end=i+1, speaker=name, text=text)
                     for i, (name, text) in enumerate([
                         ('甲','技'), ('甲','術'), ('乙','ご認識'), ('乙','はい。')])]
            write_draft(draft, turns)
            (draft/'speakers.json').write_text('{}')
            answers = [{'join':[3], 'break':[]}, {'join':[], 'break':[4]},
                       {'corrections':{'3':''}}, {'corrections':{'3':'誤認識'}}]
            with patch('builtins.input', side_effect=map(json.dumps, answers)), \
                    patch('local_reader.launch', reader_double.play), patch('local_reader.ready'):
                self.assertEqual(review(draft, stage), '甲が進捗を話した')
            self.assertEqual(rows(draft/'transcript.jsonl'), turns)
            turns[1]['join_previous'] = True
            turns[2]['text'] = '誤認識'
            self.assertEqual(rows(stage/'transcript.jsonl'), turns)
            for ext in ('md', 'srt'):
                self.assertIn('技術', (stage/f'transcript.{ext}').read_text())

    def test_review_across_pages(self):
        import io
        from local_review import review, pages
        from quality import rows, write_draft
        with tempfile.TemporaryDirectory() as td:
            draft = Path(td)
            stage = draft/'stage'
            stage.mkdir()
            turns = [dict(start=i, end=i+1, speaker=name, text=text)
                     for i, (name, text) in enumerate([
                         ('甲','そうですね。お'), ('乙','見'), ('乙','合いですね。')])]
            write_draft(draft, turns)
            (draft/'speakers.json').write_text('{}')
            answers = [{'join':[], 'break':[]} for _ in turns] + [
                {'corrections':{'2':'先回り'}}, {'corrections':{}},
                {'corrections':{'1':'そうですね。','2':'お見'}}]
            output = io.StringIO()
            with patch('local_review.pages', lambda items: pages(items, 1)), \
                    patch('sys.stdout', output), patch('builtins.input', side_effect=map(json.dumps, answers)), \
                    patch('local_reader.launch', reader_double.play), patch('local_reader.ready'):
                self.assertEqual(review(draft, stage), '甲が進捗を話した')
            self.assertIn('"check_boundary": true', output.getvalue())
            self.assertIn('LOCAL_READER_SUMMARY', output.getvalue())
            self.assertIn('お見合いですね。', (stage/'transcript.md').read_text())
            self.assertEqual([t['text'] for t in rows(stage/'transcript.jsonl')],
                             ['そうですね。','お見','合いですね。'])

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

    def test_audio_only_editions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audio = root/'source/recording.m4a'
            audio.parent.mkdir()
            subprocess.run(['ffmpeg','-v','error','-i',transcribe.ROOT/'tests/fixtures/sample.mp4',
                            '-vn',audio], check=True)
            command = [sys.executable, str(transcribe.ROOT/'tools/transcribe.py'), str(audio),
                       '--speaker-review']
            # Synthetic fixture replies exercise the protocol, not listening accuracy.
            for option, edition, answers in [
                ('--local-only', '簡易版', [{'join':[], 'break':[]}, {'corrections':{}}, {'issues':[]}]),
                ('--codex', '詳細版', [dict(done=True,listen=[1]),dict(heard=True,start=0.074),dict(done=True)])]:
                data = ''.join(json.dumps(a)+'\n' for a in [dict(done=True), *answers])
                result = subprocess.run(command+[option],input=data,capture_output=True,text=True,timeout=60,
                                        env=reader_double.environment(td))
                self.assertEqual(result.returncode, 0, result.stderr+result.stdout[-500:])
                self.assertIn('AUDIO_ONLY',result.stdout)
                self.assertEqual(json.loads((root/'output/metadata.json').read_text())['audio_reviewed'], edition == '詳細版')
                self.assertFalse((root/'output/screens').exists())
                if option == '--local-only':
                    from local_checklist import STEPS
                    checked = [line.removeprefix('LOCAL_CHECKLIST - [x] ')
                               for line in result.stdout.splitlines()
                               if line.startswith('LOCAL_CHECKLIST - [x] ')]
                    expected = [step + ('（該当なし）' if step == '画面共有の判定' else '') for step in STEPS[:-1]]
                    self.assertEqual(checked, [*expected, '出力先からの本文参照確認'])
                    self.assertEqual(json.loads((root/'output/metadata.json').read_text())['screen_share'], 'not_applicable')
                if option == '--codex':
                    packets = {line.split(' ',1)[0]:json.loads(line.split(' ',1)[1])
                               for line in result.stdout.splitlines()
                               if line.startswith('CODEX_MEDIA ')}
                    self.assertIsNone(packets['CODEX_MEDIA']['image'])

    def test_local_only(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)/'work'
            video = Path(td)/'source/recording.mp4'
            video.parent.mkdir()
            video.write_bytes((transcribe.ROOT/'tests/fixtures/sample.mp4').read_bytes())
            command = [sys.executable, str(transcribe.ROOT/'tools/transcribe.py'), str(video), '--local-only']
            for _ in range(2):
                result = subprocess.run(command, check=True, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, text=True)
                self.assertNotIn('draft', result.stdout)
                self.assertNotIn('確認項目あり', result.stdout)
            self.assertEqual(list(work.iterdir()), [work/'local-only'])
            base = work/'local-only'
            output = work.parent/'output'
            self.assertFalse(json.loads((output/'metadata.json').read_text())['audio_reviewed'])
            self.assertTrue((output/'transcript.md').is_file())
            lines = (base/'initial/transcript.jsonl').read_text().splitlines()
            self.assertTrue(lines)
            for line in lines:
                row = json.loads(line)
                self.assertEqual([c['model'] for c in row['candidates']], [transcribe.DIALOGUE])
                self.assertEqual([c['condition'] for c in row['candidates']], ['raw'])
                self.assertEqual(row['text'], row['candidates'][0]['text'])
            self.assertEqual(subprocess.run(command+['--codex']).returncode, 2)
            promote = [sys.executable, str(transcribe.ROOT/'tools/quality.py'),
                       str(base/'initial'), '--draft', str(base/'draft'), '--publish', str(output)]
            self.assertEqual(subprocess.run(promote).returncode, 2)
            self.assertFalse(json.loads((output/'metadata.json').read_text())['audio_reviewed'])

    def test_speaker_review_reuses_recognition(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root/'source/recording.mp4'
            video.parent.mkdir()
            video.write_bytes((transcribe.ROOT/'tests/fixtures/sample.mp4').read_bytes())
            command = [sys.executable, str(transcribe.ROOT/'tools/transcribe.py'), str(video),
                       '--local-only', '--speaker-review']
            output = root/'output'
            def run_review(*answers):
                data = ''.join(json.dumps(answer)+'\n' for answer in answers)
                return subprocess.run(command, input=data, capture_output=True, text=True,
                                      env=reader_double.environment(td))
            finish = [dict(done=True), {'join':[], 'break':[]}, dict(corrections={}),
                      dict(shared=[]), dict(issues=[])]
            first = run_review(*finish)
            self.assertEqual(first.returncode, 0, first.stderr)
            transcript = output/'transcript.md'
            self.assertIn('speaker_0', transcript.read_text())
            second = run_review(dict(voices={'speaker_0':'田中'}), *finish)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(second.stdout.count('SPEAKER_REVIEW'), 2)
            self.assertEqual((output/'summary.txt').read_text().strip(), '甲が進捗を話した')
            self.assertEqual(json.loads((output/'metadata.json').read_text())['screen_share'], 'none')
            self.assertNotEqual(run_review(*finish[:-1]).returncode, 0)
            self.assertIn('田中', transcript.read_text())
            self.assertNotIn('Loaded Haas', second.stderr)
            self.assertIn('田中', transcript.read_text())
            self.assertEqual(json.loads((output/'speakers.json').read_text()), {'田中':[]})
            interrupted = run_review(dict(voices={'speaker_0':'佐藤'}))
            self.assertNotEqual(interrupted.returncode, 0)
            self.assertIn('田中', transcript.read_text())

    def test_interrupted_review_cannot_publish_from_cli(self):
        with tempfile.TemporaryDirectory() as td:
            meeting = Path(td)
            video = meeting/'source/recording.mp4'
            video.parent.mkdir()
            video.write_bytes((transcribe.ROOT/'tests/fixtures/sample.mp4').read_bytes())
            command = [sys.executable, str(transcribe.ROOT/'tools/transcribe.py'), str(video)]
            subprocess.run(command + ['--local-only'], check=True)
            output = meeting/'output'
            def snapshot():
                return {p.name: p.read_bytes() for p in output.iterdir()}
            before = snapshot()
            result = subprocess.run(command + ['--codex'], input='', capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('CODEX_REACTIONS', result.stdout)
            self.assertEqual(snapshot(), before)
            work = meeting/'work'
            check = [sys.executable, str(transcribe.ROOT/'tools/quality.py'),
                     str(work/'initial'), '--draft', str(work/'draft')]
            subprocess.run(check, check=True)
            self.assertEqual(subprocess.run(check + ['--publish', str(output)]).returncode, 2)
            self.assertEqual(snapshot(), before)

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
