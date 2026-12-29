"""音で確かめる疑いが残る行を示し、残っていなければ音声判定済にする。"""
import argparse
import json
from pathlib import Path

from local_quality_review import revise_output
from quality import UNKNOWN_SOUND, needs_check, open_notes, rows
from speakers import recording_tracks, voice_owners, voices_in
from transcribe import save


def remaining(base, turns):
    waiting = [(number, turn) for number, turn in enumerate(turns, 1) if needs_check(turn)]
    if not waiting:
        return []
    # 言葉のない行を先に埋める。埋めた本文を通読すると、残りの疑いの多くは文脈で決まる。
    waiting = [(number, turn) for number, turn in waiting if turn['text'] == UNKNOWN_SOUND] or waiting
    spans, owners = recording_tracks(base), voice_owners(turns)
    return [dict(line=number, start=turn['start'], end=turn['end'], speaker=turn['speaker'], text=turn['text'],
                 voices=voices_in(turn, spans, owners), flags=turn.get('flags', []), notes=open_notes(turn))
            for number, turn in waiting]


def review(recording):
    base = recording/json.loads((recording/'output/metadata.json').read_text())['initial']
    waiting = remaining(base, rows(recording/'output/transcript.jsonl'))
    if waiting:
        for item in waiting:
            print('AUDIO_REVIEW', json.dumps(item, ensure_ascii=False))
        print(f'AUDIO_REVIEW 残り{len(waiting)}件。行番号がずれないよう、後ろの行から1行ずつ確かめてください')
        if waiting[0]['text'] == UNKNOWN_SOUND:
            print('AUDIO_REVIEW 全部を言葉に置き換えたら、通読改善を実行してから、もう一度このコマンドを実行してください', flush=True)
        return 2

    def finish(stage, base):
        metadata = json.loads((stage/'metadata.json').read_text())
        save(stage/'metadata.json', dict(metadata, audio_reviewed=True))

    code = revise_output(recording, finish)
    if not code:
        print('AUDIO_REVIEW OK', recording/'output/transcript.md', flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path, help='録画の保存ディレクトリ')
    recording = parser.parse_args().recording.resolve()
    try:
        return review(recording)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
