"""判別不明音が言葉へ置き換わり、聞けないときは文字起こしが変わらないことを確認する。"""
import io
import json
import tempfile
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
                patch.object(partial_listen_all, 'earlier', return_value=[]), patch('evidence.has_video', return_value=True), \
                patch('evidence.found', return_value=seen), \
                patch('builtins.input', side_effect=map(json.dumps, replies)), patch('sys.stdout', io.StringIO()) as shown:
            result, self.silent = partial_listen_all.fill(Path('base'), turns())
            self.result = result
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
        self.assertIn('聞こえた音は「音」', self.result[3]['notes'][0]['detail'])
        self.assertNotIn('notes', self.result[4])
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
        unseen = [dict(blank[0], speaker='丙'), dict(blank[1], speaker='甲')]
        replies = [{'lines': {'3': answer}} for answer in (None, [], claim, guess, unseen, blank, good)]
        said, shown = self.fill(hear, *replies, turns=only, known=[[1.5, 2.5]], seen=False)
        self.assertEqual(said[-1], (5., '', 'どうも。'))
        for reason in ('発言を指定してください', '取り除けません', 'プログラムが付ける印', '画面を見てください', '甲だけの声です'):
            self.assertIn(reason, shown)

    def test_words_that_belong_to_the_neighbours_can_be_dropped(self):
        only = lambda: [*turns()[:2], turns()[2]]
        hear = lambda base, start, end: dict(text='次です', sound='言葉', start=start-1, end=end)
        said, _ = self.fill(hear, {'lines': {'3': []}}, turns=only, known=[[1.5, 2.5]])
        self.assertEqual(len(said), 2)

    def test_a_voice_left_without_words_is_heard_once_more(self):
        only = lambda: [*turns()[:2], turns()[2]]
        asked = []
        def hear(base, start, end):
            asked.append((start, end))
            return dict(text='どうぞ' if start == 6. else 'いいですか', sound='言葉', start=start, end=end)
        first = dict(start=5., end=6., speaker='', text='いいですか。')
        answer = lambda text: {'lines': {'3': [first, dict(start=6., end=7., speaker='甲', text=text)]}}
        said, shown = self.fill(hear, answer(None), answer(None), answer('どうぞ。'), turns=only, known=[[1.5, 2.5]])
        self.assertEqual(said[-1], (6., '甲', 'どうぞ。'))
        self.assertEqual(asked[:2], [(5., 7.), (6., 7.)])
        self.assertIn('"more": [{"start": 6.0, "end": 7.0, "text": "どうぞ"}]', shown)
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


VOICE = {'category': '話者', 'detail': '声を確認する'}


def doubted(start, text, *more):
    return dict(segment=0, start=start, end=start+1, speaker='甲', voice='speaker_0', text=text, flags=[],
                notes=[{'category': '本文・辞書', 'detail': '語を原音で確認する'}, *more])


def reading(text, word, *others):
    return dict(text=text, choices=[dict(word=word, others=list(others))])


class SettleTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        (self.base/'processing.json').write_text(json.dumps(dict(duration=60)))
        self.asked = []

    def settle(self, turns, sounds, *replies, terms=()):
        test = self

        class Server:
            def complete_turn(self, thread, wav, instruction):
                return test.reply(sounds)

            def close(self):
                pass
        shown = io.StringIO()
        with patch.object(partial_listen_all, 'recording_tracks', return_value=[]), \
                patch('partial_listen.AppServer', Server), patch('partial_listen.start_thread', return_value='t'), \
                patch('partial_listen.playback', lambda base, spans: self.asked.append(spans[0]) or b''), \
                patch('builtins.input', side_effect=map(json.dumps, replies)), patch('sys.stdout', shown):
            how = [how for _, _, how in partial_listen_all.settle(self.base, turns, set(terms))]
        return how, shown.getvalue()

    def reply(self, sounds):
        sound = sounds.pop(0)
        if isinstance(sound, Exception):
            raise sound
        return dict(whole=sound, text=sound, sound='言葉')

    def test_one_candidate_is_settled_without_hearing(self):
        turns = [doubted(0., '赤い箱です。', VOICE)]
        how, shown = self.settle(turns, [], {'lines': {'1': reading('青い箱です。', '青い')}})
        self.assertEqual((how, self.asked), (['context'], []))
        self.assertEqual((turns[0]['text'], turns[0]['notes'][0]), ('青い箱です。', VOICE))
        self.assertIn('原音は聞いていない。選んだ言葉は「青い」', turns[0]['notes'][1]['detail'])
        self.assertFalse(partial_listen_all.doubts_words(turns[0]))
        self.assertNotIn('"heard"', shown)

    def test_the_sound_picks_between_candidates_without_another_question(self):
        turns = [doubted(0., '赤い箱です。')]
        how, shown = self.settle(turns, ['しろい箱です'], {'lines': {'1': reading('青い箱です。', '青い', 'しろい')}})
        self.assertEqual((how, len(self.asked), turns[0]['text']), (['match'], 1, 'しろい箱です。'))
        self.assertNotIn('notes', turns[0])
        self.assertNotIn('DECIDE', shown)

    def test_a_sound_that_fits_nothing_is_decided_once_and_kept_on_record(self):
        turns = [doubted(0., '赤い箱です。')]
        final = reading('青い箱です。', '青い')
        how, shown = self.settle(turns, ['まるい箱です'], {'lines': {'1': reading('青い箱です。', '青い', '白い')}},
                                 {'lines': {'1': reading('青い箱です。', '青い', '白い')}}, {'lines': {'1': final}})
        self.assertEqual((how, len(self.asked)), (['again'], 1))
        self.assertIn('others を空にして', shown)
        self.assertEqual(turns[0]['notes'][0]['detail'], '原音確認済み。聞こえた音は「まるい箱です」。本文は文脈による')
        turns = [doubted(9., '赤い箱です。')]
        self.settle(turns, ['まるい箱です'], {'lines': {'1': reading('青い箱です。', '青い', '白い')}}, {'lines': {'1': final}}, terms=['青い'])
        self.assertNotIn('notes', turns[0])

    def test_a_matching_word_does_not_hide_the_rest_of_the_line(self):
        turns = [doubted(0., '赤い箱です。')]
        split = {'category': '区切り', 'detail': '2人の発言が混ざる'}
        how, shown = self.settle(turns, ['青い箱ですよね。そう、青い箱を運びます'], {'lines': {'1': reading('青い箱です。', '青い', '白い')}},
                                 {'lines': {'1': dict(reading('青い箱ですよね。そう、青い箱を運びます。', '青い'), notes=[split])}})
        self.assertEqual((how, turns[0]['notes']), (['again'], [split]))
        self.assertIn('青い箱を運びます', turns[0]['text'])

    def test_a_reading_is_required_and_cannot_be_changed_later(self):
        both = lambda: [doubted(0., '赤い箱です。'), doubted(3., '次の駅です。')]
        first = {'lines': {'1': reading('青い箱です。', '青い', '白い'), '2': reading('次の役です。', '役', '駅')}}
        empty = {'lines': {'1': None, '2': dict(text='次の役です。', choices=[])}}
        with patch.object(partial_listen_all, 'ThreadPoolExecutor', OneByOne), self.assertRaises(StopIteration):
            self.settle(both(), ['灰色の箱です', RuntimeError('接続が切れました')], empty, first)
        turns = both()
        how, shown = self.settle(turns, ['次の役です'], {'lines': {'1': reading('青い箱です。', '青い')}})
        self.assertNotIn('READ', shown)
        self.assertEqual((how, len(self.asked)), (['match', 'again'], 3))
        self.assertEqual([t['text'] for t in turns], ['青い箱です。', '次の役です。'])

    def test_overlapping_hearings_are_shown_but_decide_nothing(self):
        partial_listen_all.record(self.base, 'heard', .2, 1.5, text='物が落ちる音', whole='', sound='物音')
        turns = [doubted(0., '赤い箱です。')]
        how, shown = self.settle(turns, ['青い箱です'], {'lines': {'1': reading('青い箱です。', '青い', '白い')}})
        self.assertIn('"earlier": [{"start": 0.2, "end": 1.5, "text": "物が落ちる音"}]', shown)
        self.assertEqual((how, len(self.asked)), (['match'], 1))


class OneByOne:
    def __init__(self, workers):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        return False

    map = staticmethod(map)


if __name__ == '__main__':
    unittest.main()
