"""Hand the whole transcript to a dedicated reader through one fixed instruction.

This program starts the reader itself and passes the instruction; the agent
running the review never handles the text. The reader first runs a check that
compares what its own session recorded receiving with that instruction, and
the review continues only on an answer from that same session.
"""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

TEMPLATE = Path(__file__).with_name('local_reader_prompt.txt')
INSTRUCTIONS = Path(__file__).with_name('local_reader_instructions.txt')
FIELDS = {'token', 'corrections', 'lines', 'join', 'break', 'summary'}


def plain(text):
    return ''.join(text.split())


def digest(text):
    return hashlib.sha256(plain(text).encode()).hexdigest()


def claude_ready():
    """The claude command when it can start a reader, otherwise why it cannot."""
    program = shutil.which('claude')
    if not program:
        return None, 'claude コマンドが見つかりません'
    try:
        status = json.loads(subprocess.run([program, 'auth', 'status'], capture_output=True, text=True,
                                           timeout=60).stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        status = {}
    if not isinstance(status, dict) or status.get('loggedIn') is not True:
        return None, 'claude コマンドにログインしていません。claude auth login を実行してください'
    return program, ''


def codex_ready():
    """The codex command when it can start a reader, otherwise why it cannot."""
    from partial_listen import codex_command
    try:
        program = codex_command()
        logged_in = subprocess.run([program, 'login', 'status'], stdin=subprocess.DEVNULL, capture_output=True,
                                   timeout=60).returncode == 0
    except RuntimeError as exc:
        return None, str(exc)
    except (OSError, subprocess.TimeoutExpired):
        logged_in = False
    if not logged_in:
        return None, 'codex コマンドにログインしていません。codex login を実行してください'
    return program, ''


def ready():
    """Choose the agent that reads; fail before any interactive work when none could be started later."""
    reasons = []
    for kind, find in (('claude', claude_ready), ('codex', codex_ready)):
        program, reason = find()
        if program:
            return kind, program
        reasons.append(reason)
    raise RuntimeError('全体の通読を担当するエージェントを起動できません。claude か codex のどちらかが必要です'
                       f'（{"／".join(reasons)}）')


def running_session():
    """The session of the agent this program was started from."""
    return os.environ.get('CLAUDE_CODE_SESSION_ID') or os.environ.get('CODEX_THREAD_ID')


def entries(paths):
    for path in paths:
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def record(session):
    """The entries a Claude Code session wrote about itself."""
    home = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    for entry in entries(home.glob(f'projects/*/{session}.jsonl') if session else ()):
        if not entry.get('isSidechain'):
            yield entry


def codex_record(session):
    """The messages and tool results a Codex session wrote about itself."""
    home = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
    for entry in entries(home.glob(f'sessions/*/*/*/*{session}.jsonl') if session else ()):
        if entry.get('type') == 'response_item' and isinstance(entry.get('payload'), dict):
            yield entry['payload']


def shown(output):
    """What a Codex tool result put on the screen; the text of a command arrives wrapped in JSON."""
    for text in [output] if isinstance(output, str) else [words([block]) for block in output or []]:
        try:
            inner = json.loads(text)
        except ValueError:
            inner = None
        yield inner['output'] if isinstance(inner, dict) and isinstance(inner.get('output'), str) else text


def words(content):
    if isinstance(content, str):
        return content
    return ''.join(words(block.get('text') or block.get('content') or '')
                   for block in content or [] if isinstance(block, dict))


def said_by_user(text, days=2):
    """Tell whether the user wrote these very words in the running agent's session."""
    wanted = plain(text)
    if len(wanted) < 6:
        return False
    if os.environ.get('CLAUDE_CODE_SESSION_ID'):
        messages = ((entry.get('message') or {}).get('content') for entry in record(os.environ['CLAUDE_CODE_SESSION_ID'])
                    if entry.get('type') == 'user' and not entry.get('isMeta'))
    else:
        messages = codex_messages(days)
    for content in messages:
        blocks = [content] if isinstance(content, str) else [
            block.get('text') or '' for block in content or [] if isinstance(block, dict) and block.get('type') in ('text', 'input_text')]
        if any(wanted in plain(block) for block in blocks if not block.lstrip().startswith(('<', '#', '['))):
            return True
    return False


def codex_messages(days):
    home = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
    since = time.time()-days*86400
    for path in home.glob('sessions/*/*/*/*.jsonl'):
        if path.stat().st_mtime < since:
            continue
        with path.open(encoding='utf-8', errors='replace') as lines:
            for line in lines:
                if '"role":"user"' in line.replace(' ', '')[:400]:
                    try:
                        yield json.loads(line)['payload'].get('content')
                    except (ValueError, KeyError, AttributeError):
                        continue


def delivered(session):
    """The instruction as the agent's own session recorded receiving it."""
    for entry in record(session):
        if entry.get('type') == 'user':
            return words((entry.get('message') or {}).get('content'))
    # Codex records the project's own instructions as earlier messages from the user.
    received = [words(item.get('content')) for item in codex_record(session)
                if item.get('type') == 'message' and item.get('role') == 'user']
    return received[-1] if received else None


def unread(folder, session):
    """Lines of the transcript and its materials that never reached the reader's screen."""
    screen = '\n'.join(
        words(block.get('content')) for entry in record(session) if entry.get('type') == 'user'
        for block in ((entry.get('message') or {}).get('content') or [])
        if isinstance(block, dict) and block.get('type') == 'tool_result')
    screen += '\n'.join(text for item in codex_record(session) if str(item.get('type')).endswith('_call_output')
                        for text in shown(item.get('output')))
    missing = {}
    for name in ('transcript.json', 'dictionary.tsv', 'supplement.txt'):
        if (folder/name).is_file():
            rows = [row for row in (folder/name).read_text(encoding='utf-8').splitlines() if row.strip(' []')]
            missing[name] = sum(row not in screen for row in rows)
    return {name: count for name, count in missing.items() if count}


def instructions():
    """The read-through instructions, one per line, in the words they were given in."""
    return [line.strip() for line in INSTRUCTIONS.read_text(encoding='utf-8').splitlines() if line.strip()]


def prepare(folder, turns, instruction, dictionary=None, summary=''):
    """Write what the reader reads and the instruction for one read-through."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder/'verified.json').unlink(missing_ok=True)
    lines = [dict(line=n, speaker=t['speaker'], text=t['text'], join_previous=bool(t.get('join_previous')))
             for n, t in enumerate(turns, 1)]
    (folder/'transcript.json').write_text(
        '[\n' + ',\n'.join(json.dumps(line, ensure_ascii=False) for line in lines) + '\n]\n', encoding='utf-8')
    # The reader works inside this folder only; it gets a copy of the dictionary, not its directory.
    glossary = 'なし'
    if dictionary and Path(dictionary).is_file():
        shutil.copyfile(dictionary, folder/'dictionary.tsv')
        glossary = folder/'dictionary.tsv'
    picture = 'なし'
    if summary:
        picture = folder/'summary.txt'
        picture.write_text(summary, encoding='utf-8')
    token = secrets.token_hex(8)
    values = dict(instruction=instruction, tool=Path(__file__).resolve(), folder=folder,
                  transcript=folder/'transcript.json',
                  token=token, dictionary=glossary, summary=picture)
    text = TEMPLATE.read_text(encoding='utf-8')
    for key, value in values.items():
        text = text.replace(f'<<{key}>>', str(value))
    (folder/'prompt.txt').write_text(text, encoding='utf-8')
    return folder/'prompt.txt', token


def check_command(folder):
    return f'python3 {Path(__file__).resolve()} verify {folder}'


def codex_report(stdout):
    """The session and the final answer among the events `codex exec --json` printed."""
    report: dict = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get('item') or {}
        if event.get('type') == 'thread.started':
            report['session_id'] = event.get('thread_id')
        elif event.get('type') == 'item.completed' and item.get('type') == 'agent_message':
            report['result'] = item.get('text')
        elif event.get('type') in ('turn.failed', 'error'):
            report.update(is_error=True, result=str(event.get('error') or event.get('message')))
    return report


def launch(folder, prompt, timeout=3600):
    """Start a new agent on the instruction; return its session and its final answer."""
    (folder/'verified.json').unlink(missing_ok=True)
    kind, program = ready()
    text = prompt.read_text(encoding='utf-8')
    # It may read, and run the one check. It writes nothing: its answer is its final message.
    command = [program, '-p', text, '--output-format', 'json',
               '--allowedTools', 'Read', f'Bash({check_command(folder)})'] if kind == 'claude' else [
               program, 'exec', '--json', '--skip-git-repo-check', '--sandbox', 'read-only', '-C', str(folder), text]
    # A reader must find its own session, not the one this program was started from.
    environment = {key: value for key, value in os.environ.items()
                   if key not in ('CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID')}
    try:
        # The reader gets the instruction and nothing else: not this process's input stream.
        done = subprocess.run(command, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout, env=environment)
    except subprocess.TimeoutExpired:
        raise RuntimeError('全体の通読を担当するエージェントが時間内に終わりませんでした') from None
    try:
        report = json.loads(done.stdout) if kind == 'claude' else codex_report(done.stdout)
    except ValueError:
        report = {}
    if done.returncode or not isinstance(report, dict) or not report.get('session_id') or report.get('is_error'):
        reason = (report.get('result') if isinstance(report, dict) else '') or done.stderr.strip() or done.stdout.strip()
        raise RuntimeError('全体の通読を担当するエージェントが失敗しました: ' + str(reason)[:300])
    if kind == 'codex' and digest(delivered(report['session_id']) or '') == digest(text):
        # The reader cannot write, so its check leaves the record to this program.
        passed(folder, text, report['session_id'])
    missing = unread(folder, report['session_id'])
    if missing and (folder/'verified.json').is_file():
        raise RuntimeError('通読されていない行があります: ' + json.dumps(missing, ensure_ascii=False))
    return report.get('session_id'), report.get('result')


def passed(folder, issued, session):
    (folder/'verified.json').write_text(json.dumps({'prompt': digest(issued), 'session': session}), encoding='utf-8')


def verify(folder):
    """Run by the reader first: is what reached it the instruction this program wrote?"""
    folder = Path(folder)
    prompt = folder/'prompt.txt'
    if os.environ.get('CLAUDE_CODE_SESSION_ID'):
        (folder/'verified.json').unlink(missing_ok=True)
    received = delivered(running_session())
    if not prompt.is_file() or received is None:
        print('指示文の照合 不合格: このエージェントが受け取った指示の記録を読めません。'
              '通読を始めずに、この表示を報告して終了してください')
        return 1
    issued = prompt.read_text(encoding='utf-8')
    if digest(received) != digest(issued):
        print('指示文の照合 不合格: 受け取った指示が、プログラムの出した指示文と一致しません。'
              '通読を始めずに、この表示を報告して終了してください')
        return 1
    if os.environ.get('CLAUDE_CODE_SESSION_ID'):
        passed(folder, issued, running_session())
    print('指示文の照合 合格')
    return 0


def collect(folder, token, session, answer):
    """Accept the answer only from the session that passed the check on this instruction."""
    try:
        verified = json.loads((folder/'verified.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        verified = None
    if (not isinstance(verified, dict) or not session or verified.get('session') != session
            or verified.get('prompt') != digest((folder/'prompt.txt').read_text(encoding='utf-8'))):
        raise ValueError('起動した担当が指示文の照合に合格した記録がありません')
    text = answer if isinstance(answer, str) else ''
    try:
        result = json.loads(text[text.index('{'):text.rindex('}')+1])
    except ValueError:
        raise ValueError('通読の結果が JSON で返されていません') from None
    if not isinstance(result, dict) or result.get('token') != token or not result.keys() <= FIELDS:
        raise ValueError('通読の結果が、今回の指示文に対するものではありません')
    return checked(result)


def checked(result):
    """Fill in the fields a reader left out and refuse any of the wrong shape."""
    if not isinstance(result.setdefault('summary', ''), str):
        raise ValueError('通読の結果の summary は、文章で返してください')
    for field in ('corrections', 'lines'):
        values = result.setdefault(field, {})
        if not isinstance(values, dict) or not all(
                key.isdecimal() and str(int(key)) == key and isinstance(value, str)
                for key, value in values.items()):
            raise ValueError(f'通読の結果の {field} は、行番号ごとの文字列で返してください')
    for field in ('join', 'break'):
        values = result.setdefault(field, [])
        if not isinstance(values, list) or not all(type(n) is int for n in values):
            raise ValueError(f'通読の結果の {field} は、行番号の配列で返してください')
    return result


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'verify':
        raise SystemExit('usage: local_reader.py verify FOLDER')
    raise SystemExit(verify(sys.argv[2]))
