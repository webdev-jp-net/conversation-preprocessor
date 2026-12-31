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
from reader_double import play
import local_reader
from local_review import read_through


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
            review_speakers(self.turns,{})
        self.assertEqual(self.turns[0]['speaker'],'乙')
        self.assertEqual(output.getvalue().count('最後です。'),2)
        self.assertEqual(output.getvalue().count('聞いてる。'),2)

    def test_summary_revises_earlier_speaker_text_and_join(self):
        stage = self.root/'stage'
        stage.mkdir()
        write_draft(self.root,self.turns)
        (self.root/'speakers.json').write_text('{"甲":[0.5,2.5]}')
        replies: list[dict] = [{'join':[],'break':[]}]*3 + [{'join':[2],'break':[]}]
        replies += [{'corrections':{}}]*2 + [{'lookup':[1]},dict(lines={'1':'乙'},
                                                               corrections={'1':'効いてる。'})]
        calls = []
        def reader(folder, prompt, timeout=None):
            calls.append(prompt.read_text())
            # The reader's summary is held to the same limit; a long one is sent back.
            return play(folder, **({'summary':'あ'*201} if len(calls) == 4 else {}))
        with patch('local_review.pages', lambda items: pages(items,1)), \
                patch('local_reader.launch', reader), patch('local_reader.ready'), \
                patch('builtins.input',side_effect=map(json.dumps,replies)), \
                patch('sys.stdout',io.StringIO()) as output:
            self.assertEqual(review(self.root,stage),'甲が進捗を話した')
        self.assertIn('LOOKUP',output.getvalue())
        self.assertIn('現在201文字',output.getvalue())
        self.assertEqual(len(calls),5)
        result = rows(stage/'transcript.jsonl')
        self.assertEqual(result[0]['text'],'効いてる。')
        self.assertEqual(result[0]['speaker'],'乙')
        self.assertNotIn('join_previous',result[1])
        self.assertEqual(json.loads((stage/'speakers.json').read_text()),{'乙':[],'甲':[2.5]})
        self.assertEqual(rows(self.root/'transcript.jsonl'),self.turns)

    def test_read_through_applies_the_readers_result(self):
        stage = self.root/'stage'
        turns = [dict(start=0,end=1,speaker='甲',text='打ち会'),
                 dict(start=1,end=2,speaker='甲',text='輪せです。'),
                 dict(start=2,end=3,speaker='乙',text='続きです。'),
                 dict(start=3,end=4,speaker='甲',text='ご認識'),
                 dict(start=4,end=5,speaker='甲',text='［判別不明音］')]
        seen = []
        def reader(folder, prompt, timeout=None):
            text = prompt.read_text()
            seen.append(text.split('\n')[0])
            self.assertNotIn('<<',text)
            self.assertTrue((folder/'dictionary.tsv').is_file())
            if len(seen) > 1:
                # Later readers get the transcript as the earlier ones left it.
                self.assertIn('打ち合',(folder/'transcript.json').read_text())
                return play(folder)
            return play(folder, corrections={'1':'打ち合','2':'わせです。','4':'誤認識','5':'音'},
                        lines={'3':'甲','2':'丙'}, join=[3])
        dictionary = self.root/'dictionary.tsv'
        dictionary.write_text('表記\t読み\t種別\n')
        with patch('local_reader.launch',reader), patch('sys.stdout',io.StringIO()) as output:
            read_through(turns,stage,dictionary)
        text = output.getvalue()
        self.assertEqual(seen,local_reader.instructions())
        self.assertEqual(len(seen),4)
        self.assertIn('LOCAL_READER_SUMMARY "甲が進捗を話した"',text)
        # What the second reader grasped is in the hands of the readers after it, not before.
        self.assertFalse((stage/'reader-2/summary.txt').exists())
        for n in (3,4):
            self.assertIn('甲が進捗',(stage/f'reader-{n}/summary.txt').read_text())
        self.assertEqual(text.count('指示文の照合 合格'),4)
        self.assertIn('LOCAL_READER_CHANGE {"line": 1, "field": "corrections", "before": "打ち会", "after": "打ち合"}',text)
        self.assertIn('LOCAL_READER_CHANGE {"line": 3, "field": "lines", "before": "乙", "after": "甲"}',text)
        self.assertIn('LOCAL_READER_CHANGE {"line": 3, "field": "join", "before": false, "after": true}',text)
        # The run 4-5 is rejected whole: line 5 cannot be corrected, so line 4 stays too.
        self.assertIn('LOCAL_READER_APPLIED {"lines": 1, "corrections": 2, "break": 0, "join": 1}',text)
        self.assertIn('"lines": [4, 5]',text)
        self.assertEqual([t['text'] for t in turns],['打ち合','わせです。','続きです。','ご認識','［判別不明音］'])
        self.assertEqual([t['speaker'] for t in turns],['甲','甲','甲','甲','甲'])

    def test_read_through_stops_without_the_readers_traces(self):
        turns = [dict(start=0,end=1,speaker='甲',text='ご認識です')]
        token = lambda prompt: prompt.read_text().split('token: "')[1].split('"')[0]
        def altered(folder, prompt, timeout=None):
            # An instruction that reached the reader with an extra condition fails the reader's check.
            return play(folder, received=prompt.read_text()+'\n推測では直さないこと。')
        def unchecked(folder, prompt, timeout=None):
            # An answer from a session that never ran the check.
            return 'another-session', json.dumps({'token':token(prompt),'corrections':{'1':'誤認識です'}})
        def forged(folder, prompt, timeout=None):
            # The check passed in some other session than the one that was started.
            play(folder)
            return 'another-session', json.dumps({'token':token(prompt),'corrections':{'1':'誤認識です'}})
        def stale(folder, prompt, timeout=None):
            return play(folder)[0], json.dumps({'token':'0'*16})
        def malformed(folder, prompt, timeout=None):
            return play(folder)[0], json.dumps({'token':token(prompt),'corrections':'x','break':3})
        def silent(folder, prompt, timeout=None):
            return play(folder)[0], '直しました。'
        def failed(folder, prompt, timeout=None):
            raise RuntimeError('全体の通読を担当するエージェントが時間内に終わりませんでした')
        for n, reader in enumerate((altered, unchecked, forged, stale, malformed, silent, failed)):
            with patch('local_reader.launch',reader), patch('sys.stdout',io.StringIO()) as output, \
                    self.assertRaises(RuntimeError):
                read_through(turns,self.root/f'stage{n}')
            self.assertEqual(output.getvalue().count('LOCAL_READER 差し戻し'),3,reader.__name__)
        self.assertEqual(turns[0]['text'],'ご認識です')

    def test_check_fails_when_the_agent_has_no_record_of_what_it_received(self):
        from local_reader import prepare, verify
        folder = self.root/'reader'
        prepare(folder,[dict(start=0,end=1,speaker='甲',text='はい。')],'通読してください。')
        with patch.dict('os.environ',{'HOME':str(self.root),'CLAUDE_CODE_SESSION_ID':'missing'}), \
                patch('sys.stdout',io.StringIO()) as output:
            self.assertEqual(verify(folder),1)
        self.assertIn('不合格',output.getvalue())
        self.assertFalse((folder/'verified.json').exists())

    def test_lines_the_reader_never_opened_are_reported(self):
        config = self.root/'config'
        folder = self.root/'reader'
        dictionary = self.root/'dictionary.tsv'
        dictionary.write_text('表記\t読み\t種別\n用語甲\tヨウゴコウ\t技術\n用語乙\tヨウゴオツ\t技術\n')
        local_reader.prepare(folder,self.turns,'通読してください。',dictionary)
        with patch.dict('os.environ',{'CLAUDE_CONFIG_DIR':str(config)}), patch('sys.stdout',io.StringIO()):
            session, _ = play(folder)
            self.assertEqual(local_reader.unread(folder,session),{})
            play(folder, skip=1)
            self.assertEqual(local_reader.unread(folder,session),{'dictionary.tsv':1})
            play(folder, skip=5)
            self.assertEqual(local_reader.unread(folder,session),{'transcript.json':1,'dictionary.tsv':3})
            self.assertEqual(local_reader.unread(folder,'missing')['transcript.json'],4)

    def test_read_through_is_sent_back_and_retried_on_the_same_instruction(self):
        turns = [dict(start=0,end=1,speaker='甲',text='ご認識です')]
        calls = []
        def reader(folder, prompt, timeout=None):
            calls.append(prompt.read_text())
            if len(calls) == 1:
                return play(folder, received=prompt.read_text().replace('通読','確認'))
            return play(folder, corrections={'1':'誤認識です'})
        with patch('local_reader.launch',reader), patch('sys.stdout',io.StringIO()) as output:
            read_through(turns,self.root/'stage')
        self.assertEqual(output.getvalue().count('LOCAL_READER 差し戻し'),1)
        self.assertEqual(len(calls),5)
        self.assertEqual(calls[0],calls[1])
        self.assertEqual(turns[0]['text'],'誤認識です')

    def test_review_stops_before_any_reply_when_no_reader_can_start(self):
        stage = self.root/'stage'
        stage.mkdir()
        write_draft(self.root,self.turns)
        (self.root/'speakers.json').write_text('{}')
        with patch('local_reader.shutil.which',return_value=None), \
                patch('partial_listen.CODEX_APP',str(self.root/'codex')), \
                patch('builtins.input',side_effect=AssertionError('応答を求める前に止まる')), \
                patch('sys.stdout',io.StringIO()), self.assertRaises(RuntimeError):
            review(self.root,stage)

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
