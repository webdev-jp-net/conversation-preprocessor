"""出力前の確認が、話者の決まっていない行を声か画面で確かめるまで通さないことを確認する。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evidence
import speakers
from quality import SPEAKER_PENDING, review_notes, rows, write_draft

SPANS = [(0., 1., 'speaker_0'), (2., 3., 'speaker_0'), (4., 5., 'speaker_1'), (6., 7., 'speaker_1'),
         (8., 9., 'speaker_0'), (8., 9., 'speaker_1')]
DOUBT = dict(category='話者', detail='誰の声か確認する')


def turn(start, speaker='', text='はい。', **more):
    return dict(segment=0, start=start, end=start+1, speaker=speaker, text=text, flags=[], **more)


class ReviewNotesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base, self.draft = Path(temporary.name).resolve()/'initial', Path(temporary.name)/'draft'
        self.base.mkdir()
        self.draft.mkdir()
        (self.base/'processing.json').write_text(json.dumps(dict(duration=9.5, source='x')))
        (self.draft/'speakers.json').write_text(json.dumps({'甲': [.5], '乙': [4.5]}))
        self.turns = [turn(0., '甲', voice='speaker_0'), turn(2., '甲', voice='speaker_0'),
                      turn(4., '乙', voice='speaker_1'), turn(6., '乙', voice='speaker_1'), turn(8., voice='')]
        self.video = patch.object(evidence, 'has_video', return_value=True).start()
        patch('quality.has_video', side_effect=lambda base: self.video.return_value).start()
        patch.object(speakers, 'recording_tracks', return_value=SPANS).start()
        self.look = patch('speaker_look.look', return_value='view.png').start()
        self.addCleanup(patch.stopall)

    def run_review(self, *replies):
        """Send the replies in order."""
        queue = list(replies)

        def answer():
            return json.dumps(queue.pop(0), ensure_ascii=False)

        write_draft(self.draft, self.turns)
        with patch('builtins.input', side_effect=answer), contextlib.redirect_stdout(io.StringIO()) as out:
            review_notes(self.base, self.draft)
        self.assertEqual(queue, [])
        return out.getvalue(), rows(self.draft/'transcript.jsonl')

    def test_an_open_speaker_brings_up_the_picture_until_a_name_is_given(self):
        out, turns = self.run_review({'line': '5', 'notes': []}, {'line': '5', 'speaker': '不明', 'notes': []},
                                     {'line': '5', 'speaker': '乙', 'notes': []})
        self.assertIn('SPEAKER_LOOK view.png', out)
        self.assertEqual(out.count('NOTES_CHECK 再送'), 2)
        self.assertEqual((turns[4]['speaker'], turns[4]['flags']), ('乙', []))

    def test_the_doubt_cannot_be_dropped_or_handed_on(self):
        self.turns[4]['notes'] = [DOUBT]
        out, turns = self.run_review({'line': '5', 'notes': []}, {'line': '5', 'speaker': '乙', 'notes': [DOUBT]},
                                     {'line': '5', 'speaker': '乙', 'notes': []})
        self.assertEqual(out.count('NOTES_CHECK 再送'), 2)
        self.assertNotIn('notes', turns[4])

    def test_a_known_speaker_brings_up_nothing(self):
        self.turns[4].update(speaker='甲', flags=[SPEAKER_PENDING])
        self.run_review({'line': '5', 'speaker': '甲', 'notes': []})
        self.look.assert_not_called()

    def test_a_doubt_about_the_speaker_cannot_be_handed_on(self):
        self.turns[4].update(speaker='甲', notes=[dict(category='本文・辞書', detail='語句を確認する')])
        out, _ = self.run_review({'line': '5', 'notes': [DOUBT]}, {'line': '5', 'notes': []})
        self.assertEqual(out.count('NOTES_CHECK 再送'), 1)

    def test_a_name_is_kept_and_its_marks_are_settled(self):
        self.turns[2]['flags'] = [SPEAKER_PENDING]
        self.turns[2]['end'] = 9.
        self.turns[3:] = []
        _, turns = self.run_review({'line': '3', 'speaker': '甲', 'notes': []})
        self.assertEqual((turns[2]['speaker'], turns[2]['flags']), ('甲', []))
        self.assertEqual(json.loads((self.draft/'speakers.json').read_text()), {'甲': [.5]})

    def test_a_voice_that_names_the_speaker_needs_no_look(self):
        self.turns[3]['flags'] = [SPEAKER_PENDING]
        self.turns[4] = turn(6., voice='speaker_1')
        out, turns = self.run_review({'line': '5', 'notes': []}, {'line': '5', 'speaker': '乙', 'notes': []})
        self.assertNotIn('"line": "4"', out)
        self.assertIn('乙と分かっています', out)
        self.assertEqual(turns[4]['speaker'], '乙')

    def test_settled_notes_are_not_asked_again(self):
        self.turns[4:] = []
        self.turns[0]['notes'] = [dict(category='本文・辞書', detail='原音確認済み。聞き取った言葉を記載')]
        out, turns = self.run_review()
        self.assertIn('該当なし', out)
        self.assertEqual(turns[0]['notes'], self.turns[0]['notes'])

    def test_lines_without_words_and_recordings_without_pictures_are_not_asked(self):
        self.turns[4]['text'] = ''
        self.assertIn('該当なし', self.run_review()[0])
        self.turns[4]['text'] = 'はい。'
        self.video.return_value = False
        self.assertIn('該当なし', self.run_review()[0])

    def test_a_voice_id_is_not_a_name(self):
        self.turns[4].update(speaker='speaker_2', voice='speaker_2')
        out, _ = self.run_review({'line': '5', 'notes': []}, {'line': '5', 'speaker': 'speaker_2', 'notes': []},
                                 {'line': '5', 'speaker': '乙', 'notes': []})
        self.assertEqual(out.count('NOTES_CHECK 再送'), 2)


if __name__ == '__main__':
    unittest.main()
