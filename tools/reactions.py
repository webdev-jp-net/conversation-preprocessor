"""Reaction labels and how confirmed reactions join the transcript."""

REACTIONS = ('（笑）', '（爆笑）', '（驚き）', '（難色）')


def merge(turns, reactions, anchors):
    """Keep isolated reactions even outside a detected speech interval."""
    for item in reactions:
        name = item['speaker']
        matches = [t for t in turns if t['speaker'] == name and item['text'] in t['text']
                   and t['start'] < item['end'] and t['end'] > item['start']]
        if not matches:
            turn = dict(start=item['start'], end=item['end'], speaker=name,
                        text=item['text'], reaction=True, flags=[])
            turns.append(turn)
            matches.append(turn)
        if (name and 'anchor' in item and name not in anchors
                and any(t['start'] <= item['anchor'] < t['end'] for t in matches)
                and not any(item['anchor'] in times for times in anchors.values())):
            anchors[name] = [item['anchor']]
    turns.sort(key=lambda t: t['start'])
