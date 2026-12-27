import json
import io
from unittest.mock import patch
from review import proofread
import tempfile
import unittest
from pathlib import Path

from improve import improve, PENDING, restore_missing
from speakers import labels, separate, review_speakers
from quality import rows
from transcribe import ROOT, MODELS, save


class ImproveTest(unittest.TestCase):
    def setUp(self):
        self.turn=dict(segment=0,start=.674,end=5.822,speaker='Kyoko',
                       text='こんにちは。今日は［不明瞭］で会議をします。明日は晴れです。',flags=[])
        self.ref=ROOT/'tests/fixtures/ref.txt'
        self.gold=self.ref.read_text().strip()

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
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'speaker-turns.jsonl'
            def replies():
                yield '{"voices":{"speaker_1":"ジョン"}}'
                self.assertEqual(rows(path)[1]['candidate'], 'ジョン')
                yield '{"voices":{"speaker_0":"名前太郎"},"lines":{"3":"ジョン"}}'
                self.assertEqual([r['candidate'] for r in rows(path)], ['名前太郎','ジョン','ジョン'])
                yield '{"done":true}'
            with patch('sys.stdin') as stdin:
                stdin.readline.side_effect = replies()
                review_speakers(turns, anchors, Path(td), local_only=True)
            self.assertEqual([t['speaker'] for t in turns], ['名前太郎','ジョン','ジョン'])
            self.assertEqual(anchors, {'名前太郎':[], 'ジョン':[]})
            self.assertEqual(turns[2]['voice'], 'speaker_0')

    def test_detailed_inference_is_only_a_candidate(self):
        turns = [dict(voice='speaker_0', text='はい', speaker='')]
        anchors: dict[str, list[float]] = {}
        replies = '{"voices":{"speaker_0":"名前太郎"}}\n{"done":true}\n'
        with tempfile.TemporaryDirectory() as td, patch('sys.stdin', io.StringIO(replies)):
            review_speakers(turns, anchors, Path(td), local_only=False)
        self.assertEqual(turns[0]['speaker_hint'], '名前太郎')
        self.assertEqual(turns[0]['speaker'], '')
        self.assertEqual(anchors, {})

    def test_verified_name_updates_anchors_and_turns(self):
        anchors = {"佐藤春机": [32.0]}
        turns = [dict(speaker="佐藤春机", text="はい。"), dict(speaker="別人", text="うん。")]
        answer = '{"speaker_names":{"佐藤春机":"佐藤春樹"},"done":true}\n'
        with patch("sys.stdin", io.StringIO(answer)), patch("sys.stdout", io.StringIO()):
            changed, _, _ = proofread(ROOT, turns, anchors, {}, ROOT)
        self.assertTrue(changed)
        self.assertEqual(anchors, {"佐藤春樹": [32.0]})
        self.assertEqual([t["speaker"] for t in turns], ["佐藤春樹", "別人"])

    def test_complete_pipeline(self):
        def fake(base,turns,ids,condition,models,device):
            for model in models:
                yield 1,model,condition,self.gold
        with tempfile.TemporaryDirectory() as td:
            src=Path(td)/'src'
            dest=Path(td)/'result'
            src.mkdir()
            save(src/'speakers.json',{'Kyoko':[1.0,3.0]})
            path=src/'transcript.jsonl'
            path.write_text(json.dumps(self.turn))
            self.assertEqual(improve(ROOT/'tests/results/baseline',src,dest,self.ref,fake),2)
            fixed=rows(dest/'transcript.jsonl')[0]
            self.assertEqual(fixed['text'],self.turn['text'])
            self.assertTrue(fixed['alternatives'])
            self.assertEqual(rows(path)[0],self.turn)
            self.assertIn(self.turn['text'],(dest/'transcript.srt').read_text())
            with self.assertRaises(FileExistsError):
                improve(ROOT/'tests/results/baseline',src,dest,self.ref,fake)

    def test_restore(self):
        turns: list[dict]=[]
        restore_missing([dict(self.turn,id=0)],turns)
        self.assertEqual(turns[0]['speaker'],'')
        self.assertIn(PENDING,turns[0]['flags'])


if __name__=='__main__':
    unittest.main()
