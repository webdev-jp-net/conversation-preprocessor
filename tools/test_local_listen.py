"""文字にできなかった声が、通読の前に言葉へ置き換わり、聞けないときは印が残ることを確認する。"""
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import local_listen
from quality import UNKNOWN_SOUND

WINDOWS = [dict(id=0, start=0., end=4., text='はい。次です。'), dict(id=1, start=5., end=7., text=''),
           dict(id=2, start=8., end=9., text='')]
SPANS = [(0., 1., 'speaker_0'), (5., 6., 'speaker_1'), (6., 7., 'speaker_0')]


def turns():
    return [dict(segment=0, start=0., end=1., speaker='甲', voice='speaker_0', text='はい。', flags=[]),
            dict(segment=0, start=3., end=4., speaker='甲', voice='speaker_0', text='次です。', flags=[]),
            dict(segment=1, start=5., end=7., speaker='speaker_1', voice='speaker_1', text='', flags=[]),
            dict(segment=2, start=8., end=9., speaker='', text='', flags=[])]


def gaps(base, original, found):
    for start, end in ((1.5, 2.5), (4.0, 4.2)):
        found.append(dict(segment=0, start=start, end=end, speaker='', text=local_listen.GAP, flags=['gap']))
    found.sort(key=lambda t: t['start'])


class LocalListenTest(unittest.TestCase):
    def fill(self, hear, *replies):
        with patch.object(local_listen, 'rows', return_value=WINDOWS), patch.object(local_listen, 'restore_gaps', gaps), \
                patch.object(local_listen, 'recording_tracks', return_value=SPANS), patch.object(local_listen, 'hear', hear), \
                patch('builtins.input', side_effect=map(json.dumps, replies)), patch('sys.stdout', io.StringIO()) as shown:
            result, needed = local_listen.fill(Path('base'), turns())
        self.assertTrue(needed)
        return [(t['start'], t['speaker'], t['text']) for t in result], shown.getvalue(), result

    def test_words_replace_the_marks_and_noise_disappears(self):
        two = [dict(start=5., end=6., speaker='乙', text='いいですか。'), dict(start=6., end=7., speaker='甲', text='どうぞ。')]
        said, shown, result = self.fill(
            lambda base, start, end: dict(text='音', start=start, end=end),
            {'lines': {'2': [], '4': two}},
            {'lines': {'2': [dict(start=1.5, end=2.5, speaker='甲', text='ええと')], '4': two, '5': []}})
        self.assertEqual(said, [(0., '甲', 'はい。'), (1.5, '甲', 'ええと'), (3., '甲', '次です。'),
                                (5., '乙', 'いいですか。'), (6., '甲', 'どうぞ。')])
        self.assertIn('再送してください', shown)
        self.assertEqual(result[3]['speaker_hint'], '乙')
        item = json.loads(next(line for line in shown.splitlines() if line.startswith('{"line": 4')))
        self.assertEqual(item['voices'], [[5., 6., 'speaker_1'], [6., 7., '甲']])
        self.assertEqual(item['before'][-1], ['甲', '次です。'])

    def test_unanswered_gap_is_dropped_but_unknown_sound_stays(self):
        def hear(base, start, end):
            if start < 5:
                raise RuntimeError('応答がありません')
            return dict(text='はい', start=start, end=end)
        said, _, _ = self.fill(hear, {'lines': {'2': None, '4': None, '5': []}}, {'lines': {'2': None, '4': [
            dict(start=5., end=7., speaker='', text='はい')], '5': []}})
        self.assertEqual(said, [(0., '甲', 'はい。'), (3., '甲', '次です。'), (5., '', 'はい')])

    def test_marks_remain_when_nothing_can_be_heard(self):
        def hear(base, start, end):
            raise RuntimeError('codex コマンドが見つかりません')
        said, shown, _ = self.fill(hear)
        self.assertEqual(said, [(0., '甲', 'はい。'), (3., '甲', '次です。'), (5., '', UNKNOWN_SOUND), (8., '', UNKNOWN_SOUND)])
        self.assertIn('印を残して続けます', shown)


if __name__ == '__main__':
    unittest.main()
