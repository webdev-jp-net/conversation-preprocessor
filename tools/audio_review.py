"""公開中の文字起こしで聞き直しが必要な区間を原音と照合する。"""
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from improve import targets
from local_quality_review import output_version, recording_lock
from quality import check, gate, install_release, review_notes, rows, write_draft
from review import final_review, restore_notes, review_window, windows
from transcribe import has_video, save, spoken


def review(recording, listen):
    output = recording / 'output'
    version = output_version(output)
    metadata = json.loads((output / 'metadata.json').read_text())
    base = recording / metadata['initial']
    info = json.loads((base / 'processing.json').read_text())
    info['audio_only'] = True
    turns = rows(output / 'transcript.jsonl')
    anchors = json.loads((output / 'speakers.json').read_text())
    issues = check(base, output)
    # 仮の話者名に照合時刻がない場合、同じ名前の全発言が検査に挙がる。
    # 名前ごとに単独発話を一つ選び、個別に疑義がある発言は別途すべて聞く。
    listen = list(listen)
    representatives = {}
    for number in issues.pop('話者未確認', []):
        turn = turns[number - 1]
        if not spoken(turn):
            continue
        name = turn['speaker']
        if not name or name.startswith(('話者', 'Speaker')):
            listen.append(number)
            continue
        score = (not turn.get('overlap'), min(5, turn['end'] - turn['start']))
        if name not in representatives or score > representatives[name][0]:
            representatives[name] = (score, number)
    pending = {number for _, number in representatives.values()}
    pending.update(targets(issues, turns))
    pending.update(listen)
    handoff = [turn.copy() for turn in turns if turn.get('notes')]
    for number, turn in enumerate(turns, 1):
        if turn.get('notes') or turn.get('flags') or '［判別不明音］' in turn['text']:
            pending.add(number)
    if any(n < 1 or n > len(turns) for n in pending):
        raise ValueError('発言番号が文字起こしの範囲外です')
    if not pending:
        raise ValueError('自動抽出対象がありません。本文から照合する発言を --listen で指定してください')
    intervals = [(turns[n-1]['start'], turns[n-1]['end']) for n in sorted(pending)]
    issues['聞き直し'] = sorted(pending)
    with tempfile.TemporaryDirectory(dir=recording / 'work') as temp:
        folder = Path(temp)
        stage = folder / 'output'
        shutil.copytree(output, stage)
        heard = False
        for start, end in windows(info['duration'], intervals):
            answer = review_window(base, folder, info, turns, issues, start, end, False)
            if answer is None:
                raise RuntimeError(f'{start:g}〜{end:g}秒の原音を確認できません')
            heard = True
            anchors.update(answer.get('anchors', {}))
        if not heard:
            raise ValueError('録画内に照合可能な区間がありません')
        restore_notes(turns, handoff)
        write_draft(stage, turns)
        save(stage / 'speakers.json', anchors)
        if has_video(base):
            info['audio_only'] = False
            reviewed = final_review(stage, turns, info, folder)
            if reviewed != stage:
                summary = stage / 'summary.txt'
                if summary.is_file():
                    shutil.copyfile(summary, reviewed / summary.name)
                stage = reviewed
        review_notes(stage)
        if gate(base, stage):
            return 2
        metadata['audio_reviewed'] = True
        save(stage / 'metadata.json', metadata)
        if version != output_version(output):
            raise RuntimeError('音声判定中に文字起こしが更新されました')
        install_release(stage, output)
    print(output / 'transcript.md')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path)
    parser.add_argument('--listen', nargs='+', type=int, default=[], help='追加で聞き直す発言番号（1始まり）')
    args = parser.parse_args()
    recording = args.recording.resolve()
    if not (recording / 'output/metadata.json').is_file():
        parser.error('既存の文字起こしを指定してください')
    try:
        with recording_lock(recording):
            return review(recording, args.listen)
    except (OSError, RuntimeError, ValueError, KeyError, EOFError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
