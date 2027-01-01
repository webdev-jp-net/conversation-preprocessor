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
        publish(self.base,self.draft,output)
        result = rows(output/'transcript.jsonl')
        self.assertEqual([t['text'] for t in result], [self.turns[0]['text']+'?', '［判別不明音］'])
        self.assertEqual((result[1]['start'],result[1]['end'],result[1]['speaker']), (5.9,6.1,''))
        for ext in ('md','srt'):
            text = (output/f'transcript.{ext}').read_text()
            self.assertEqual(text.count('［判別不明音］'),1)
            self.assertNotIn('話者未特定',text)
        self.assertFalse(has_blockers(check(self.base,output,self.ref)))
        self.turns[0]['text'] = ''
        self.write()
        self.assertTrue(has_blockers(check(self.base,self.draft)))

    def test_recognized_segment_cannot_be_removed(self):
        self.turns.clear()
        self.write()
        self.assertIn('発話欠落・対応ずれ',check(self.base,self.draft))

    def test_audio_review_is_finished_only_when_no_doubt_remains(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from audio_review import review
        output = self.base.parent/'output'
        info = json.loads((self.base/'processing.json').read_text())
        info.pop('cer')  # 通常の録画は正解文との比較を持たない
        save(self.base/'processing.json', info)
        doubts = (dict(notes=[{'category': '本文・辞書', 'detail': '語を原音で確認する'}]),
                  dict(notes=[{'category': '話者', 'detail': '声を確認する'}]),
                  dict(flags=['話者照合待ち']), dict(speaker=''),
                  dict(speaker='', notes=[{'category': '本文・辞書', 'detail': '原音確認済み。聞き取った言葉を記載'}]))
        settled = dict(speaker='', notes=[{'category': '話者', 'detail': '原音確認済み。画面と声では決まらない'}])
        original = dict(self.turns[0])
        for change, code in (*((doubt, 2) for doubt in doubts), (settled, 0), ({}, 0)):
            with self.subTest(change=change):
                self.turns[0] = dict(original, **change)
                self.write()
                shutil.rmtree(output, ignore_errors=True)
                shutil.copytree(self.draft, output)
                save(output/'metadata.json', dict(initial='initial', audio_reviewed=False, reactions_reviewed=True))
                save(output/'speakers.json', {'Kyoko': [1.0]} if self.turns[0]['speaker'] else {})
                with redirect_stdout(StringIO()) as shown, patch('audio_review.recording_tracks', return_value=[(1., 2., 'speaker_0')]):
                    self.assertEqual(review(self.base.parent), code)
                self.assertEqual('残り1件' in shown.getvalue(), code == 2)
                self.assertEqual(json.loads((output/'metadata.json').read_text()),
                                 dict(initial='initial', audio_reviewed=code == 0, reactions_reviewed=True))

    def test_audio_review_does_not_start_with_unknown_sounds(self):
        from audio_review import review
        output = self.base.parent/'output'
        self.turns.append(dict(segment=0, start=5.85, end=5.9, speaker='', text='［判別不明音］'))
        self.write()
        shutil.copytree(self.draft, output)
        save(output/'metadata.json', dict(initial='initial'))
        with self.assertRaisesRegex(ValueError, '1件あります'):
            review(self.base.parent)

    def test_added_words_block_the_next_steps_until_read_through(self):
        from unittest.mock import patch
        import partial_listen_all
        from audio_review import review
        output = self.base.parent/'output'
        shutil.copytree(self.draft, output)
        save(output/'metadata.json', dict(initial='initial'))
        more = dict(self.turns[0], start=5.85, end=5.9, text='はい。')
        with patch.object(partial_listen_all, 'fill', return_value=([*self.turns, more], [])), \
                patch.object(partial_listen_all, 'mark_gaps', return_value=([], [1])):
            partial_listen_all.edit(output, self.base, [], [], self.base/'dictionary.tsv')
        self.assertTrue(json.loads((output/'metadata.json').read_text())['read_through_pending'])
        with self.assertRaisesRegex(ValueError, '通読が済んでいません'):
            review(self.base.parent)
        with patch.object(partial_listen_all, 'mark_gaps', return_value=([], [])):
            with self.assertRaisesRegex(ValueError, '通読が済んでいません'):
                partial_listen_all.edit(output, self.base, [], [], self.base/'dictionary.tsv')

    def test_an_unknown_sound_shows_whose_voice_it_is(self):
        from quality import render
        sound = dict(start=1., end=2., text='［判別不明音］', flags=[], join_previous=True)
        before = dict(start=0., end=1., speaker='甲', text='はい。', flags=[])
        shown = lambda **who: render([before, dict(sound, **who)])
        self.assertIn('　甲**  \n［判別不明音］', shown(speaker='甲')[0])
        self.assertIn('甲→乙　［判別不明音］', shown(speaker='', speakers=['甲', '乙'])[1])
        self.assertIn('**00:00:01**', shown(speaker='')[0])

    def test_only_the_tools_replace_a_transcript(self):
        from unittest.mock import patch
        import quality
        dest = self.base.parent/'output'
        (self.base.parent/'work/local-only').mkdir(parents=True)
        shutil.copytree(self.draft, dest)
        for name in (None, '/tmp/fix.py'):
            with patch.object(quality.sys.modules['__main__'], '__file__', name), self.assertRaisesRegex(RuntimeError, 'その場で書いた'):
                quality.install_release(self.draft, dest)
        self.assertFalse(quality.rewritten(dest))
        with patch.object(quality, 'install_tree'):
            quality.install_release(self.draft, dest)
        self.assertFalse(quality.rewritten(dest))
        with (dest/'transcript.jsonl').open('a') as out:
            out.write('\n')
        self.assertTrue(quality.rewritten(dest))

    def test_release_has_one_line_per_speech(self):
        import quality
        dest = self.base.parent/'output'
        base = dict(flags=[], speaker='甲')
        turns = [dict(base, segment=0, start=0., end=1., text='ケ'),
                 dict(text='（笑）', start=.5, end=.9, speaker='乙', emote=['笑'], flags=[]),
                 dict(base, segment=0, start=1., end=2., text='ー', join_previous=True),
                 dict(base, segment=1, start=2., end=3., text='ブル。', join_previous=True)]
        quality.write_draft(self.draft, turns)
        before = (self.draft/'transcript.md').read_text()
        with self.assertRaisesRegex(ValueError, '一致しません'):
            quality.one_line_per_speech(turns, before)
        quality.install_release(self.draft, dest)
        released = quality.rows(dest/'transcript.jsonl')
        self.assertEqual([t['text'] for t in released], ['ケーブル。', '（笑）'])
        self.assertEqual((released[0]['end'], released[0]['segments']), (3., [0, 0, 1]))
        self.assertEqual((dest/'transcript.md').read_text(), before)
        quality.one_line_per_speech(released, before)

    def test_mismatched_release_is_refused(self):
        import quality
        dest = self.base.parent/'output'
        shutil.copytree(self.draft, dest)
        before = (dest/'transcript.jsonl').read_bytes()
        with (self.draft/'transcript.md').open('a') as out:
            out.write('\n**00:00:09　甲**  \n本文だけにある発言。\n')
        with self.assertRaisesRegex(ValueError, '一致しません'):
            quality.install_release(self.draft, dest)
        self.assertEqual((dest/'transcript.jsonl').read_bytes(), before)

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
            improve(base, draft, draft, reuse=True)

        for _ in range(2):
            (draft/'transcript.md').write_text('更新前')
            resume()
            self.assertEqual((draft/'transcript.md').read_text(), render(self.turns)[0])
            self.assertEqual(set(work.iterdir()), {base, draft})
        (draft/'transcript.md').write_text('保持')
        with patch('quality.ctypes.CDLL', side_effect=OSError('交換失敗')):
            with self.assertRaises(OSError):
                resume()
        self.assertEqual((draft/'transcript.md').read_text(), '保持')
        self.assertEqual(set(work.iterdir()), {base, draft})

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
