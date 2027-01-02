"""できあがった文字起こしの行を直すコマンドが、共通で使う処理。"""
import json
import os
from datetime import datetime

from speakers import prune_anchors
from transcribe import save, spoken

LOG = 'work/fix_line.jsonl'  # いつ、何のために、どの行をどう直したか


def append_log(recording, why, **entry):
    with (recording/LOG).open('a', encoding='utf-8') as log:
        log.write(json.dumps(dict(at=datetime.now().astimezone().isoformat(timespec='seconds'),
                                  why=why, **entry), ensure_ascii=False)+'\n')
        log.flush()
        os.fsync(log.fileno())


def mark_overlap(turns, turn):
    """turn と、別の人の発言が重なっていれば、後から始まる行に印を付ける。"""
    if not spoken(turn):
        return
    at = next(i for i, t in enumerate(turns) if t is turn)
    for i, other in enumerate(turns):
        if (other is not turn and spoken(other) and other['speaker'] != turn['speaker']
                and other['start'] < turn['end'] and turn['start'] < other['end']):
            (turn if i < at else other)['overlap'] = True


def insert(turns, turn):
    """時刻順の位置に行を差し込み、差し込んだ位置を返す。"""
    at = next((i for i, t in enumerate(turns) if t['start'] > turn['start']), len(turns))
    turns.insert(at, turn)
    mark_overlap(turns, turn)
    return at


def own_overlap(turns, turn):
    """同じ人の別の発言で、turn と時刻が重なるものを返す。"""
    return next((t for t in turns if t is not turn and spoken(t) and t['speaker'] == turn['speaker']
                 and t['start'] < turn['end'] and turn['start'] < t['end']), None)


def save_speakers(stage, turns, names):
    """話者の一覧に名前を加え、照合時刻を今の行に合わせる。"""
    path = stage/'speakers.json'
    anchors = json.loads(path.read_text())
    for name in names:
        if name:
            anchors.setdefault(name, [])
    prune_anchors(turns, anchors)
    save(path, anchors)


def place_screens(fresh, screens):
    """画像を、その時刻に話していた発言に付け直す。"""
    for screen in screens:
        turn = next((t for t in fresh if screen['at'] < t['end']), fresh[-1])
        turn.setdefault('screens', []).append(screen)


def keep_segments(old, fresh, windows):
    """続きをまとめた行が持つ認識区間を、書き換えた後の発言に時刻で振り分ける。"""
    spans = {w['id']: (w['start'], w['end']) for w in windows}
    for turn in fresh:
        # 区間の境目の発言が漏れないよう、検査と同じ0.3秒の幅を持たせる。
        found = [s for s in old['segments'] if s is not None
                 and spans[s][0]-.3 <= turn['end'] and turn['start'] <= spans[s][1]+.3]
        if found:
            turn['segment'], turn['segments'] = found[0], found
