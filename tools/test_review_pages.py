import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from local_review import review, update
from quality import rows, write_draft
from review_pages import pages
from speakers import review_speakers


class ReviewPagesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.turns = [dict(start=i,end=i+1,text=text,voice='speaker_0',speaker='甲')
                      for i,text in enumerate(['聞いてる。','はい。','では。','最後です。'])]

    def test_cannot_finish_early_and_revisit_after_changes(self):
        responses = [{'done':True},{'lines':{'1':'乙'}},{'next':True},{'next':True},{'done':True}]
        responses += [{'next':True}]*3 + [{'done':True}]
        with patch('speakers.pages',lambda items: pages(items,1)), \
                patch('sys.stdin',io.StringIO(''.join(json.dumps(r)+'\n' for r in responses))), \
                patch('sys.stdout',io.StringIO()) as output:
            review_speakers(self.turns,{},self.root,local_only=True)
        self.assertEqual(self.turns[0]['speaker'],'乙')
        self.assertEqual(output.getvalue().count('最後です。'),2)
        self.assertEqual(output.getvalue().count('聞いてる。'),2)

    def test_summary_revises_earlier_speaker_text_and_join(self):
        stage = self.root/'stage'
        stage.mkdir()
        write_draft(self.root,self.turns)
        (self.root/'speakers.json').write_text('{"甲":[0.5,2.5]}')
        replies: list[dict] = [{'join':[],'break':[]}]*3 + [{'join':[2],'break':[]}]
        replies += [{'corrections':{}}]*3
        replies += [{'read':True}]*2 + [{'lookup':[1]},dict(read=True,lines={'1':'乙'},
                                                       corrections={'1':'効いてる。'})]
        replies += [{'summary':'あ'*201}, {'summary':'変更後'}]
        with patch('local_review.pages', lambda items: pages(items,1)), \
                patch('builtins.input',side_effect=map(json.dumps,replies)), \
                patch('sys.stdout',io.StringIO()) as output:
            self.assertEqual(review(self.root,stage),'変更後')
        self.assertIn('LOOKUP',output.getvalue())
        self.assertIn('現在201文字',output.getvalue())
        self.assertIn('LOCAL_SUMMARY_CHECK OK',output.getvalue())
        result = rows(stage/'transcript.jsonl')
        self.assertEqual(result[0]['text'],'効いてる。')
        self.assertEqual(result[0]['speaker'],'乙')
        self.assertNotIn('join_previous',result[1])
        self.assertEqual(json.loads((stage/'speakers.json').read_text()),{'乙':[],'甲':[2.5]})
        self.assertEqual(rows(self.root/'transcript.jsonl'),self.turns)

    def test_invalid_reply_is_atomic(self):
        with self.assertRaises(ValueError):
            update(self.turns,{'corrections':{'1':'変更','3':'未読'},'lines':{'1':'乙'}},2,'LOCAL_TEXT')
        self.assertEqual(self.turns[0]['speaker'],'甲')
        self.assertEqual(self.turns[0]['text'],'聞いてる。')

    def test_later_page_can_join_after_speaker_change(self):
        self.turns[0]['speaker']='乙'
        update(self.turns,{'corrections':{},'lines':{'1':'甲'},'join':[2]},4,'LOCAL_TEXT')
        self.assertTrue(self.turns[1]['join_previous'])


if __name__=='__main__':
    unittest.main()
