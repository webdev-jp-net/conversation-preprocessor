"""音声判定の最後。音で確かめる疑いが残る行を示し、残っていなければ音声判定済にする。"""
import argparse
import json
from pathlib import Path

from evidence import totals
from local_quality_review import revise_output
from quality import PENDING_READ, UNKNOWN_SOUND, needs_check, open_notes, rewritten, rows
from speaker_look import look
from speakers import recording_tracks, surroundings, voice_owners
from transcribe import has_video, save, spoken


def remaining(base, turns):
    waiting = [(number, turn) for number, turn in enumerate(turns, 1) if needs_check(turn)]
    if not waiting:
        return []
    spans, owners = recording_tracks(base), voice_owners(turns)
    return [dict(line=number, start=turn['start'], end=turn['end'], speaker=turn['speaker'], text=turn['text'],
                 flags=turn.get('flags', []), notes=open_notes(turn),
                 **({'screen': str(look(base, turn))} if spoken(turn) and not turn['speaker'] and has_video(base) else {}),
                 **surroundings(turns, number, spans, owners))
            for number, turn in waiting]


def cost(base):
    """Say in one line how much of the original sound was needed, and list what was heard on request."""
    t = totals(base)
    line = (f"AUDIO_REVIEW 原音 {t['places']}か所 Astra {t['calls']}回"
            f"（形式不正の再試行 {t['retries']}回、応答を失った分 {t['lost']}回） 台帳から {t['reused']}回"
            f" / 読みの一致 {t['match']}/{t['match']+t['again']} / 聞かずに確定 {t['context']}行"
            f" / 話者の聞き分け {t['voices']}回 / 依頼による聞き取り {len(t['requests'])}件")
    return '\n'.join([line, *(f'AUDIO_REVIEW 依頼: {request}' for request in t['requests'])])


def review(recording):
    base = recording/json.loads((recording/'output/metadata.json').read_text())['initial']
    turns = rows(recording/'output/transcript.jsonl')
    unknown = sum(turn['text'] == UNKNOWN_SOUND for turn in turns)
    if unknown:
        raise ValueError(f'{UNKNOWN_SOUND}が{unknown}件あります。音声判定の1から始めてください（tools/partial_listen_all.py）')
    if json.loads((recording/'output/metadata.json').read_text()).get(PENDING_READ):
        raise ValueError('言葉を入れた後の通読が済んでいません。先に通読改善を行ってください')
    if rewritten(recording/'output'):
        print('AUDIO_REVIEW 注意: この文字起こしは、決められたコマンド以外で書き換えられています', flush=True)
    waiting = remaining(base, turns)
    if waiting:
        for item in waiting:
            print('AUDIO_REVIEW', json.dumps(item, ensure_ascii=False))
        print(f'AUDIO_REVIEW 残り{len(waiting)}件。行番号がずれないよう、後ろの行から1行ずつ確かめてください', flush=True)
        return 2

    def finish(stage, base):
        metadata = json.loads((stage/'metadata.json').read_text())
        save(stage/'metadata.json', dict(metadata, audio_reviewed=True))

    code = revise_output(recording, finish)
    if not code:
        print(cost(base))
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
