"""依頼文が、利用者の発言としてそのまま残っているときだけ認められることを確認する。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from local_reader import said_by_user


class SaidByUserTest(unittest.TestCase):
    def test_only_the_users_own_words_count(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home)/'projects/x/me.jsonl'
            path.parent.mkdir(parents=True)
            user = lambda content, **more: json.dumps(dict(type='user', message=dict(role='user', content=content), **more))
            path.write_text('\n'.join([
                user('冒頭の 音を教えて'), user([dict(type='text', text='最後の音も教えて')]),
                user([dict(type='tool_result', content='途中の音を教えて')]), user('印の音を教えて', isMeta=True),
                json.dumps(dict(type='assistant', message=dict(content='自分で決めた依頼'))) ]))
            with patch.dict(os.environ, CLAUDE_CONFIG_DIR=home, CLAUDE_CODE_SESSION_ID='me'):
                for text in ('冒頭の音を教えて', '最後の音も教えて'):
                    self.assertTrue(said_by_user(text), text)
                for text in ('途中の音を教えて', '印の音を教えて', '自分で決めた依頼', '冒頭の', '頼まれたので聞きます'):
                    self.assertFalse(said_by_user(text), text)

    def test_codex_sessions_are_read_too(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home)/'sessions/2026/01/01/a.jsonl'
            path.parent.mkdir(parents=True)
            row = lambda role, text: json.dumps(dict(type='response_item', payload=dict(type='message', role=role, content=[dict(type='input_text', text=text)])))
            path.write_text(row('user', '冒頭の音を教えて')+'\n'+row('assistant', '最後の音も教えて')+'\n')
            with patch.dict(os.environ, CODEX_HOME=home), patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': ''}):
                self.assertTrue(said_by_user('冒頭の音を教えて'))
                self.assertFalse(said_by_user('最後の音も教えて'))


if __name__ == '__main__':
    unittest.main()
