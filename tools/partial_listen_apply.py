"""確かめた言葉と話者を、音声判定で確かめる1行だけに反映する。"""
import argparse
import json
from pathlib import Path

from evidence import check_parts, settle_speaker
from local_quality_review import revise_output
from quality import UNKNOWN_SOUND, needs_check, rows, validate_notes, write_draft
from speakers import prune_anchors
from transcribe import exit_on_signal, norm, save, spoken


def regroup(turns, selected, groups, a, b):
    """Apply boundaries heard in this clip using the packet's original line numbers."""
    replacements: dict[int, list[dict]] = {}
    for group in groups:
        ids, parts = group['lines'], group['parts']
        if (not isinstance(ids, list) or not ids or not isinstance(parts, list) or not parts
                or any(type(i) is not int or i not in selected or i in replacements for i in ids)
                or ids != list(range(ids[0], ids[-1]+1))):
            raise ValueError('再分割には今回の連続した発言番号が必要です')
        old = [selected[i] for i in ids]
        segment = old[0]['segment']
        if any(t.get('segment') != segment or not spoken(t) or t.get('screens')
               or not a <= t['start'] < t['end'] <= b for t in old):
            raise ValueError('同じ認識区間の、原音を確認できた通常発言だけを指定してください')
        lo, hi = old[0]['start'], max(t['end'] for t in old)
        fresh: list[dict] = []
        for part in parts:
            if (not isinstance(part, dict) or not {'start','end','text','speaker'} <= part.keys()
                    or part.keys() - {'start','end','text','speaker','overlap'}
                    or not isinstance(part['speaker'],str) or not isinstance(part['text'],str)
                    or not part['text'].strip() or not lo <= part['start'] < part['end'] <= hi):
                raise ValueError('再分割した発言の時刻・本文・話者を確認してください')
            if 'overlap' in part and type(part['overlap']) is not bool:
                raise ValueError('重なりは真偽値で指定してください')
            if fresh:
                prev = fresh[-1]
                if part['start'] < prev['start'] or (part['start'] < prev['end'] and not (
                        part.get('overlap') is True and part['speaker'] and prev['speaker']
                        and part['speaker'] != prev['speaker'])):
                    raise ValueError('再分割した発言の順序または重なりが不正です')
            fresh.append(dict(part, segment=segment, flags=[]))
        if fresh[0]['start'] != lo or max(t['end'] for t in fresh) != hi:
            raise ValueError('再分割の前後で対象の開始・終了時刻を維持してください')
        replacements[ids[0]] = fresh
        for i in ids[1:]:
            replacements[i] = []
    return [part for i,t in enumerate(turns,1) for part in replacements.get(i,[t])]


def replace(turns, line, parts):
    """指定行を parts に置き換えた発言一覧を返す。parts の外端は元の行の時刻と一致させる。空なら行を取り除く。"""
    if not 1 <= line <= len(turns):
        raise ValueError('発言番号が文字起こしの範囲外です')
    old = turns[line-1]
    if not needs_check(old):
        raise ValueError(f'{line}行目は、確かめる疑いのない行です')
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        raise ValueError('置き換える発言を配列で指定してください')
    if not parts:
        if old['text'] != UNKNOWN_SOUND:
            raise ValueError(f'取り除けるのは{UNKNOWN_SOUND}の行だけです')
        return turns[:line-1] + turns[line:]
    bare = [{k: v for k, v in p.items() if k != 'notes'} for p in parts]
    if any(not norm(str(p.get('text', ''))) or UNKNOWN_SOUND in str(p.get('text', ''))
           or len(str(p['text']).splitlines()) != 1 for p in bare):
        raise ValueError('聞き取った文字を1行で指定してください')
    screens = old.get('screens')
    plain = {key: value for key, value in old.items() if key != 'screens'}
    changed = regroup(turns, {line: plain}, [{'lines': [line], 'parts': bare}], old['start'], old['end'])
    # 声の識別と、直前の行とのつながりは、書き換えた後も先頭の発言に残す。
    changed[line-1].update({key: old[key] for key in ('voice', 'join_previous') if key in old})
    # 画像は、その時刻に話していた発言に付け直す。
    fresh = changed[line-1:line-1+len(parts)]
    for screen in screens or []:
        turn = next((t for t in fresh if screen['at'] < t['end']), fresh[-1])
        turn.setdefault('screens', []).append(screen)
    if old.get('overlap'):
        changed[line-1].setdefault('overlap', True)
    for turn, part in zip(changed[line-1:], parts):
        notes = part.get('notes', old.get('notes', []))
        validate_notes(notes)
        if notes:
            turn['notes'] = notes
    return changed


def keep_segments(old, fresh, windows):
    """続きをまとめた行が持つ認識区間を、書き換えた後の発言に時刻で振り分ける。"""
    spans = {w['id']: (w['start'], w['end']) for w in windows}
    for turn in fresh:
        # 区間の境目の発言が漏れないよう、検査と同じ0.3秒の幅を持たせる。
        found = [s for s in old['segments']
                 if spans[s][0]-.3 <= turn['end'] and turn['start'] <= spans[s][1]+.3]
        if found:
            turn['segment'], turn['segments'] = found[0], found


def apply(recording, line, parts):
    def edit(stage, base):
        turns = rows(stage/'transcript.jsonl')
        changed = replace(turns, line, parts)
        check_parts(base, turns, line, parts)
        if 'segments' in turns[line-1]:
            keep_segments(turns[line-1], changed[line-1:line-1+len(parts)], rows(base/'transcript.jsonl'))
        turns = changed
        for turn in turns[line-1:line-1+len(parts)]:
            settle_speaker(turn)
        write_draft(stage, turns)
        anchors = json.loads((stage/'speakers.json').read_text())
        for part in parts:
            if part['speaker']:
                anchors.setdefault(part['speaker'], [])
        prune_anchors(turns, anchors)
        save(stage/'speakers.json', anchors)

    code = revise_output(recording, edit)
    if not code:
        print('PARTIAL_LISTEN_APPLY OK', recording/'output/transcript.md', flush=True)
    return code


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
