"""claude がなくても、codex だけで通読の担当を起動でき、読んだ記録を確かめられることを確認する。"""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_reader

SESSION = '01a2cb0f-0000-7000-8000-000000000001'
TURNS = [{'speaker': '甲', 'text': 'ご認識です。'}, {'speaker': '乙', 'text': 'はい。'}]
CODEX = '''#!{python}
import json, os, re, sys
from pathlib import Path
if sys.argv[1:] == ['login', 'status']:
    raise SystemExit({login})
assert 'CLAUDE_CODE_SESSION_ID' not in os.environ
assert sys.argv[sys.argv.index('--sandbox') + 1] == 'read-only'
prompt, folder = sys.argv[-1], Path(sys.argv[sys.argv.index('-C') + 1])
screen = (folder/'transcript.json').read_text(encoding='utf-8').splitlines()[:{lines}]
item = lambda **payload: json.dumps(dict(type='response_item', payload=payload), ensure_ascii=False)
user = lambda text: item(type='message', role='user', content=[dict(type='input_text', text=text)])
path = Path(os.environ['CODEX_HOME'])/'sessions/2026/01/01/rollout-{session}.jsonl'
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text('\\n'.join([user('# AGENTS.md instructions'), user({received}),
    item(type='custom_tool_call_output', output=[dict(type='input_text', text='Output:'), dict(
        type='input_text', text=json.dumps(dict(exit_code=0, output='\\n'.join(screen))))])]), encoding='utf-8')
answer = dict(token=re.search(r'token: "([0-9a-f]+)"', prompt).group(1), corrections={{'1': '誤認識です。'}})
print(json.dumps(dict(type='thread.started', thread_id='{session}')))
print(json.dumps(dict(type='item.completed', item=dict(type='agent_message', text='読みます'))))
print(json.dumps(dict(type='item.completed', item=dict(type='agent_message', text=json.dumps(answer)))))
'''


class CodexReaderTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.codex()
        environment = patch.dict(os.environ, {
            'PATH': str(self.root/'bin'), 'CODEX_HOME': str(self.root/'home'),
            'CLAUDE_CONFIG_DIR': str(self.root/'none'), 'CLAUDE_CODE_SESSION_ID': 'parent'})
        environment.start()
        self.addCleanup(environment.stop)

    def codex(self, lines=None, received='prompt', login=0):
        script = self.root/'bin/codex'
        script.parent.mkdir(exist_ok=True)
        script.write_text(CODEX.format(python=sys.executable, session=SESSION, lines=lines, received=received,
                                       login=login), encoding='utf-8')
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def read(self):
        folder = self.root/'reader'
        prompt, token = local_reader.prepare(folder, TURNS, '直してください。')
        return local_reader.collect(folder, token, *local_reader.launch(folder, prompt))

    def test_codex_alone_can_read(self):
        self.assertEqual(local_reader.ready()[0], 'codex')
        self.assertEqual(self.read()['corrections'], {'1': '誤認識です。'})

    def test_unread_lines_are_refused(self):
        self.codex(lines=2)
        with self.assertRaisesRegex(RuntimeError, '通読されていない行'):
            self.read()

    def test_a_different_instruction_is_refused(self):
        self.codex(received="'別の指示'")
        with self.assertRaisesRegex(ValueError, '照合に合格した記録がありません'):
            self.read()

    def test_neither_agent_is_reported_before_work(self):
        self.codex(login=1)
        with self.assertRaisesRegex(RuntimeError, 'claude か codex.*claude コマンドが見つかりません.*codex login'):
            local_reader.ready()

    def test_the_check_run_inside_codex_finds_its_own_session(self):
        folder = self.root/'reader'
        prompt, _ = local_reader.prepare(folder, TURNS, '直してください。')
        local_reader.launch(folder, prompt)
        (folder/'verified.json').unlink()
        os.environ.pop('CLAUDE_CODE_SESSION_ID')
        with patch.dict(os.environ, {'CODEX_THREAD_ID': SESSION}), patch('builtins.print'):
            self.assertEqual(local_reader.verify(folder), 0)
        self.assertFalse((folder/'verified.json').exists(), '読むだけの担当は書き込まない')


if __name__ == '__main__':
    unittest.main()
