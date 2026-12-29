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
    def fill(self, hear, *replies, turns=turns):
        with patch.object(partial_listen_all, 'rows', return_value=WINDOWS), patch.object(partial_listen_all, 'restore_gaps', gaps), \
                patch.object(partial_listen_all, 'recording_tracks', return_value=SPANS), patch.object(partial_listen_all, 'hear', hear), \
                patch('builtins.input', side_effect=map(json.dumps, replies)), patch('sys.stdout', io.StringIO()) as shown:
            result = partial_listen_all.fill(Path('base'), turns())
        return [(t['start'], t['speaker'], t['text']) for t in result], shown.getvalue()

    def test_words_replace_the_marks_and_noise_disappears(self):
        two = [dict(start=5., end=6., speaker='乙', text='いいですか。'), dict(start=6., end=7., speaker='甲', text='どうぞ。')]
        said, shown = self.fill(
            lambda base, start, end: dict(text='音', start=start, end=end),
            {'lines': {'2': [], '4': two}},
            {'lines': {'2': [dict(start=1.5, end=2.5, speaker='甲', text='ええと')], '4': two, '5': []}})
        self.assertEqual(said, [(0., '甲', 'はい。'), (1.5, '甲', 'ええと'), (3., '甲', '次です。'),
                                (5., '乙', 'いいですか。'), (6., '甲', 'どうぞ。')])
        self.assertIn('再送してください', shown)
        item = json.loads(next(line for line in shown.splitlines() if line.startswith('{"line": 4')))
        self.assertEqual(item['voices'], [[5., 6., 'speaker_1'], [6., 7., '甲']])
        self.assertEqual(item['before'][-1], ['甲', '次です。'])

    def test_doubted_words_are_settled_the_same_way(self):
        waiting = [{'category': '本文・辞書', 'detail': '語を原音で確認する'}]
        voice = {'category': '話者', 'detail': '声を確認する'}
        def doubted():
            return [dict(turns()[0], notes=[*waiting, voice]), dict(turns()[1], notes=[voice])]
        part = dict(start=0., end=1., speaker='甲', text='ええ。')
        said, shown = self.fill(lambda base, start, end: dict(text='ええ', start=start, end=end),
                                {'lines': {'1': [part]}}, {'lines': {'1': [dict(part, notes=[voice])]}}, turns=doubted)
        self.assertEqual(said, [(0., '甲', 'ええ。'), (3., '甲', '次です。')])
        self.assertIn('聞き終えています', shown)

    def test_unheard_gap_is_dropped_but_the_mark_stays(self):
        def hear(base, start, end):
            if start < 8:
                raise RuntimeError('応答がありません')
            return dict(text='はい', start=start, end=end)
        said, _ = self.fill(hear, {'lines': {'2': None, '4': None, '5': None}}, {'lines': {'2': None, '4': None, '5': [
            dict(start=8., end=9., speaker='', text='はい')]}})
        self.assertEqual(said, [(0., '甲', 'はい。'), (3., '甲', '次です。'), (5., '', UNKNOWN_SOUND), (8., '', 'はい')])

    def test_nothing_changes_when_nothing_can_be_heard(self):
        def hear(base, start, end):
            raise RuntimeError('codex コマンドが見つかりません')
        with self.assertRaisesRegex(RuntimeError, '聞けませんでした'):
            self.fill(hear)


if __name__ == '__main__':
    unittest.main()
