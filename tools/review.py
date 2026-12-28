"""Local media exchange with the active Codex session during transcription."""
import json
import shutil
import subprocess
import sys
from pathlib import Path
from drive_media import media

from improve import targets, write_draft
from quality import screen_path, screen_note
from relisten import enhanced_dialogue, playback
from transcribe import AUDIO_JOIN, union, has_video, spoken


def windows(duration, intervals):
    for a,b in union(intervals,join=AUDIO_JOIN):
        left=max(0,round(a-.6,6))
        while a<b:
            end=min(round(a+21,6),b)
            yield left, min(duration,round(end+.6,6)) if end==b else end
            left=end
            a=end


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


def review_window(base, folder, info, turns, issues, a, b, enhanced):
    selected={i:t for i,t in enumerate(turns,1) if t['start']<b and t['end']>a}
    pending=set(targets(issues,turns))
    sound=folder/'audio.wav'
    video = not info.get("audio_only") and has_video(base)
    frame=folder/'frame.jpg'
    dialogue = None
    original = playback(base,[(a,b)])
    while True:
        if enhanced and dialogue is None:
            dialogue=enhanced_dialogue(base,info,a,b)
        sound.write_bytes(Path(dialogue['audio']).read_bytes() if enhanced and dialogue else original)
        if video:
            at=next((max(a,t['start']) for i,t in selected.items() if i in pending),(a+b)/2)
            frame.unlink(missing_ok=True)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-y','-ss',str(min(at+.4,(at+b)/2)),
                            '-i',media(info['source']),'-frames:v','1','-vf','scale=960:-2',str(frame)],check=True)
            if not frame.exists():
                raise RuntimeError('映像フレームなし')
        packet=dict(start=a,end=b,audio=str(sound),image=str(frame) if video else None,slow=False,enhanced=enhanced,
                    turns={i:[t['start'],t['end'],t['speaker'],t['text'],t.get('flags', [])] for i,t in selected.items()},
                    segments={i:t.get('segment') for i,t in selected.items() if spoken(t)},
                    speaker_hints={i:t['speaker_hint'] for i,t in selected.items() if t.get('speaker_hint')},
                    candidates={i:list(dict.fromkeys(v['text'] for v in t.get('alternatives',[]) if v['text']))
                                for i,t in selected.items() if i in pending})
        if info.get('supplement_notes'):
            packet['supplement_notes'] = {i:info['supplement_notes'][id(t)] for i,t in selected.items()
                                          if id(t) in info['supplement_notes']}
        if dialogue:
            packet['enhanced_dialogue']=dialogue
        print('CODEX_MEDIA '+json.dumps(packet,ensure_ascii=False),flush=True)
        line=sys.stdin.readline()
        if not line:
            raise RuntimeError('原音照合が中断されました')
        try:
            answer=json.loads(line)
        except json.JSONDecodeError:
            print('原音照合の応答を再送してください',flush=True)
            continue
        if answer.get('enhance') and not enhanced:
            enhanced=True
            continue
        if 'expand' in answer:
            ids = answer['expand']
            if (not isinstance(ids, list) or not ids or
                    any(type(i) is not int or i not in selected for i in ids)):
                print('表示中の発言番号を指定してください', flush=True)
                continue
            lo = min(a, *(selected[i]['start'] for i in ids))
            hi = max(b, *(selected[i]['end'] for i in ids))
            if lo < a or hi > b:
                return review_window(base,folder,info,turns,issues,lo,hi,False)
            continue
        if answer.get('replay'):
            enhanced=False
            continue
        if answer.get('audio_unavailable') is True and answer.get('start')==a:
            return None
        if answer.get('heard') is not True or answer.get('start')!=a:
            continue
        if answer.get('regroup'):
            try:
                if answer.get('edits') or answer.get('insert'):
                    raise ValueError('再分割は単独で指定してください')
                turns[:] = regroup(turns, selected, answer['regroup'], a, b)
            except (ValueError, TypeError, KeyError) as exc:
                print('再分割を再送してください', str(exc), flush=True)
                continue
        for key,edit in answer.get('edits',{}).items():
            t=selected[int(key)]
            if not edit.keys() <= {'speaker','text','flags','start','end','overlap'}:
                raise ValueError(key)
            t.update(edit)
        for extra in answer.get('insert',[]):
            if not a<=extra['start']<extra['end']<=b:
                raise ValueError('追加発言の時刻が照合範囲外です')
            turns.append(extra)
        turns.sort(key=lambda t:t['start'])
        return answer


def nameplate(info, at, folder):
    if info.get('audio_only'):
        raise ValueError('音声素材には画面がありません')
    if not 0 <= at < info["duration"]:
        raise ValueError("表示名の照合時刻が録画の範囲外です")
    image = folder / f"nameplate-{at}.png"
    image.unlink(missing_ok=True)
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-ss", str(at),
        "-i", media(info["source"]), "-frames:v", "1",
        str(image),
    ], check=True)
    if not image.is_file():
        raise RuntimeError("表示名のフレームを取得できません")
    return image


def final_review(draft, turns, info, folder):
    print('CODEX_FINAL ' + str(draft/'transcript.jsonl'), flush=True)
    previews = {item['at']: draft/screen_path(item)
                for turn in turns for item in turn.get('screens', [])}
    links = {}
    for line in sys.stdin:
        reply = json.loads(line)
        for at in reply.get('preview', []):
            if at not in previews:
                previews[at] = nameplate(info, at, folder)
            print(f'CODEX_SCREEN {at} {previews[at]}', flush=True)
        for key, images in reply.get('screens', {}).items():
            number = int(key)
            if not 1 <= number <= len(turns):
                raise ValueError('画面参照の発言番号が範囲外です')
            for item in images:
                screen_note(item, turns[number-1])
                if item['at'] not in previews:
                    raise ValueError('未確認の画面です')
            links[number] = images
        if not reply.get('done'):
            continue
        if not links:
            return draft
        result = folder/'draft'
        (result/'screens').mkdir(parents=True)
        for number, images in links.items():
            turns[number-1]['screens'] = sorted(images, key=lambda item: item['at'])
        for turn in turns:
            for item in turn.get('screens', []):
                path = screen_path(item)
                if not (result/path).exists():
                    shutil.copyfile(previews.get(item['at'], draft/path), result/path)
        shutil.copyfile(draft/'speakers.json', result/'speakers.json')
        write_draft(result, turns)
        return result
    raise RuntimeError('最終通読が中断されました')


def restore_notes(turns, handoff):
    for old in handoff:
        speech = [t for t in turns if spoken(t)]
        if not speech:
            raise ValueError('申し送りに対応する発話がありません')
        turn = max(speech, key=lambda t: (
            min(old['end'], t['end']) - max(old['start'], t['start']),
            -abs(old['start'] - t['start'])))
        notes = list(turn.get('notes', []))
        for note in old['notes']:
            if note not in notes:
                notes.append(note)
        turn['notes'] = notes
