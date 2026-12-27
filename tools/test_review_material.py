import io
import json
from reader_double import play
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from local_review import review
from quality import rows, write_draft
from review import regroup, review_window
from supplement import compare, supplied


class MaterialTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.draft = self.root/'draft'
        self.draft.mkdir()
        self.turns = [dict(start=1,end=2,speaker='甲',segment=0,text='そうです。お',flags=[]),
                      dict(start=2,end=3,speaker='乙',segment=0,text='見合い',flags=[])]
        self.group = dict(lines=[1,2],parts=[
            dict(start=1,end=1.8,speaker='甲',text='そうです。'),
            dict(start=1.8,end=3,speaker='乙',text='お見合い')])

    def test_resegment_with_audio(self):
        replies = [{'start':1,'regroup':[self.group]},
                   {'start':1,'heard':True,'regroup':[self.group]}]
        with patch('review.playback',return_value=b'sample'), patch('review.has_video',return_value=False), \
                patch('sys.stdin',io.StringIO('\n'.join(map(json.dumps,replies)))), \
                patch('sys.stdout',io.StringIO()) as output:
            review_window(self.root,self.root,{},self.turns,{},1,3,False)
        self.assertEqual(output.getvalue().count('CODEX_MEDIA '),2)
        self.assertEqual(self.turns[1]['text'],'お見合い')
        self.assertEqual(self.turns[0]['end'],1.8)
        self.assertEqual(self.turns[1]['segment'],0)

    def test_merge_split_and_invalid_range(self):
        selected = dict(enumerate(self.turns,1))
        part = dict(start=1,end=3,speaker='乙',text='そうです。お見合い')
        merged = regroup(self.turns,selected,[dict(lines=[1,2],parts=[part])],1,3)
        self.assertEqual(len(merged),1)
        result = regroup(merged,{1:merged[0]},[dict(self.group,lines=[1])],1,3)
        self.assertEqual([t['speaker'] for t in result],['甲','乙'])
        for bad in [dict(part,end=4),dict(part,text=''),dict(part,segment=2)]:
            with self.assertRaises(ValueError):
                regroup(self.turns,selected,[dict(lines=[1,2],parts=[bad])],1,3)
        self.turns[1]['segment']=1
        with self.assertRaises(ValueError):
            regroup(self.turns,selected,[self.group],1,3)

    def test_optional_comparison_is_not_a_gold_transcript(self):
        src = self.root/'source/recording.m4a'
        src.parent.mkdir()
        self.assertIsNone(supplied(src))
        extra = src.with_name('transcript.txt')
        extra.write_text('誤認識を含む補助資料')
        write_draft(self.draft,self.turns)
        (self.draft/'speakers.json').write_text('{}')
        replies = [{'join':[], 'break':[]},{'candidates':{'2':'別の読み'}},
                   {'corrections':{}}]
        with patch('builtins.input',side_effect=map(json.dumps,replies)),patch('sys.stdout',io.StringIO()) as out, \
                patch('local_reader.launch',play), patch('local_reader.ready'):
            review(self.draft,self.root,supplied(src))
        self.assertIn('別の読み',out.getvalue())
        self.assertEqual(rows(self.root/'transcript.jsonl'),self.turns)
        self.assertEqual(compare(self.root/'missing',self.turns,self.root),{})

    def test_drive_supplement(self):
        spec = self.root/'transcript.drive.json'
        spec.write_text(json.dumps(dict(id='text',size=3,md5='abc')))
        with patch('supplement.use_default_client'), patch('supplement.drive_reader') as reader, \
                patch('builtins.input',return_value='{"candidates":{}}'):
            reader.return_value.return_value = b'abc'
            compare(spec,self.turns,self.root)
        self.assertEqual(json.loads((self.root/'comparison.json').read_text())['supplement'],'abc')

    def test_supplement_sends_only_flagged_turn_to_audio(self):
        from review import finish
        from transcribe import save
        work = self.root/'work'
        base = work/'initial'
        base.mkdir(parents=True)
        save(base/'processing.json',dict(duration=10))
        save(self.draft/'speakers.json',{})
        write_draft(self.draft,self.turns)
        extra = self.root/'transcript.txt'
        extra.write_text('別の読み')
        replies = [{'candidates':{'2':'別の読み'}},{'done':True},{'done':True}]
        with patch('sys.stdin',io.StringIO(''.join(json.dumps(r)+'\n' for r in replies))), \
                patch('review.check',return_value={}), patch('review.review_window',return_value={}) as listen, \
                patch('review.publish',return_value=0):
            self.assertEqual(finish(base,self.draft,work,None,supplement=extra),0)
        listen.assert_called_once()
        self.assertEqual(listen.call_args.args[4]['聞き直し'],[2])
        self.assertEqual(rows(self.draft/'transcript.jsonl'),self.turns)


if __name__=='__main__':
    unittest.main()
