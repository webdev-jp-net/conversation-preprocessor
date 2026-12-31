"""反応の種類と、本文にある反応の表記の扱い。"""

# 顔も声も確かめられない読み手に、この一語とセリフだけで伝わる意味にする。
EMOTES = {
    '笑': '声や顔が笑っている',
    '爆笑': '声だけでなく、見た目でも分かるほど大きく笑っている',
    '驚き': '思いがけないことに反応している',
    '難色': '話や案に、気が進まない、賛成しかねる',
    '思案': '考えを巡らせている',
}
# 本文に書く表記。思案は emote だけで表す。
REACTIONS = tuple(f'（{emote}）' for emote in EMOTES if emote != '思案')


def isolated(turn):
    """発言を伴わない反応だけの行かどうか。認識した区間に由来する行は発言として扱う。"""
    return turn['text'].strip() in REACTIONS and 'segment' not in turn


def written(text):
    """本文に書かれた反応の表記を、出てくる順の値にする。"""
    found = sorted((text.index(label), label.strip('（）')) for label in REACTIONS if label in text)
    return [emote for _, emote in found]


def valid(turn):
    """emote は、重複のない値を1つ以上持つ配列。爆笑に笑を重ねない。表記だけの行では表記と同じ1つにする。"""
    emotes = turn['emote']
    return (isinstance(emotes, list) and bool(emotes) and all(isinstance(e, str) and e in EMOTES for e in emotes)
            and len(set(emotes)) == len(emotes) and not {'笑', '爆笑'} <= set(emotes)
            and (turn['text'].strip() not in REACTIONS or emotes == written(turn['text'])))


def mark_emotes(turns):
    """本文に反応の表記がある行に emote を付ける。表記だけの行では表記に合わせる。爆笑がある行の笑は外す。"""
    for turn in turns:
        emotes = written(turn['text'])
        if emotes and ('emote' not in turn or turn['text'].strip() in REACTIONS):
            turn['emote'] = emotes
        if '爆笑' in (turn.get('emote') or []):
            turn['emote'] = [emote for emote in turn['emote'] if emote != '笑']
