"""確かめていない判断が、記録との照合で差し戻されることを確認する。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evidence
from quality import UNKNOWN_SOUND

SPANS = [(0., 1., 'speaker_0'), (2., 3., 'speaker_0'), (4., 5., 'speaker_1'), (6., 7., 'speaker_1'), (8., 9., 'speaker_2')]


def turn(start, speaker='', text='はい。', **more):
    return dict(start=start, end=start+1, speaker=speaker, text=text, flags=[], **more)


def note(category, detail='原音で確認する'):
    return dict(category=category, detail=detail)


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.turns = [turn(0., '甲', voice='speaker_0'), turn(2., '甲', voice='speaker_0'), turn(4., '乙', voice='speaker_1'),
                      turn(6., '乙', voice='speaker_1'), turn(8., text=UNKNOWN_SOUND)]
        for name, value in (('recording_tracks', SPANS), ('has_video', True)):
            patcher = patch.object(evidence, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self, line, *parts):
        evidence.check_parts(self.base, self.turns, line, list(parts))

    def refused(self, reason, line, *parts):
        with self.assertRaisesRegex(ValueError, reason):
            self.check(line, *parts)

    def did(self, kind, line, **detail):
        evidence.record(self.base, kind, self.turns[line-1]['start'], self.turns[line-1]['end'], **detail)

    def test_an_unknown_sound_must_have_been_heard(self):
        self.refused('聞いた記録がありません', 5)
        self.did('heard', 5, sound='物音')
        self.check(5)

    def test_heard_words_cannot_be_dropped(self):
        self.did('heard', 5, sound='言葉')
        self.refused('取り除けません', 5)

    def test_a_name_the_voice_does_not_support_needs_a_look(self):
        self.did('heard', 5, sound='言葉')
        part = turn(8., '甲')
        self.refused('画面を見てください', 5, part)
        self.did('seen', 1)
        self.refused('画面を見てください', 5, part)
        self.did('seen', 5)
        self.check(5, part)

    def test_giving_up_on_a_speaker_needs_a_look(self):
        self.did('heard', 5, sound='言葉')
        part = turn(8., notes=[note('話者', '原音確認済み。画面と声では決まらない')])
        self.refused('画面を見てください', 5, part)
        self.did('seen', 5)
        self.check(5, part)

    def test_a_known_voice_cannot_be_left_blank_and_needs_nothing_more(self):
        self.turns[1].update(speaker='', flags=['話者照合待ち'])
        self.turns.append(turn(10., '甲', voice='speaker_0'))
        self.did('seen', 2)
        self.refused('甲と分かっています', 2, turn(2.))
        self.check(2, turn(2., '甲'))

    def test_a_doubt_cannot_be_closed_without_hearing(self):
        self.turns[0]['notes'] = [note('本文・辞書')]
        self.refused('聞いた記録がありません', 1, turn(0., '甲', notes=[]))
        self.refused('聞いた記録がありません', 1, turn(0., '甲', notes=[note('本文・辞書', '原音確認済み。以後は文脈で判断する')]))
        self.did('heard', 1, sound='言葉')
        self.check(1, turn(0., '甲', notes=[]))


if __name__ == '__main__':
    unittest.main()
