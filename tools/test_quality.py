"""Regression checks for the delivery gate, using only a disposable fixture."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from quality import check, gate, has_blockers, render
from transcribe import ROOT, save


class QualityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)/'initial'
        self.draft = Path(tmp.name)/'draft'
        self.ref = ROOT/'tests/fixtures/ref.txt'
        shutil.copytree(ROOT/'tests/results/baseline', self.base)
        processing = self.base/'processing.json'
        log = json.loads(processing.read_text())
        log['source'] = str(ROOT/'tests/fixtures/sample.mp4')
        save(processing, log)
        self.draft.mkdir()
        self.turns: list[dict] = [dict(segment=0, start=.674, end=5.822, speaker='Kyoko',
                           text=self.ref.read_text().strip())]
        save(self.draft/'speakers.json', {'Kyoko':[1.0]})
        self.write()

    def write(self):
        md, srt = render(self.turns)
        (self.draft/'transcript.jsonl').write_text(''.join(json.dumps(t)+'\n' for t in self.turns))
        (self.draft/'transcript.md').write_text(md)
        (self.draft/'transcript.srt').write_text(srt)

    def issues(self):
        return check(self.base,self.draft,self.ref)

    def test_audio_without_video_keeps_audio_checks(self):
        ev = self.base/'evidence'
        (ev/'00000/frame.png').unlink()
        self.assertIn('画面欠落', self.issues())
        save(ev/'source.json', dict(streams=[dict(codec_type='audio'),
             dict(codec_type='video', disposition=dict(attached_pic=1))]))
        self.assertNotIn('画面欠落', self.issues())
        self.turns[0]['end'] = 999
        self.write()
        self.assertIn('時刻逆転・重複・範囲外', self.issues())

    def test_empty_recognition_is_local_to_its_window(self):
        from quality import publish, rows
        path = self.base/'transcript.jsonl'
        first = rows(path)[0]
        empty: dict = dict(first, id=1, start=5.9, end=6.1, text='', candidates=[])
        with path.open('a') as out:
            out.write(json.dumps(empty)+'\n')
        log = json.loads((self.base/'processing.json').read_text())
        log['windows'].append([5.9,6.1])
        save(self.base/'processing.json', log)
        evidence = self.base/'evidence'
        shutil.copytree(evidence/'00000', evidence/'00001')
        save(evidence/'00001/review.json', empty)
        self.turns.append(dict(segment=0, start=5.822, end=5.85, speaker='', text='?'))
        self.turns.append(dict(segment=1, start=5.9, end=6.1, speaker='', text=''))
        self.write()
        for local in (True, False):
            self.assertEqual(gate(self.base,self.draft,self.ref,local_only=local),0)
        output = self.base.parent/'output'
        publish(self.base,self.draft,output,'簡易版')
        result = rows(output/'transcript.jsonl')
        self.assertEqual([t['text'] for t in result], [self.turns[0]['text']+'?', '［判別不明音］'])
        self.assertEqual((result[1]['start'],result[1]['end'],result[1]['speaker']), (5.9,6.1,''))
        for ext in ('md','srt'):
            text = (output/f'transcript.{ext}').read_text()
            self.assertEqual(text.count('［判別不明音］'),1)
            self.assertNotIn('話者未特定',text)
        self.assertFalse(has_blockers(check(self.base,output,self.ref)))
        publish(self.base,self.draft,output,'詳細版')
        self.assertNotIn('［判別不明音］', (output/'transcript.md').read_text())
        self.turns[0]['text'] = ''
        self.write()
        self.assertTrue(has_blockers(check(self.base,self.draft)))

    def test_recognized_segment_cannot_be_removed(self):
        self.turns.clear()
        self.write()
        self.assertIn('発話欠落・対応ずれ',check(self.base,self.draft))

    def test_replace_release_only_after_success(self):
        from review import publish

        work = self.base.parent/'work'
        work.mkdir()
        output = work.parent/'output'
        output.mkdir()
        (output/'transcript.md').write_text('前回')
        (output/'summary.txt').write_text('古い要約')
        args = (self.base, self.draft, work, '新しい要約', self.ref, self.draft)
        (self.draft/'transcript.md').write_text('不一致')
        self.assertEqual(publish(*args), 2)
        self.assertEqual((output/'transcript.md').read_text(), '前回')
        self.write()
        self.assertEqual(publish(*args), 0)
        self.assertEqual((output/'transcript.md').read_bytes(), (self.draft/'transcript.md').read_bytes())
        self.assertTrue(json.loads((output/'metadata.json').read_text())['audio_reviewed'])
        metadata = json.loads((output/'metadata.json').read_text())
        self.assertFalse(metadata['reactions_reviewed'])
        metadata['reactions_reviewed'] = True
        save(output/'metadata.json', metadata)
        self.assertEqual(publish(*args), 0)
        self.assertTrue(json.loads((output/'metadata.json').read_text())['reactions_reviewed'])
        self.assertEqual((output/'summary.txt').read_text().strip(), '新しい要約')
        self.assertEqual(check(self.base, output, self.ref), {})
        self.assertEqual(publish(*args), 0)
        self.assertEqual(list(output.glob('v*')), [])

    def test_failed_exchange_preserves_output(self):
        from quality import install_release
        from unittest.mock import patch

        output = self.base.parent/'output'
        output.mkdir()
        (output/'transcript.md').write_text('前回')
        with patch('quality.ctypes.CDLL', side_effect=OSError('交換失敗')):
            with self.assertRaises(OSError):
                install_release(self.draft, output)
        self.assertEqual((output/'transcript.md').read_text(), '前回')
        (output/'notes.txt').write_text('メモ')
        with self.assertRaises(ValueError):
            install_release(self.draft, output)
        self.assertEqual((output/'notes.txt').read_text(), 'メモ')

    def test_single_draft_survives_failed_update(self):
        from improve import improve
        from unittest.mock import patch

        work = self.base.parent/'work'
        work.mkdir()
        base = self.base.rename(work/'initial')
        draft = self.draft.rename(work/'draft')

        def resume():
            return improve(base, draft, draft, reuse=True, prepare_only=True)

        for _ in range(2):
            (draft/'transcript.md').write_text('更新前')
            self.assertEqual(resume(), 0)
            self.assertEqual((draft/'transcript.md').read_text(), render(self.turns)[0])
            self.assertEqual(set(work.iterdir()), {base, draft})
        (draft/'transcript.md').write_text('保持')
        with patch('quality.ctypes.CDLL', side_effect=OSError('交換失敗')):
            with self.assertRaises(OSError):
                resume()
        self.assertEqual((draft/'transcript.md').read_text(), '保持')
        self.assertEqual(set(work.iterdir()), {base, draft})

    def test_screen_release(self):
        from io import StringIO
        from unittest.mock import patch
        from review import finish

        work = self.base.parent/'work'
        work.mkdir()
        replies = [
            {'done': True},
            {'preview': [1, 2]},
            {'screens': {'1': [{'at': 1}, {'at': 2, 'cursor': [12, 18]}]}},
            {'done': True},
        ]
        with patch('sys.stdin', StringIO('\n'.join(map(json.dumps, replies)))):
            self.assertEqual(finish(self.base, self.draft, work, self.ref), 0)
        output = work.parent/'output'
        for at in (1000, 2000):
            name = f'screens/{at}.png'
            self.assertIn(name, (output/'transcript.md').read_text())
            self.assertTrue((output/name).is_file())
        self.assertEqual((output/'transcript.srt').read_bytes(), (self.draft/'transcript.srt').read_bytes())

    def test_reaction_scan_and_release(self):
        from io import StringIO
        from unittest.mock import patch
        from review import finish

        work = self.base.parent/'work'
        work.mkdir()
        candidate = dict(start=.2, end=.5, speaker='Kyoko', text='（笑）')
        overlap = dict(start=2., end=2.5, speaker='別の参加者', text='（驚き）', anchor=2.25)
        replies = [{'done': True}, {'done': True}]
        with patch('sys.stdin', StringIO('\n'.join(map(json.dumps, replies)))), \
                patch('reactions.inspect', side_effect=[[candidate, overlap], [candidate, overlap]]) as inspect:
            self.assertEqual(finish(self.base, self.draft, work, self.ref, scan_reactions=True), 0)
        self.assertEqual([call.args[6] for call in inspect.call_args_list], ['candidate', 'confirm'])
        output = work.parent/'output'
        data = [json.loads(line) for line in (output/'transcript.jsonl').read_text().splitlines()]
        self.assertEqual([t['text'] for t in data if t.get('reaction')], ['（笑）', '（驚き）'])
        self.assertEqual(check(self.base, output, self.ref), {})
        self.assertIn('別の参加者　（驚き）', (output/'transcript.srt').read_text())
        # A resumed scan reuses confirmed windows and does not duplicate the reactions.
        from reactions import collect, merge
        info = json.loads((self.base/'processing.json').read_text())
        with patch('reactions.inspect') as inspect:
            confirmed = collect(self.base, info, work, work, data, confirm=True)
            inspect.assert_not_called()
        anchors = json.loads((output/'speakers.json').read_text())
        merge(data, confirmed, anchors)
        self.assertEqual(len(data), 3)

    def test_reaction_images_use_sparse_scan_and_selected_spans(self):
        from io import StringIO
        from unittest.mock import patch
        from reactions import inspect
        folder = self.base.parent
        candidate = dict(start=.5, end=1, speaker='Kyoko', text='（笑）')
        replies = [dict(phase='candidate',start=0,preview=[[.5,1.5]]),
                   dict(phase='candidate',start=0,reactions=[candidate])]
        from uuid import uuid4
        import os
        thread = str(uuid4())
        directory = folder/'sessions/2026/12/26'
        directory.mkdir(parents=True)
        log = directory/f'rollout-{thread}.jsonl'
        metadata = {'id': thread, 'source': {'subagent': {'thread_spawn': {'parent_thread_id': 'parent'}}}}
        def record(model):
            log.write_text(json.dumps({'type':'session_meta','payload':metadata})+'\n'+
                           json.dumps({'type':'turn_context','payload':{'model':model}})+'\n')
        from image_review import worker_model
        record('gpt-6.3-astra')
        with self.assertRaises(ValueError):
            worker_model(folder/'sessions', thread, 'parent')
        record('gpt-6.1-terra')
        with self.assertRaises(ValueError):
            worker_model(folder/'sessions', thread, 'different-parent')

        class WorkerReplies(StringIO):
            def readline(self):
                (folder/'overview.receipt').write_text(thread)
                return super().readline()

        environment = patch.dict(os.environ, CODEX_HOME=str(folder), CODEX_THREAD_ID='parent')
        self.addCleanup(environment.stop)
        environment.start()
        with patch('reactions.playback', return_value=b'audio'), \
                patch('reactions.reaction_frames', return_value=[{'at': .5, 'path': 'image.jpg'}]) as frames, \
                patch('sys.stdin', WorkerReplies('\n'.join(map(json.dumps,replies)))):
            inspect(self.base, {'offset':0}, folder, [], 0, 6, 'candidate')
            self.assertEqual(frames.call_args_list[0].args[2:4], ([(0,6)],1))
            self.assertEqual(frames.call_args_list[1].args[2:4], ([(.5,1.5)],4))
            with patch('sys.stdin', StringIO(json.dumps(dict(phase='confirm',start=0,reactions=[candidate])))):
                inspect(self.base, {'offset':0}, folder, [], 0, 6, 'confirm', [candidate])
            self.assertEqual(frames.call_args.args[2:4], ([(0,2)],4))

    def test_screen_timing(self):
        self.turns[0]['screens'] = [{'at': .5}, {'at': 1}, {'at': 5.822}]
        md, _ = render(self.turns)
        self.assertIn('発言前の参考画面 00:00:00.500', md)
        self.assertIn('[00:00:01.000]', md)
        self.assertIn('発言後の参考画面 00:00:05.822', md)

    def test_screen_reference(self):
        original_srt = (self.draft/'transcript.srt').read_text()
        self.turns[0]['screens'] = [{'at': 1.25, 'cursor': [10, 20]}]
        (self.draft/'screens').mkdir()
        shutil.copyfile(ROOT/'tests/fixtures/slide.png', self.draft/'screens/1250.png')
        self.write()
        self.assertIn('](screens/1250.png)', (self.draft/'transcript.md').read_text())
        self.assertEqual(original_srt, (self.draft/'transcript.srt').read_text())
        self.assertFalse(has_blockers(self.issues()))
        self.turns[0]['screens'][0]['cursor'] = [99999, 20]
        self.write()
        with self.assertRaisesRegex(ValueError, '画面外'):
            self.issues()

    def test_clean(self):
        self.assertEqual(self.issues(),{})

    def test_no_release_on_first_pass(self):
        self.assertIn('原音照合前',check(self.base,self.base))

    def test_speaker(self):
        self.turns[0]['speaker']='別人'
        self.write()
        self.assertIn('話者未確認',self.issues())

    def test_missing_middle(self):
        self.turns[0]['text']='こんにちは。明日は晴れです。'
        self.write()
        self.assertNotIn('区間内の脱落候補',self.issues())
        self.assertIn('区間内の脱落候補',check(self.base,self.draft,self.ref,check_deletions=True))

    def test_gap(self):
        self.turns[0]['end']=3
        self.write()
        self.assertNotIn('発話検出の未収録',self.issues())
        self.assertIn('発話検出の未収録',check(self.base,self.draft,self.ref,check_gaps=True))

    def test_confirmed_silence_is_specific_to_recognition_and_interval(self):
        from quality import confirm_silence, unrecorded_spans
        log = json.loads((self.base/'processing.json').read_text())
        log['run_key'] = 'synthetic'
        save(self.base/'processing.json', log)
        self.turns[0]['end'] = 3
        self.write()
        gaps = unrecorded_spans(self.base, self.turns, log)
        self.assertTrue(gaps)
        with self.assertRaises(ValueError):
            confirm_silence(self.base, self.draft, [(0, 999)])
        confirm_silence(self.base, self.draft, gaps)
        self.assertNotIn('発話検出の未収録', check(self.base,self.draft,self.ref,check_gaps=True))
        self.turns[0]['end'] = 2
        self.write()
        self.assertIn('発話検出の未収録', check(self.base,self.draft,self.ref,check_gaps=True))
        self.turns[0]['end'] = 3
        self.write()
        log['run_key'] = 'changed'
        save(self.base/'processing.json', log)
        self.assertIn('発話検出の未収録', check(self.base,self.draft,self.ref,check_gaps=True))

    def test_verified_overlap(self):
        self.turns.append(dict(self.turns[0],speaker='B',text='はい。',start=3,end=3.5,overlap=True))
        save(self.draft/'speakers.json',{'Kyoko':[1.0],'B':[3.2]})
        self.write()
        self.assertNotIn('時刻逆転・重複・範囲外',self.issues())
        self.assertEqual((self.draft/'transcript.srt').read_text().count('-->'),1)
        self.assertIn('B　はい。',(self.draft/'transcript.srt').read_text())

    def test_overlap(self):
        self.turns.append(self.turns[0].copy())
        self.write()
        self.assertIn('時刻逆転・重複・範囲外',self.issues())

    def test_optional_dialogue(self):
        (self.base/'evidence/00000/raw-haas-ja-v1.0-dialogue.json').unlink()
        self.assertFalse(has_blockers(self.issues()))

    def test_missing_audio_condition(self):
        (self.base/'evidence/00000/clean-haas-ja-v1.0.json').unlink()
        self.assertIn('認識失敗',self.issues())

    def test_mismatch(self):
        (self.draft/'transcript.srt').write_text('古い字幕')
        self.assertIn('出力不一致',self.issues())

    def test_unknown(self):
        self.turns[0]['text']='［不明瞭］'
        self.write()
        self.assertIn('聞き直し',self.issues())

    def test_review_notes_allow_output(self):
        self.turns[0].update(speaker='',text='［音切れ］'+self.ref.read_text().strip())
        save(self.draft/'speakers.json',{})
        self.write()
        issues=check(self.base,self.draft)
        self.assertIn('話者未確認',issues)
        self.assertIn('聞き直し',issues)
        self.assertFalse(has_blockers({k:issues[k] for k in ['話者未確認','聞き直し']}))
        self.assertTrue(has_blockers({**issues,'出力不一致':['字幕']}))

    def test_corrupt(self):
        (self.draft/'transcript.jsonl').write_text('{')
        self.assertEqual(gate(self.base,self.draft,self.ref),2)


if __name__=='__main__':
    unittest.main()
