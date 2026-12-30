"""反応の種類と、本文にある反応の表記の扱い。"""

EMOTES = ('笑', '爆笑', '驚き', '難色')
REACTIONS = tuple(f'（{emote}）' for emote in EMOTES)


def isolated(turn):
    """発言を伴わない反応だけの行かどうか。認識した区間に由来する行は発言として扱う。"""
    return turn['text'].strip() in REACTIONS and 'segment' not in turn


def mark_emotes(turns):
    """本文に反応の表記がある行に emote を付ける。表記だけの行では表記に合わせる。"""
    for turn in turns:
        emote = next((e for e in EMOTES if f'（{e}）' in turn['text']), None)
        if emote and ('emote' not in turn or turn['text'].strip() in REACTIONS):
            turn['emote'] = emote
