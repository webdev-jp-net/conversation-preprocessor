"""Release an overview packet to its assigned non-Astra Codex child thread."""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID


def worker_model(sessions, thread, parent):
    thread = str(UUID(thread))
    matches = list(sessions.glob(f'*/*/*/*-{thread}.jsonl'))
    if len(matches) != 1:
        raise ValueError('画像担当の実行ログを特定できません')
    model = None
    with matches[0].open() as log:
        metadata = json.loads(next(log))['payload']
        source = metadata.get('source')
        spawn = source.get('subagent', {}).get('thread_spawn', {}) if isinstance(source, dict) else {}
        if metadata.get('id') != thread or not parent or spawn.get('parent_thread_id') != parent:
            raise ValueError('今回のセッションの子エージェントを指定してください')
        for line in log:
            if '"turn_context"' in line:
                record = json.loads(line)
                if record['type'] == 'turn_context':
                    model = record['payload'].get('model')
    if not model or 'astra' in model.lower():
        raise ValueError('概観画像には Astra 以外の担当が必要です')
    return model


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('packet', type=Path)
    args = parser.parse_args()
    packet = json.loads(args.packet.read_text())
    thread = os.environ.get('CODEX_THREAD_ID', '')
    sessions = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))/'sessions'
    worker_model(sessions, thread, packet['parent'])
    print(json.dumps(packet['frames'], ensure_ascii=False))
    receipt = args.packet.with_suffix('.receipt')
    receipt.write_text(thread)
