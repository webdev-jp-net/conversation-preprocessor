"""リアクションを洗い出しと突き合わせの2周で判定する流れを確認する。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reaction_review import apply, main, match, prepare, source_key
from quality import rows, write_draft


class ReactionReviewTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.base, self.output, self.folder = root/'base', root/'output', root/'review'
        for path in (self.base, self.output, self.folder):
            path.mkdir()
        video = root/'recording.mp4'
        video.write_bytes(b'x')
        info = dict(source=str(video))
        (self.base/'processing.json').write_text(json.dumps(info))
        turns = [dict(start=a, end=a+2, speaker=name, text=text, flags=[]) for a, name, text in (
            (10, '甲', '遠い話です。'), (100, '甲', '進めます。'), (104, '乙', 'いいね。'), (400, '甲', '終わります。'))]
        write_draft(self.output, turns)
        (self.output/'speakers.json').write_text(json.dumps({'甲': [], '乙': []}))
        (self.output/'metadata.json').write_text(json.dumps(dict(initial='work/local-only/initial', audio_reviewed=False, reactions_reviewed=False)))
        (self.folder/'candidates.json').write_text(json.dumps(dict(source=source_key(info), candidates=[
            dict(id=1, start=104, end=107), dict(id=2, start=105, end=109), dict(id=3, start=300, end=303)])))
        self.found = [dict(id=1, movements=[dict(speaker='乙', start=105.5, end=106.2)]),
                      dict(id=2, movements=[dict(speaker='乙', start=105.6, end=106.4),
                                            dict(speaker='甲', start=108, end=108.5)]),
                      dict(id=3, movements=[])]

    def packet(self):
        match(self.base, self.output, self.folder, self.found)
        return json.loads((self.folder/'movements.json').read_text())

    def test_first_pass_requires_every_clip(self):
        with self.assertRaisesRegex(ValueError, 'すべての候補'):
            match(self.base, self.output, self.folder, self.found[:2])

    def test_movements_are_kept_with_surrounding_conversation(self):
        packet = self.packet()
        self.assertEqual([(m['speaker'], m['start'], m['end']) for m in packet['movements']],
                         [('乙', 105.5, 106.4), ('甲', 108, 108.5)])
        self.assertEqual(len(packet['scenes']), 1)
        self.assertEqual([row.get('text', row.get('movement')) for row in packet['scenes'][0]],
                         ['進めます。', 'いいね。', 1, 2])

    def test_only_accepted_movements_are_added(self):
        self.packet()
        with patch('reaction_review.gate', return_value=0):
            with self.assertRaisesRegex(ValueError, 'すべての動き'):
                apply(self.base, self.output, self.folder, [dict(id=1, accepted=True)])
            self.assertEqual(apply(self.base, self.output, self.folder, [
                dict(id=1, accepted=True, text='（笑）'), dict(id=2, accepted=False)]), 0)
        added = [t for t in rows(self.output/'transcript.jsonl') if t['text'] == '（笑）']
        self.assertEqual([(t['speaker'], t['start']) for t in added], [('乙', 105.5)])

    def test_clips_are_removed_only_after_the_result_is_applied(self):
        root = self.output.parent
        recording = root/'recording'
        (recording/'work/reaction-review').mkdir(parents=True)
        (recording/'output').mkdir()
        (recording/'output/metadata.json').write_text(json.dumps(dict(initial='work/local-only/initial')))
        clip = recording/'work/reaction-review/clip-00001.mp4'
        clip.touch()
        kept = recording/'work/reaction-review/candidates.json'
        kept.touch()
        decisions = root/'decisions.json'
        decisions.write_text('[]')
        with patch('sys.argv', ['reaction_review.py', str(recording), '--apply', str(decisions)]), \
                patch('reaction_review.has_video', return_value=True), patch('reaction_review.exit_on_signal'):
            for code, remains in ((2, True), (0, False)):
                with patch('reaction_review.apply', return_value=code):
                    self.assertEqual(main(), code)
                self.assertEqual(clip.exists(), remains)
        self.assertTrue(kept.exists())

    def test_nothing_to_review_stops_without_a_verdict(self):
        with self.assertRaisesRegex(ValueError, '照合する反応'):
            prepare({}, self.folder, rows(self.output/'transcript.jsonl'))


if __name__ == '__main__':
    unittest.main()
