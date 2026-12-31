"""声の候補と画像の突き合わせが、順番どおりに進み、答えだけが反映されることを確かめる。"""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import emote_review
from emote_review import main
from quality import rows, write_draft


def sign(emote='笑', strength='候補'):
    return dict(emote=emote, strength=strength, cue='声の特徴')


def turn(start, text='話します。', **extra):
    return dict(segment=0, start=start, end=start+1, speaker='名前太郎', text=text, flags=[], **extra)


class EmoteReviewTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        base, output = self.root/'work/initial', self.root/'output'
        (base/'evidence').mkdir(parents=True)
        output.mkdir()
        video = self.root/'sample.mp4'
        # 右4分の1の中央だけが白い、画面共有中の配置。
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'color=black:s=320x180:r=10:d=20,drawbox=x=240:y=68:w=80:h=45:color=white:t=fill',
                        '-pix_fmt', 'yuv420p', str(video)], check=True)
        (base/'processing.json').write_text(json.dumps(dict(source=str(video), duration=20, offset=0)))
        (output/'metadata.json').write_text(json.dumps(dict(initial='work/initial', reactions_reviewed=False)))
        (output/'speakers.json').write_text('{}')
        self.turns = [turn(0, emote=['驚き']), dict(turn(1.2, '［画面共有開始］', share='start'), end=1.3),
                      *(turn(n) for n in range(2, 10)), turn(12, '（笑）')]
        write_draft(output, self.turns)
        self.hits = [dict(line=0, start=t['start'], speaker=t['speaker'], signs=[sign()])
                     for t in self.turns if not t.get('share')]
        for patcher in (patch.object(emote_review, 'listen', side_effect=lambda recording: self.listened()),
                        patch('local_quality_review.gate', return_value=0), patch.object(emote_review, 'exit_on_signal')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def listened(self):
        (self.root/'work/emote').mkdir(exist_ok=True)
        (self.root/'work/emote/heard.json').touch()
        return None, self.hits

    def command(self, answer=None):
        out = io.StringIO()
        extra = [] if answer is None else ['--answer', json.dumps(answer)]
        with contextlib.redirect_stdout(out), patch('sys.argv', ['x', str(self.root), *extra]):
            self.assertEqual(main(), 0)
        return out.getvalue()

    def saved(self):
        return rows(self.root/'output/transcript.jsonl')

    def test_only_answers_reach_the_transcript_and_nothing_remains(self):
        first = self.command()
        self.assertIn('EMOTE_REVIEW 1-6/9', first)
        self.assertNotIn('（笑）', first.split('6段目')[0])
        self.assertIn('- 思案: 考えを巡らせている', first)
        row = json.loads(first.splitlines()[2].split(' ', 1)[1])
        self.assertEqual((row['line'], row['before'], len(row['after'])), (3, ['名前太郎「話します。」'], 2))
        page = Path(first.splitlines()[0].split()[-1])
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(page), '-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1'])
        width = len(raw)//(6*139)
        self.assertLess(raw[60*width+60], 60)  # 共有前は全画面を縮めるので、左側は黒い
        self.assertGreater(raw[(139+60)*width+60], 200)  # 共有中は話している人だけを切り抜く
        lines = [1, 3, 4, 5, 6, 7]
        for wrong in ({'1': {'emote': ['笑']}}, {str(n): {'emote': None} for n in lines},
                      *({str(n): {'emote': emote} for n in lines} for emote in ('笑', [], ['喜び'], ['笑', '笑'], ['笑', '爆笑']))):
            self.assertIn('再送', self.command(wrong))
        second = self.command({**{str(n): {'emote': ['笑', '難色']} for n in lines[1:]}, '1': {'emote': None, 'why': '真顔'}})
        self.assertIn('EMOTE_REVIEW 7-9/9', second)
        self.assertEqual([t.get('emote') for t in self.saved()][:2], [['驚き'], None])
        self.assertIn('EMOTE_REVIEW OK', self.command({str(n): {'emote': ['笑']} for n in (8, 9, 10)}))
        self.assertEqual([t.get('emote') for t in self.saved()], [None, None, *[['笑', '難色']]*5, *[['笑']]*4])
        self.hits = self.hits[1:2]  # 聞き直しで挙がらなかった発言の値は残り、見て外した値だけが消える
        self.command()
        self.command({'3': {'emote': None, 'why': '真顔'}})
        self.assertEqual([t.get('emote') for t in self.saved()], [None, None, None, *[['笑', '難色']]*4, *[['笑']]*4])
        self.assertTrue(json.loads((self.root/'output/metadata.json').read_text())['reactions_reviewed'])
        self.assertFalse((self.root/'work/emote').exists())

    def test_images_are_used_only_where_they_decide(self):
        self.hits[2]['signs'] = [sign(), sign('笑', '明瞭')]
        self.hits[3]['signs'] = [sign('思案')]
        self.hits[4]['signs'] = [sign('思案'), sign('笑')]
        self.hits = self.hits[2:5]
        text = self.command()
        self.assertIn('EMOTE_REVIEW 1-1/2 画像なし', text)
        self.assertNotIn('左から時刻順', text)
        line = json.loads(text.splitlines()[1].split(' ', 1)[1])['line']
        image = self.command({str(line): {'emote': ['思案']}})
        self.assertIn('page-000.png', image)
        self.command({str(line+1): {'emote': ['思案', '笑']}})
        self.assertEqual([t.get('emote') for t in self.saved()[line-2:line+1]], [['笑'], ['思案'], ['思案', '笑']])

    def test_a_written_reaction_is_kept_beside_what_is_judged(self):
        self.turns[2]['text'] = '例文（笑）の続き。'
        write_draft(self.root/'output', self.turns)
        self.hits = [dict(self.hits[1], signs=[sign()])]
        self.assertIn('EMOTE_REVIEW OK', self.command())
        self.hits = [dict(self.hits[0], signs=[sign(), sign('難色')])]
        self.command()
        self.command({'3': {'emote': ['難色']}})
        self.assertEqual(self.saved()[2]['emote'], ['笑', '難色'])

    def test_a_clear_laugh_does_not_replace_earlier_values_unseen(self):
        before = {3: ['笑', '思案'], 4: ['爆笑'], 5: ['笑']}
        write_draft(self.root/'output', [dict(t, emote=before[n]) if n in before else dict(t, emote=[]) if n == 1 else t
                                         for n, t in enumerate(self.turns, 1)])
        for hit in self.hits:
            hit['signs'] = [sign('笑', '明瞭')]
        shown = [json.loads(line.split(' ', 1)[1]) for line in self.command().splitlines() if '段目 {' in line]
        self.assertEqual([(row['line'], row['now']) for row in shown], [(3, ['笑', '思案']), (4, ['爆笑'])])
        self.command({'3': {'emote': ['笑', '思案']}, '4': {'emote': ['笑']}})  # 残すことも、直すこともできる
        self.assertEqual([t.get('emote') for t in self.saved()][2:6], [['笑', '思案'], ['笑'], ['笑'], ['笑']])

    def test_restore_returns_only_the_named_values(self):
        saved = self.root/'saved'
        saved.mkdir()
        kept = [dict(t, emote=['驚き', '難色']) if n in (3, 4) else t for n, t in enumerate(self.turns, 1)]
        write_draft(saved, kept)

        def run(*lines):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    patch('sys.argv', ['x', str(self.root), '--restore', str(saved), '--lines', *map(str, lines)]):
                return main()
        for wrong in ((1,), (5,), (99,), ()):  # すでに控えと同じ値、控えに値がない、行がない、行を指定しない
            with self.assertRaises(SystemExit):
                run(*wrong)
        self.assertEqual(run(3), 0)
        self.assertEqual([t.get('emote') for t in self.saved()][2:4], [['驚き', '難色'], None])
        write_draft(saved, [dict(t, emote=['難色', '笑']) if n == 3 else t for n, t in enumerate(kept, 1)])

        def replace(value):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    patch('sys.argv', ['x', str(self.root), '--restore', str(saved), '--replace', json.dumps(value)]):
                return main()
        with self.assertRaises(SystemExit):
            run(3)  # 行番号だけでは、今ある値を置き換えない
        for wrong in ({'3': '別の文。'}, ['3'], {'x': '話します。'}, {}):
            with self.assertRaises(SystemExit):
                replace(wrong)
        self.assertEqual(self.saved()[2]['emote'], ['驚き', '難色'])
        self.assertEqual(replace({'3': self.turns[2]['text']}), 0)
        self.assertEqual([t.get('emote') for t in self.saved()][2:4], [['難色', '笑'], None])
        write_draft(saved, [dict(t, text='別の文。') for t in kept])
        with self.assertRaises(SystemExit):
            run(4)

    def test_a_big_laugh_replaces_the_written_laugh(self):
        self.turns[2]['text'] = self.turns[3]['text'] = '話します。（笑）'
        write_draft(self.root/'output', self.turns)
        for hit in self.hits[1:3]:
            hit['signs'] = [sign('爆笑')]
        self.hits[3:] = []
        self.hits[0]['signs'] = [sign('驚き')]
        self.command()
        self.command({'1': {'emote': ['驚き']}, '3': {'emote': ['爆笑']}, '4': {'emote': ['驚き', '爆笑']}})
        self.assertEqual([t.get('emote') for t in self.saved()][2:4], [['爆笑'], ['驚き', '爆笑']])

    def test_changed_transcript_stops_the_review(self):
        self.command()
        write_draft(self.root/'output', self.turns[3:])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.command({'1': {'emote': ['笑']}})

    def test_without_video_only_clear_voices_are_kept(self):
        for hit in self.hits[1::2]:
            hit['signs'] = [sign('驚き', '明瞭'), sign('難色'), sign('笑', '明瞭')]
        with patch.object(emote_review, 'has_video', return_value=False):
            self.assertIn('EMOTE_REVIEW OK', self.command())
        self.assertEqual([t.get('emote') for t in self.saved()],
                         [None, None, *[['驚き', '笑'], None]*4, ['笑']])


if __name__ == '__main__':
    unittest.main()
