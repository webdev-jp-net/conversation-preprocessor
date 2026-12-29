"""部分聞き取りで得た音を、指定した「［判別不明音］」の1行だけに反映する。"""
import argparse
import json
import shutil
import tempfile
from pathlib import Path

from local_quality_review import output_version, recording_lock
from quality import UNKNOWN_SOUND, gate, install_release, rows, validate_notes, write_draft
from review import regroup
from transcribe import exit_on_signal, norm, save


def replace(turns, line, parts):
    """指定行を parts に置き換えた発言一覧を返す。parts の外端は元の行の時刻と一致させる。空なら行を取り除く。"""
    if not 1 <= line <= len(turns):
        raise ValueError('発言番号が文字起こしの範囲外です')
    if turns[line-1]['text'] != UNKNOWN_SOUND:
        raise ValueError(f'{line}行目は{UNKNOWN_SOUND}ではありません')
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        raise ValueError('置き換える発言を配列で指定してください')
    if not parts:
        return turns[:line-1] + turns[line:]
    old = turns[line-1]
    bare = [{k: v for k, v in p.items() if k != 'notes'} for p in parts]
    if any(not norm(str(p.get('text', ''))) or UNKNOWN_SOUND in str(p.get('text', ''))
           or len(str(p['text']).splitlines()) != 1 for p in bare):
        raise ValueError('聞き取った文字を1行で指定してください')
    changed = regroup(turns, {line: old}, [{'lines': [line], 'parts': bare}], old['start'], old['end'])
    for turn, part in zip(changed[line-1:], parts):
        notes = part.get('notes', old.get('notes', []))
        validate_notes(notes)
        if notes:
            turn['notes'] = notes
    return changed


def apply(recording, line, parts):
    output = recording/'output'
    with recording_lock(recording):
        version = output_version(output)
        metadata = json.loads((output/'metadata.json').read_text())
        base = recording/metadata['initial']
        with tempfile.TemporaryDirectory(dir=base.parent) as temporary:
            stage = Path(temporary)/'output'
            shutil.copytree(output, stage)
            turns = replace(rows(stage/'transcript.jsonl'), line, parts)
            write_draft(stage, turns)
            anchors = json.loads((stage/'speakers.json').read_text())
            for part in parts:
                if part['speaker']:
                    anchors.setdefault(part['speaker'], [])
            save(stage/'speakers.json', anchors)
            code = gate(base, stage, local_only=not metadata.get('audio_reviewed'))
            if code:
                return code
            if output_version(output) != version:
                raise RuntimeError('実行中に成果物が別の処理で更新されました')
            install_release(stage, output)
    print('PARTIAL_LISTEN_APPLY OK', output/'transcript.md', flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    parser.add_argument('line', type=int, help='transcript.jsonl の1始まりの行番号')
    parser.add_argument('parts', help='置き換える発言の JSON 配列。start、end、speaker、text、任意で overlap、notes。物音と無音は [] で行を取り除く')
    args = parser.parse_args()
    exit_on_signal()
    try:
        return apply(args.recording.resolve(), args.line, json.loads(args.parts))
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
