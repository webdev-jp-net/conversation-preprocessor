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
        self.turns = [turn(0, emote='驚き'), dict(turn(1.2, '［画面共有開始］', share='start'), end=1.3),
                      *(turn(n) for n in range(2, 10)), turn(12, '（笑）')]
        write_draft(output, self.turns)
        self.strengths = ['候補']*10
        self.hits = [dict(line=0, start=t['start'], speaker=t['speaker'], emote='笑', strength=s, cue='語尾が弾む')
                     for t, s in zip([t for t in self.turns if not t.get('share')], self.strengths)]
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
        for wrong in ({'1': {'emote': '笑'}}, {str(n): {'emote': None} for n in lines},
                      {str(n): {'emote': '喜び'} for n in lines}):
            self.assertIn('再送', self.command(wrong))
        second = self.command({**{str(n): {'emote': '難色'} for n in lines[1:]}, '1': {'emote': None, 'why': '真顔'}})
        self.assertIn('EMOTE_REVIEW 7-9/9', second)
        self.assertEqual([t.get('emote') for t in self.saved()][:2], ['驚き', None])
        self.assertIn('EMOTE_REVIEW OK', self.command({str(n): {'emote': '笑'} for n in (8, 9, 10)}))
        self.assertEqual([t.get('emote') for t in self.saved()], [None, None, *['難色']*5, *['笑']*4])
        self.assertTrue(json.loads((self.root/'output/metadata.json').read_text())['reactions_reviewed'])
        self.assertFalse((self.root/'work/emote').exists())

    def test_images_are_used_only_where_they_decide(self):
        self.hits[2].update(emote='笑', strength='明瞭')
        self.hits[3].update(emote='思案')
        self.hits[4].update(emote='思案', cue='思案: 低く伸びる／笑: 弾む')
        self.hits = self.hits[2:5]
        text = self.command()
        self.assertIn('EMOTE_REVIEW 1-1/2 画像なし', text)
        self.assertNotIn('左から時刻順', text)
        line = json.loads(text.splitlines()[1].split(' ', 1)[1])['line']
        image = self.command({str(line): {'emote': '思案'}})
        self.assertIn('page-000.png', image)
        self.command({str(line+1): {'emote': '驚き'}})
        self.assertEqual([t.get('emote') for t in self.saved()[line-2:line+1]], ['笑', '思案', '驚き'])

    def test_changed_transcript_stops_the_review(self):
        self.command()
        write_draft(self.root/'output', self.turns[3:])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.command({'1': {'emote': '笑'}})

    def test_without_video_only_clear_voices_are_kept(self):
        for hit in self.hits[1::2]:
            hit['strength'] = '明瞭'
        with patch.object(emote_review, 'has_video', return_value=False):
            self.assertIn('EMOTE_REVIEW OK', self.command())
        self.assertEqual([t.get('emote') for t in self.saved()],
                         [None, None, '笑', None, '笑', None, '笑', None, '笑', None, '笑'])


if __name__ == '__main__':
    unittest.main()
