"""声から拾った emote の候補が、欠けや取り違えなく残ることを確かめる。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import emote_listen
from emote_listen import groups, listen, validate


def turn(start, text='話します。', **extra):
    return dict(start=start, end=start+2, speaker='名前太郎', text=text, flags=[], **extra)


class EmoteListenTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root/'output').mkdir()
        (self.root/'work/initial').mkdir(parents=True)
        (self.root/'work/initial/processing.json').write_text(json.dumps(dict(duration=300, offset=1.5)))
        (self.root/'output/metadata.json').write_text(json.dumps(dict(initial='work/initial')))
        self.turns = [turn(0), turn(3, '［画面共有開始］', share='start'), turn(60), turn(70, '（笑）', emote='笑'),
                      turn(100, '［判別不明音］'), turn(200)]
        self.write()
        self.asked = []

    def write(self):
        (self.root/'output/transcript.jsonl').write_text(''.join(json.dumps(t)+'\n' for t in self.turns))

    def server(self, fail=()):
        test = self

        class Server:
            def complete_turn(self, thread, wav, instruction, schema, check):
                lines = [int(row.split(',')[0]) for row in instruction.split('終了秒）:\n')[1].splitlines()]
                test.asked.append((lines, instruction))
                if lines[0] in fail:
                    raise RuntimeError('接続できません')
                return check({'hits': [dict(id=lines[-1], emote='笑', strength='候補', cue='語尾が弾む')]})

            def close(self):
                pass
        return (patch.object(emote_listen, 'AppServer', Server), patch.object(emote_listen, 'start_thread', return_value='t'),
                patch.object(emote_listen, 'playback', return_value=b''))

    def listen(self, fail=()):
        a, b, c = self.server(fail)
        with a, b, c, patch('builtins.print'):
            return listen(self.root)

    def test_every_utterance_is_heard_once_in_order(self):
        self.assertEqual(groups(self.turns), [[1, 3], [4], [6]])

    def test_candidates_are_kept_apart_from_the_transcript(self):
        before = (self.root/'output/transcript.jsonl').read_bytes()
        path, hits = self.listen()
        self.assertEqual([(h['line'], h['start']) for h in hits], [(3, 60), (4, 70), (6, 200)])
        self.assertEqual((self.root/'output/transcript.jsonl').read_bytes(), before)
        self.assertIn('1, -1.50, 0.50', next(text for lines, text in self.asked if lines[0] == 1))
        self.assertNotIn('話します', ''.join(text for _, text in self.asked))

    def test_only_what_failed_is_heard_again(self):
        with self.assertRaisesRegex(RuntimeError, '1か所'):
            self.listen(fail=(4,))
        self.asked.clear()
        self.assertEqual(len(self.listen()[1]), 3)
        self.assertEqual([lines for lines, _ in self.asked], [[4]])
        self.turns[0]['text'] = '直しました。'
        self.write()
        self.asked.clear()
        self.listen()
        self.assertEqual(len(self.asked), 3)

    def test_two_signs_in_one_utterance_are_both_kept(self):
        hit = dict(id=1, emote='笑', strength='候補', cue='笑い息')
        self.assertEqual(validate({'hits': [hit]}, [1]), [hit])
        both = validate({'hits': [hit, dict(hit, emote='驚き', strength='明瞭', cue='跳ねる声'), dict(hit, id=9)]}, [1])
        self.assertEqual(both, [dict(id=1, emote='驚き', strength='明瞭', cue='驚き: 跳ねる声／笑: 笑い息')])
        for wrong in (dict(hit, emote='喜び'), dict(hit, cue=' ')):
            with self.assertRaises(ValueError):
                validate({'hits': [wrong]}, [1])


if __name__ == '__main__':
    unittest.main()
