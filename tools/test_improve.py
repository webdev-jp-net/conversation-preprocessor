import json
import io
from unittest.mock import patch
import unittest

from improve import PENDING, restore_missing
from speakers import labels, separate, review_speakers
from transcribe import ROOT


class ImproveTest(unittest.TestCase):
    def setUp(self):
        self.turn=dict(segment=0,start=.674,end=5.822,speaker='Kyoko',
                       text='こんにちは。今日は［不明瞭］で会議をします。明日は晴れです。',flags=[])

    def test_first_meet_recording_uses_display_name(self):
        spans = [(0, 3, "voice1"), (5, 8, "voice1")]
        names = labels("0 名前太郎\n1 名前太郎\n5 名前太郎\n6 名前太郎")
        rows_in = [
            dict(id=i, start=a, end=b, text="はい", flags=[])
            for i, (a, b, _) in enumerate(spans)
        ]
        turns, anchors = separate(ROOT, rows_in, spans, names)
        self.assertEqual([turn["speaker"] for turn in turns], ["名前太郎", "名前太郎"])
        self.assertIn("名前太郎", anchors)

    def test_speaker_rounds(self):
        turns = [dict(start=i, end=i+1, text=text, speaker='', voice=voice)
                 for i,(voice,text) in enumerate([('speaker_0','ジョンさんはどう思いますか'),
                                                ('speaker_1','賛成です'), ('speaker_0','はい')])]
        anchors: dict[str, list[float]] = {}
        output = io.StringIO()
        def candidates():
            return [json.loads(line)[3] for line in output.getvalue().splitlines() if line.startswith('[')][-3:]
        def replies():
            yield '{"voices":{"speaker_1":"ジョン"}}'
            self.assertEqual(candidates()[1], 'ジョン')
            yield '{"voices":{"speaker_0":"名前太郎"},"lines":{"3":"ジョン"}}'
            self.assertEqual(candidates(), ['名前太郎','ジョン','ジョン'])
            yield '{"done":true}'
        with patch('sys.stdin') as stdin, patch('sys.stdout', output):
            stdin.readline.side_effect = replies()
            review_speakers(turns, anchors)
        self.assertEqual([t['speaker'] for t in turns], ['名前太郎','ジョン','ジョン'])
        self.assertEqual(anchors, {'名前太郎':[], 'ジョン':[]})
        self.assertEqual(turns[2]['voice'], 'speaker_0')

    def test_settled_speakers_lose_the_pending_mark(self):
        def turn(voice, speaker=''):
            return dict(start=0, end=1, text='はい', speaker=speaker, voice=voice, flags=['話者照合待ち', '別の印'])
        turns = [turn('speaker_0', '名前太郎'), turn('speaker_0', '名前太郎'), turn('speaker_0', 'ジョン'),
                 turn('speaker_1', 'ジョン'), turn('speaker_2'), turn('speaker_2')]
        with patch('sys.stdin', io.StringIO('{"done":true}\n')), patch('sys.stdout', io.StringIO()):
            review_speakers(turns, {})
        self.assertEqual(['話者照合待ち' in t['flags'] for t in turns], [False, False, True, True, True, True])
        self.assertTrue(all('別の印' in t['flags'] for t in turns))

    def test_restore(self):
        turns: list[dict]=[]
        restore_missing([dict(self.turn,id=0)],turns)
        self.assertEqual(turns[0]['speaker'],'')
        self.assertIn(PENDING,turns[0]['flags'])


if __name__=='__main__':
    unittest.main()
