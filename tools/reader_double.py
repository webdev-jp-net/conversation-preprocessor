"""Test double that plays the dedicated reader exactly as the fixed instruction tells it."""
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from local_reader import verify

SESSION = 'session-under-test'


def play(folder, prompt=None, timeout=None, *, received=None, skip=0, **result):
    """Act as an agent whose session received the instruction: check, read every line, then answer."""
    folder = Path(folder)
    issued = (folder/'prompt.txt').read_text(encoding='utf-8')
    screen = ''.join((folder/name).read_text(encoding='utf-8')
                     for name in ('transcript.json', 'dictionary.tsv') if (folder/name).is_file())
    screen = '\n'.join(screen.splitlines()[:-skip or None])
    with tempfile.TemporaryDirectory() as home:
        config = os.environ.get('CLAUDE_CONFIG_DIR') or home
        # A session record as the agent runtime keeps it: what arrived, then what it opened.
        record = Path(config)/f'projects/reader/{SESSION}.jsonl'
        record.parent.mkdir(parents=True, exist_ok=True)
        entries = [{'type': 'session-owner'}, {'type': 'user', 'isSidechain': False, 'message': {
            'role': 'user', 'content': issued if received is None else received}},
            {'type': 'user', 'isSidechain': False, 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'content': [{'type': 'text', 'text': screen}]}]}}]
        record.write_text(''.join(json.dumps(entry, ensure_ascii=False)+'\n' for entry in entries), encoding='utf-8')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': config, 'CLAUDE_CODE_SESSION_ID': SESSION}):
            if verify(folder):
                return SESSION, '指示文の照合 不合格'
    token = re.search(r'token: "([0-9a-f]+)"', issued).group(1)
    blank = {'token': token, 'corrections': {}, 'lines': {}, 'join': [], 'break': []}
    if 'summary' in issued.split('\n')[0]:
        blank['summary'] = '甲が進捗を話した'
    return SESSION, json.dumps({**blank, **result}, ensure_ascii=False)


def environment(folder):
    """Variables under which `claude` is this double, for tests that run the CLI as a subprocess."""
    script = Path(folder)/'claude'
    script.write_text(f'''#!{sys.executable}
import json, sys
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
from pathlib import Path
from reader_double import play
if sys.argv[1:3] == ['auth', 'status']:
    print(json.dumps({{'loggedIn': True}}))
    raise SystemExit
import contextlib
with contextlib.redirect_stdout(sys.stderr):
    session, answer = play(Path.cwd(), received=sys.argv[sys.argv.index('-p') + 1])
print(json.dumps({{'is_error': False, 'session_id': session, 'result': answer}}))
''', encoding='utf-8')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return {**os.environ, 'PATH': f'{folder}{os.pathsep}{os.environ["PATH"]}',
            'CLAUDE_CONFIG_DIR': str(Path(folder)/'agent-config')}
