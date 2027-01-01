"""Send the fixed read-through instructions to a finished transcript."""
import argparse
import json
import shutil
import tempfile
from pathlib import Path

import local_reader
from local_quality_review import output_version, recording_lock
from local_review import read_through
from quality import PENDING_READ, gate, install_release, review_notes, rows, write_draft
from supplement import read_text, supplied
from transcribe import save


def supplement_text(recording):
    path = supplied(recording/'source/recording.mp4')
    try:
        return read_text(path) if path else ''
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        print('補助書き起こしを読み取れないため、使わずに続行します', type(exc).__name__, flush=True)
        return ''


def main():
    parser = argparse.ArgumentParser(description='通読改善: できあがった文字起こしの全体を通読して直す')
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    recording = parser.parse_args().recording.resolve()
    output = recording/'output'
    if not (output/'metadata.json').is_file():
        parser.error('文字起こしを指定してください')
    base = recording/json.loads((output/'metadata.json').read_text())['initial']
    if not (base/'processing.json').is_file():
        parser.error('一次認識データがありません')
    try:
        local_reader.ready()
        with recording_lock(recording):
            version = output_version(output)
            with tempfile.TemporaryDirectory(dir=base.parent) as temp:
                draft = Path(temp)/'output'
                shutil.copytree(output, draft)
                turns = rows(draft/'transcript.jsonl')
                summary = read_through(turns, Path(temp)/'reader', recording.parent/'dictionary.tsv',
                                       supplement_text(recording))
                (draft/'summary.txt').write_text(summary+'\n', encoding='utf-8')
                anchors = json.loads((draft/'speakers.json').read_text())
                spans = {}
                for t in turns:
                    if t.get('speaker'):
                        spans.setdefault(t['speaker'], []).append((t['start'], t['end']))
                anchors = {name: [at for at in anchors.get(name, []) if any(a <= at <= b for a, b in spans[name])]
                           for name in spans if name in anchors or any(
                               t.get('speaker_hint') and t['speaker'] == name for t in turns)}
                (draft/'speakers.json').write_text(json.dumps(anchors, ensure_ascii=False)+'\n')
                write_draft(draft, turns)
                review_notes(base, draft)
                metadata = json.loads((draft/'metadata.json').read_text())
                if metadata.pop(PENDING_READ, None):
                    save(draft/'metadata.json', metadata)
                if gate(base, draft, None, local_only=True):
                    raise RuntimeError('機械検査に合格しなかったため、既存の成果物を維持します')
                if output_version(output) != version:
                    raise RuntimeError('実行中に成果物が別の処理で更新されました')
                install_release(draft, output)
    except EOFError:
        print('LOCAL_READ_THROUGH 中止 出力前の確認に応答がなかったため、既存の成果物を維持します', flush=True)
        return 2
    except RuntimeError as exc:
        print('LOCAL_READ_THROUGH 中止', str(exc), flush=True)
        return 2
    print('LOCAL_READ_THROUGH OK', output, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
