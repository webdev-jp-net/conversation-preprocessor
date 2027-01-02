"""セリフの追加と区切り直しを、本物の機械検査に通して確認する。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from add_line import add
from fix_line import fix
from line_edit import LOG
from quality import UNKNOWN_SOUND, check, rows, write_draft
from split_line import split
from transcribe import ROOT, save

A = '今日は東京駅で会議をします。明日は晴れです。'


class LineEditTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.recording = Path(temp.name).resolve()
        self.base = self.recording/'work/local-only/initial'
        shutil.copytree(ROOT/'tests/results/baseline', self.base)
        log = json.loads((self.base/'processing.json').read_text())
        log.pop('cer')
        save(self.base/'processing.json', dict(log, source=str(ROOT/'tests/fixtures/sample.mp4')))
        self.output = self.recording/'output'
        self.output.mkdir()
        save(self.output/'metadata.json', dict(initial='work/local-only/initial'))
        self.write([dict(segment=0, start=.674, end=1.5, speaker='甲', text='こんにちは。', flags=[]),
                    dict(segment=0, start=1.5, end=5.5, speaker='乙', text=A, flags=[])])
        quiet = patch('builtins.print')
        quiet.start()
        self.addCleanup(quiet.stop)

    def write(self, turns):
        write_draft(self.output, turns)
        save(self.output/'speakers.json', {t['speaker']: [t['end']-.01] for t in turns if t['speaker']})

    def read(self):
        return rows(self.output/'transcript.jsonl')

    def texts(self):
        return [(t['speaker'], t['text']) for t in self.read()]

    def test_replies_enter_one_long_speech_without_touching_it(self):
        before = self.read()
        self.assertEqual(add(self.recording, 2, 2.3, '甲', 'うん。', '問いかけに答えている'), 0)
        self.assertEqual(add(self.recording, 4, 4.3, '丙', 'はい。', '問いかけに答えている'), 0)
        after = self.read()
        self.assertEqual([after[0], after[1]], before)
        self.assertEqual([(t['text'], t['segment'], t['overlap']) for t in after[2:]],
                         [('うん。', None, True), ('はい。', None, True)])
        self.assertIn('うん。', (self.output/'transcript.srt').read_text())
        self.assertEqual([e['after'] for e in rows(self.recording/LOG)], ['うん。', 'はい。'])

    def test_a_reply_outside_every_window_or_over_the_next_start(self):
        self.assertEqual(add(self.recording, 6.2, 6.4, '甲', 'はい。', '返事が抜けている'), 0)
        self.assertEqual(add(self.recording, 1.4, 1.7, '丙', '（笑）', '笑っている'), 0)
        self.assertEqual(add(self.recording, 1.45, 1.8, '丙', 'どうも。', '挨拶が抜けている'), 0)
        turn = next(t for t in self.read() if t['speaker'] == '乙')
        self.assertTrue(turn['overlap'])
        self.assertNotIn('segment', next(t for t in self.read() if t['text'] == '（笑）'))

    def test_broken_additions_are_refused(self):
        before = self.read()
        for args in ((2, 2.3, '乙', 'うん。', '理由'), (2, 2, '甲', 'うん。', '理由'), (2, 2.3, '', 'うん。', '理由'),
                     (2, 2.3, '不明', 'うん。', '理由'), (2, 2.3, '甲', '。', '理由'), (2, 2.3, '甲', 'うん。', ' ')):
            with self.subTest(args=args), self.assertRaises(ValueError):
                add(self.recording, *args)
        self.assertEqual(add(self.recording, 6, 99, '甲', 'うん。', '理由'), 2)
        self.assertEqual(self.read(), before)
        self.assertFalse((self.recording/LOG).exists())

    def test_overlap_with_oneself_and_a_lost_segment_still_stop_the_output(self):
        turns = self.read()
        turns += [dict(segment=0, start=2., end=2.3, speaker='甲', text='うん。', flags=[], overlap=True),
                  dict(segment=0, start=4., end=4.3, speaker='乙', text='はい。', flags=[], overlap=True)]
        self.write(turns)
        self.assertEqual(check(self.base, self.output)['時刻逆転・重複・範囲外'], [4])
        turns[3]['speaker'] = '丙'
        del turns[3]['segment']
        self.write(turns)
        issues = check(self.base, self.output)
        self.assertNotIn('時刻逆転・重複・範囲外', issues)
        self.assertEqual(issues['存在しない区間'], [4])

    def test_split_keeps_what_belongs_to_each_part(self):
        turns = self.read()
        words = dict(category='本文・辞書', detail='天気を確かめる', excerpt='晴れ')
        turns[1].update(notes=[words, dict(category='区切り', detail='2人の声')], voice='speaker_1', emote=['笑'])
        self.write(turns)
        parts = [dict(text='今日は東京駅で会議をします。'), dict(text='明日は晴れです。', speaker='甲')]
        self.assertEqual(split(self.recording, [2], parts, '話者が替わっている'), 0)
        first, second = self.read()[1:]
        self.assertEqual((first['speaker'], first['voice'], first['emote'], first['start']), ('乙', 'speaker_1', ['笑'], 1.5))
        self.assertEqual((second['speaker'], second['notes'], second['end']), ('甲', [words], 5.5))
        self.assertFalse({'voice', 'emote'} & second.keys())
        self.assertNotIn('notes', first)
        self.assertEqual(first['end'], second['start'])
        self.assertEqual((first['segments'], second['segments']), ([0], [0]))
        self.assertEqual(rows(self.recording/LOG)[0]['estimated'], [False, True])

    def test_the_boundary_moves_and_split_lines_come_back_together(self):
        whole = self.read()[1]
        self.assertEqual(split(self.recording, [2], [dict(text='今日は東京駅で会議をします。明'), dict(text='日は晴れです。', start=4)], '試す'), 0)
        self.assertEqual(add(self.recording, 2, 2.3, '甲', 'うん。', '返事が抜けている'), 0)
        self.assertEqual(split(self.recording, [2, 4], [dict(text='今日は東京駅で会議をします。'), dict(text='明日は晴れです。', start=3.5)], '試す'), 0)
        self.assertEqual([(t['start'], t['end'], t['text']) for t in self.read() if t['speaker'] == '乙'],
                         [(1.5, 3.5, '今日は東京駅で会議をします。'), (3.5, 5.5, '明日は晴れです。')])
        self.assertEqual(split(self.recording, [2, 4], [dict(text=A)], 'まとめる'), 0)
        self.assertEqual(self.texts(), [('甲', 'こんにちは。'), ('乙', A), ('甲', 'うん。')])
        self.assertEqual((self.read()[1]['start'], self.read()[1]['end']), (whole['start'], whole['end']))

    def test_splitting_does_not_change_words(self):
        before = self.read()
        for lines, parts in (([2], [dict(text='今日は東京駅で会議をします。'), dict(text='明日は雨です。')]),
                             ([2], [dict(text=A)]), ([9], [dict(text=A)]), ([2, 1], [dict(text=A)]), ([2], []),
                             ([2], [dict(text='今日は'), dict(text='東京駅で会議をします。明日は晴れです。', start=9)])):
            with self.subTest(parts=parts), self.assertRaises(ValueError):
                split(self.recording, lines, parts, '試す')
        self.assertEqual(self.read(), before)
        self.write([*before, dict(segment=0, start=5.5, end=5.8, speaker='', text=UNKNOWN_SOUND, flags=[])])
        with self.assertRaises(ValueError):
            split(self.recording, [3], [dict(text='あ'), dict(text='い')], '試す')

    def test_numbers_units_and_reactions_are_words(self):
        text = '費用は3.5倍で50%です。次に-5度です（笑）。'
        self.write([dict(segment=0, start=.674, end=5.5, speaker='甲', text=text, flags=[])])
        for first, second in (('費用は35倍で50%です。', '次に-5度です（笑）。'), ('費用は3.5倍で50です。', '次に-5度です（笑）。'),
                              ('費用は3.5倍で50%です。', '次に5度です（笑）。'), ('費用は3.5倍で50%です。', '次に-5度です笑。'),
                              ('費用は3.5倍で50%です。次に-5度です（笑', '）。')):
            with self.subTest(first=first, second=second), self.assertRaises(ValueError):
                split(self.recording, [1], [dict(text=first), dict(text=second)], '試す')
        self.assertEqual(split(self.recording, [1], [dict(text='費用は3.5倍で50%です'), dict(text='次に-5度です（笑）')], '試す'), 0)
        first, second = self.read()
        self.assertNotIn('emote', first)
        self.assertEqual(second['emote'], ['笑'])

    def test_speakers_are_never_swapped_silently(self):
        self.write([dict(segment=0, start=.674, end=3, speaker='甲', text='はい明日は晴れなので', flags=[]),
                    dict(segment=0, start=3, end=5.5, speaker='乙', text='そう。', flags=[])])
        with self.assertRaisesRegex(ValueError, 'speaker'):
            split(self.recording, [1, 2], [dict(text='はい明日は晴れなのでそう。')], '試す')
        self.assertEqual(split(self.recording, [1, 2], [dict(text='はい。'), dict(text='明日は晴れなのでそう。')], '試す'), 0)
        self.assertEqual(self.texts(), [('甲', 'はい。'), ('乙', '明日は晴れなのでそう。')])
        self.assertEqual(split(self.recording, [2], [dict(text='明日は晴れなのでそう。', speaker='丙')], '話者を直す'), 0)
        self.assertEqual(self.texts()[1], ('丙', '明日は晴れなのでそう。'))

    def test_merging_keeps_marks_and_the_longest_end(self):
        self.write([dict(segment=0, start=1.5, end=5.5, speaker='乙', text='明日は晴れですから。', flags=[], emote=['思案']),
                    dict(segment=0, start=2, end=2.4, speaker='甲', text='はい。', flags=['話者照合待ち'], emote=['難色'],
                         alternatives=['ええ'], overlap=True)])
        moved = [dict(text='明日は晴れです。'), dict(text='から。はい。')]
        self.assertEqual(split(self.recording, [1, 2], [dict(text='明日は晴れですから。はい。', speaker='乙')], '試す'), 0)
        turn, = self.read()
        self.assertEqual((turn['start'], turn['end'], turn['emote'], turn['alternatives']), (1.5, 5.5, ['思案', '難色'], ['ええ']))
        self.assertEqual(split(self.recording, [1], moved, '試す'), 0)
        self.assertEqual(self.read()[-1]['end'], 5.5)

    def test_order_and_own_overlap(self):
        self.write([dict(segment=0, start=.674, end=5.5, speaker='甲', text='今日は会議です。', flags=[]),
                    dict(segment=0, start=.674, end=4, speaker='乙', text='うん。', flags=[], overlap=True)])
        with self.assertRaisesRegex(ValueError, '重なります'):
            split(self.recording, [1], [dict(text='今日は'), dict(text='会議です。', speaker='乙')], '試す')
        self.assertEqual(split(self.recording, [1], [dict(text='今日は'), dict(text='会議です。')], '試す'), 0)
        self.assertEqual([t['text'] for t in self.read()], ['今日は', 'うん。', '会議です。'])

    def test_reaction_inside_own_speech_and_restoring_under_a_reply(self):
        self.assertEqual(add(self.recording, 2, 2.3, '乙', '（笑）', '笑っている'), 0)
        self.assertEqual(fix(self.recording, 2, A, '試す', remove=True), 0)
        self.assertEqual(add(self.recording, 3, 3.3, '甲', 'うん。', '返事'), 0)
        at = next(i for i, e in enumerate(rows(self.recording/LOG), 1) if e.get('deleted'))
        self.assertEqual(fix(self.recording, at, A, '試す', restore=True), 0)
        self.assertEqual([t['text'] for t in self.read()], ['こんにちは。', A, '（笑）', 'うん。'])


if __name__ == '__main__':
    unittest.main()
