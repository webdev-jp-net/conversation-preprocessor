"""判別不明音が言葉へ置き換わり、聞けないときは文字起こしが変わらないことを確認する。"""
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import partial_listen_all
from quality import UNKNOWN_SOUND

WINDOWS = [dict(id=0, start=0., end=4., text='はい。次です。'), dict(id=1, start=5., end=7., text=''),
           dict(id=2, start=8., end=9., text='')]
SPANS = [(0., 1., 'speaker_0'), (5., 6., 'speaker_1'), (6., 7., 'speaker_0')]


def turns():
    return [dict(segment=0, start=0., end=1., speaker='甲', voice='speaker_0', text='はい。', flags=[]),
            dict(segment=0, start=3., end=4., speaker='甲', voice='speaker_0', text='次です。', flags=[]),
            dict(segment=1, start=5., end=7., speaker='', text=UNKNOWN_SOUND, flags=[]),
            dict(segment=2, start=8., end=9., speaker='', text=UNKNOWN_SOUND, flags=[])]


def gaps(base, original, found):
    for start, end in ((1.5, 2.5), (4.0, 4.2)):
        found.append(dict(segment=0, start=start, end=end, speaker='', text=partial_listen_all.GAP, flags=['gap']))
    found.sort(key=lambda t: t['start'])


class PartialListenAllTest(unittest.TestCase):
    def fill(self, hear, *replies, turns=turns, known=(), seen=True):
        with patch.object(partial_listen_all, 'rows', return_value=WINDOWS), patch.object(partial_listen_all, 'restore_gaps', gaps), \
                patch.object(partial_listen_all, 'recording_tracks', return_value=SPANS), patch.object(partial_listen_all, 'hear', hear), \
                patch.object(partial_listen_all, 'heard_gaps', return_value=known), \
                patch.object(partial_listen_all, 'record'), patch('evidence.has_video', return_value=True), \
                patch('evidence.found', return_value=seen), \
                patch('builtins.input', side_effect=map(json.dumps, replies)), patch('sys.stdout', io.StringIO()) as shown:
            result, self.silent = partial_listen_all.fill(Path('base'), turns())
        return [(t['start'], t['speaker'], t['text']) for t in result], shown.getvalue()

    def test_words_replace_the_marks_and_noise_disappears_by_itself(self):
        def hear(base, start, end):
            return dict(text='カタン' if start == 8. else '音', sound='物音' if start == 8. else '言葉', start=start, end=end)
        two = [dict(start=5., end=6., speaker='乙', text='いいですか。'), dict(start=6., end=7., speaker='甲', text='どうぞ。')]
        said, shown = self.fill(hear, {'lines': {'2': [], '4': two}},
                                {'lines': {'2': [dict(start=1.5, end=2.5, speaker='甲', text='ええと')], '4': two}})
        self.assertEqual(said, [(0., '甲', 'はい。'), (1.5, '甲', 'ええと'), (3., '甲', '次です。'),
                                (5., '乙', 'いいですか。'), (6., '甲', 'どうぞ。')])
        self.assertIn('「音」と聞こえています', shown)
        self.assertNotIn('"line": 5', shown)
        item = json.loads(next(line for line in shown.splitlines() if line.startswith('{"line": 4')))
        self.assertEqual(item['voices'], [[5., 6., 'speaker_1'], [6., 7., '甲']])
        self.assertEqual(item['before'][-1], ['甲', '次です。'])

    def test_shortcuts_are_sent_back(self):
        only = lambda: [*turns()[:2], turns()[2]]
        hear = lambda base, start, end: dict(text='どうも', sound='言葉', start=start, end=end)
        good = [dict(start=5., end=7., speaker='', text='どうも。')]
        claim = [dict(good[0], notes=[{'category': '話者', 'detail': '原音確認済み。画面と声では決まらない'}])]
        guess = [dict(good[0], speaker='乙')]
        blank = [dict(start=5., end=6., speaker='', text='どうも。'), dict(start=6., end=7., speaker='', text='はい。')]
        replies = [{'lines': {'3': answer}} for answer in (None, [], claim, guess, blank, good)]
        said, shown = self.fill(hear, *replies, turns=only, known=[[1.5, 2.5]], seen=False)
        self.assertEqual(said[-1], (5., '', 'どうも。'))
        for reason in ('発言を指定してください', '取り除けません', '確認済みにできません', '画面を見てください', '甲と分かっています'):
            self.assertIn(reason, shown)

    def test_words_that_belong_to_the_neighbours_can_be_dropped(self):
        only = lambda: [*turns()[:2], turns()[2]]
        hear = lambda base, start, end: dict(text='次です', sound='言葉', start=start-1, end=end)
        said, _ = self.fill(hear, {'lines': {'3': []}}, turns=only, known=[[1.5, 2.5]])
        self.assertEqual(len(said), 2)

    def test_doubted_words_are_settled_the_same_way(self):
        waiting = [{'category': '本文・辞書', 'detail': '語を原音で確認する'}]
        voice = {'category': '話者', 'detail': '声を確認する'}
        def doubted():
            return [dict(turns()[0], notes=[*waiting, voice]), dict(turns()[1], notes=[voice])]
        part = dict(start=0., end=1., speaker='甲', text='ええ。')
        said, shown = self.fill(lambda base, start, end: dict(text='ええ', sound='言葉', start=start, end=end),
                                {'lines': {'1': [part]}}, {'lines': {'1': [dict(part, notes=[voice])]}}, turns=doubted, known=[[1.5, 2.5]])
        self.assertEqual(said, [(0., '甲', 'ええ。'), (3., '甲', '次です。')])
        self.assertIn('聞き終えています', shown)

    def test_gaps_are_found_without_any_unknown_sound(self):
        clean = lambda: turns()[:2]
        said, _ = self.fill(lambda base, start, end: dict(text='ええと', sound='言葉', start=start, end=end),
                            {'lines': {'2': [dict(start=1.5, end=2.5, speaker='甲', text='ええと')]}}, turns=clean)
        self.assertEqual((said[1], self.silent), ((1.5, '甲', 'ええと'), []))
        quiet = lambda base, start, end: dict(text='無音', sound='無音', start=start, end=end)
        said, shown = self.fill(quiet, turns=clean)
        self.assertEqual((len(said), self.silent, shown), (2, [[1.5, 2.5]], ''))
        said, shown = self.fill(quiet, turns=clean, known=[[1.5, 2.5]])
        self.assertEqual((len(said), shown), (2, ''))

    def test_unheard_gap_is_dropped_but_the_mark_stays(self):
        def hear(base, start, end):
            if start < 8:
                raise RuntimeError('応答がありません')
            return dict(text='はい', sound='言葉', start=start, end=end)
        said, _ = self.fill(hear, {'lines': {'2': None, '4': None, '5': None}}, {'lines': {'2': None, '4': None, '5': [
            dict(start=8., end=9., speaker='', text='はい')]}})
        self.assertEqual(said, [(0., '甲', 'はい。'), (3., '甲', '次です。'), (5., '', UNKNOWN_SOUND), (8., '', 'はい')])
        self.assertEqual(self.silent, [])

    def test_nothing_changes_when_nothing_can_be_heard(self):
        def hear(base, start, end):
            raise RuntimeError('codex コマンドが見つかりません')
        with self.assertRaisesRegex(RuntimeError, '聞けませんでした'):
            self.fill(hear)


if __name__ == '__main__':
    unittest.main()
