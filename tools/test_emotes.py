"""emote が任意の項目として、検査と書き出しで正しく扱われることを確かめる。"""
import unittest

from reactions import mark_emotes
import test_quality
from transcribe import spoken


class EmotesTest(unittest.TestCase):
    setUp = test_quality.QualityTest.setUp
    write = test_quality.QualityTest.write
    issues = test_quality.QualityTest.issues

    def test_emote_is_optional_and_limited_to_known_values(self):
        before = self.issues()
        self.assertNotIn('emoteの値不正', before)
        for emote in (['笑'], ['爆笑'], ['驚き'], ['難色', '笑'], ['思案', '驚き', '笑']):
            self.turns[0]['emote'] = emote
            self.write()
            self.assertEqual(self.issues(), before)
        for emote in (None, '', '笑', [], ['smile'], ['（笑）'], ['笑', '笑'], [['笑']], ['笑', '爆笑'], ['爆笑', '難色', '笑']):
            self.turns[0]['emote'] = emote
            self.write()
            self.assertIn('emoteの値不正', self.issues())

    def test_isolated_reaction_must_agree_with_its_emote(self):
        self.turns.append(dict(start=1, end=1.5, speaker='Kyoko', text='（笑）', emote=['笑'], flags=[]))
        self.write()
        self.assertNotIn('emoteの値不正', self.issues())
        self.assertNotIn('存在しない区間', self.issues())
        self.assertFalse(spoken(self.turns[1]))
        self.turns[1]['emote'] = ['笑', '難色']
        self.write()
        self.assertIn('emoteの値不正', self.issues())

    def test_written_reactions_are_marked_and_heard_ones_are_kept(self):
        turns = [dict(text='（爆笑）'), dict(text='例文の前半（笑）例文の後半。', segment=1),
                 dict(text='いいですね。', segment=2), dict(text='え、（笑）', segment=3, emote=['驚き']), dict(text='（思案）', segment=4),
                 dict(text='え、（驚き）はい。（笑）', segment=5)]
        mark_emotes(turns)
        self.assertEqual([t.get('emote') for t in turns], [['爆笑'], ['笑'], None, ['驚き'], None, ['驚き', '笑']])
        self.assertNotIn('emote', turns[2])

    def test_a_big_laugh_replaces_a_laugh(self):
        turns = [dict(text='え、（笑）はい。（爆笑）', segment=1), dict(text='はい。（笑）', segment=2, emote=['笑', '驚き', '爆笑']),
                 dict(text='はい。', segment=3, emote=['難色', '笑'])]
        mark_emotes(turns)
        self.assertEqual([t['emote'] for t in turns], [['爆笑'], ['驚き', '爆笑'], ['難色', '笑']])


if __name__ == '__main__':
    unittest.main()
