"""画面共有の区間を画像で絞り込み、印を本文に入れる流れを確認する。"""
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import screen_share
from screen_share import HEIGHT, LINE, WIDTH, ZOOM, apply, judge, main, place
from quality import rows, write_draft

FOLDER = tempfile.TemporaryDirectory()
VIDEOS: dict = {}


def tearDownModule():
    FOLDER.cleanup()


def recorded(duration, *shares):
    """共有中だけ白くなる合成動画。"""
    key = duration, shares
    if key not in VIDEOS:
        path = Path(FOLDER.name)/f'{len(VIDEOS)}.mp4'
        boxes = ''.join(f",drawbox=t=fill:color=white:enable='gte(t,{a})*lt(t,{b})'" for a, b in shares)
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        f'color=black:s=160x90:r=20:d={duration}{boxes}', '-pix_fmt', 'yuv420p', str(path)], check=True)
        VIDEOS[key] = path
    return VIDEOS[key]


class Agent:
    """標準出力の依頼を読み、画像は実際の明るさで答える。wrong の返答を先に送る。"""
    def __init__(self, marks=None, wrong=()):
        self.out = io.StringIO()
        self.marks, self.wrong = marks, list(wrong)
        self.images = []

    def image(self, packet):
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', packet['path'], '-f', 'rawvideo',
                                       '-pix_fmt', 'gray', 'pipe:1'])
        width = (10*(WIDTH+LINE)+LINE)*ZOOM
        spans = []
        for n in range(packet['cells']):
            y, x = n//10*(HEIGHT+LINE)+LINE+HEIGHT//2, n % 10*(WIDTH+LINE)+LINE+WIDTH//2
            if raw[(y*width+x)*ZOOM] > 128:
                if spans and spans[-1][1] == n:
                    spans[-1][1] = n+1
                else:
                    spans.append([n+1, n+1])
        return {'shared': spans}

    def readline(self):
        lines = self.out.getvalue().splitlines()
        if len(self.reasons()) > 10:
            raise AssertionError(self.reasons()[-1])
        label = next(line for line in reversed(lines) if line.startswith(('SCREEN_SHARE_IMAGE', 'SCREEN_SHARE_TEXT')))
        kind = 'image' if label.startswith('SCREEN_SHARE_IMAGE') else 'text'
        if kind == 'image':
            packet = json.loads(label.split(' ', 1)[1])
            if packet not in self.images:
                self.images.append(packet)
        last = any(line.startswith('SCREEN_SHARE_CHANGES') for line in lines)
        stage = f'image{len(self.images)}' if kind == 'image' else 'last' if last else 'page'
        if self.wrong and self.wrong[0][0] == stage:
            return self.wrong.pop(0)[1]+'\n'
        if kind == 'image':
            return json.dumps(self.image(packet))+'\n'
        return json.dumps(self.marks if last else {'next': True})+'\n'

    def command(self, recording, answer=None):
        extra = [] if answer is None else ['--answer', answer]
        with contextlib.redirect_stdout(self.out), patch('sys.argv', ['x', str(recording), *extra]):
            return main()

    def finish(self, recording):
        """1回ごとに終わるコマンドを、答えを渡しながら最後まで進める。"""
        code = self.command(recording)
        while (recording/'work/screen-share').exists():
            code = self.command(recording, self.readline())
        return code

    def run(self, action, *args):
        with contextlib.redirect_stdout(self.out), patch('sys.stdin', self):
            return action(*args)

    def reasons(self):
        return [line.split(' ', 1)[1] for line in self.out.getvalue().splitlines()
                if line.startswith('SCREEN_SHARE_RETRY')]


def talk(duration, text='話します。'):
    return [dict(segment=n, start=at+.5, end=at+3, speaker='甲乙'[n % 2], text=text, flags=[])
            for n, at in enumerate(range(0, duration, 5))]


def marks(*entries):
    return {'marks': [dict(after=after, speaker=name) for after, name in entries]}


class ScreenShareTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.base = self.root/'work/local-only/initial'
        (self.base/'evidence').mkdir(parents=True)

    def judge(self, agent, duration, *shares, turns=None):
        (self.base/'processing.json').write_text(json.dumps(
            dict(source=str(recorded(duration, *shares)), duration=duration)))
        return agent.run(judge, self.base, talk(duration) if turns is None else turns, self.root/'images')

    def found(self, result):
        status, found = result
        self.assertEqual(status, 'marked')
        return [(m['share'], m['start'], m['speaker']) for m in found]

    def test_no_sharing_skips_the_transcript(self):
        agent = Agent()
        self.assertEqual(self.judge(agent, 30), ('none', []))
        self.assertNotIn('SCREEN_SHARE_TEXT', agent.out.getvalue())
        self.assertEqual(agent.images[0]['cells'], 100)

    def test_audio_only_is_not_asked(self):
        (self.base/'evidence/source.json').write_text('{"streams": [{"codec_type": "audio"}]}')
        agent = Agent()
        self.assertEqual(agent.run(judge, self.base, [], self.root), ('not_applicable', []))
        self.assertEqual(agent.out.getvalue(), '')

    def test_long_recording_is_narrowed_to_the_exact_change(self):
        # 粗い段はキーフレームの位置を読む。終了は末尾の1カットにしか現れない。
        agent = Agent(marks((7, '甲'), (24, '甲')))
        found = self.found(self.judge(agent, 120, (32.35, 119.5)))
        self.assertEqual([(kind, name) for kind, _, name in found], [('start', '甲'), ('end', '甲')])
        self.assertAlmostEqual(found[0][1], 32.35, delta=.101)
        self.assertAlmostEqual(found[1][1], 119.5, delta=.101)
        self.assertGreaterEqual(found[0][1], 32.349)
        self.assertGreater(agent.images[0]['end'], 119.9)

    def test_sharing_through_the_whole_recording(self):
        found = self.found(self.judge(Agent(marks((0, '乙'))), 30, (0, 30)))
        self.assertEqual(found, [('start', 0, '乙')])

    def test_two_shares(self):
        agent = Agent(marks((1, '甲'), (2, '甲'), (4, '乙'), (5, '乙')))
        found = self.found(self.judge(agent, 30, (4, 8), (18, 23)))
        self.assertEqual([kind for kind, *_ in found], ['start', 'end', 'start', 'end'])
        for (_, at, _), expected in zip(found, (4, 8, 18, 23)):
            self.assertAlmostEqual(at, expected, delta=.101)

    def test_changes_inside_one_gap_are_all_found(self):
        agent = Agent(marks((7, '甲'), (7, '甲'), (7, '甲')))
        found = self.found(self.judge(agent, 120, (31.8, 32.1), (32.4, 120)))
        self.assertEqual([kind for kind, *_ in found], ['start', 'end', 'start'])

    def test_contradicting_or_malformed_answers_are_returned(self):
        agent = Agent(marks((7, '甲')), wrong=[
            ('image1', 'x'), ('image1', '[]'), ('image1', '{"shared": [[3, 2]]}'), ('image1', '{"shared": [[1, 101]]}'),
            ('image1', '{"shared": [[true, 2]]}'), ('image2', '{"shared": []}')])
        self.found(self.judge(agent, 120, (32.35, 120)))
        self.assertEqual(len(agent.reasons()), 6)
        self.assertIn('矛盾', agent.reasons()[-1])

    def test_marks_wait_for_every_page(self):
        answer = marks((1, '甲'))
        agent = Agent(answer, wrong=[('page', json.dumps(answer))])
        self.found(self.judge(agent, 30, (4, 30), turns=talk(30, 'あ'*3000)))
        self.assertEqual(len(agent.reasons()), 1)
        self.assertIn('渡し終えていません', agent.reasons()[0])

    def test_missing_names_and_far_positions_are_returned(self):
        agent = Agent(marks((1, '甲')), wrong=[('last', json.dumps(marks((after, name)))) for after, name in (
            (1, ''), (1, ' '), (1, '不明'), (1, '話者未特定'), (6, '甲'), (99, '甲'))])
        self.found(self.judge(agent, 30, (4, 30)))
        self.assertEqual(len(agent.reasons()), 6)
        self.assertIn('離れています', agent.reasons()[4])

    def test_closed_input_stops(self):
        agent = Agent()
        agent.readline = lambda: ''
        with self.assertRaisesRegex(RuntimeError, '中断'):
            self.judge(agent, 30)

    def test_handover_places_both_marks_after_the_line(self):
        turns, changes = talk(30), [(4.0, True), (23.0, False)]
        reply = dict(marks((1, '甲'), (5, '乙')), handovers=[dict(after=3, speaker='乙')])
        found = place(turns, changes, 30, reply)
        self.assertEqual([(m['share'], m['start'], m['speaker']) for m in found],
                         [('start', 4, '甲'), ('end', 13, '甲'), ('start', 13, '乙'), ('end', 23, '乙')])
        self.assertEqual([t['start'] for t in apply(turns, found)][3:7], [10.5, 13, 13, 15.5])
        for after, name, names in ((1, '乙', '甲乙'), (6, '乙', '甲乙'), (0, '乙', '甲乙'), (3, '甲', '甲甲'), (3, '乙', '甲甲')):
            with self.assertRaises(ValueError):
                place(turns, changes, 30, dict(marks((1, names[0]), (5, names[1])),
                                               handovers=[dict(after=after, speaker=name)]))
        with self.assertRaisesRegex(ValueError, '交代'):
            place(turns, changes, 30, marks((1, '甲'), (5, '乙')))

    def test_marks_keep_the_chosen_order(self):
        turns = [dict(start=0, end=2, speaker='甲', text='はい。', flags=[]),
                 dict(start=9.95, end=10, speaker='乙', text='では。', flags=[])]
        for after, at, expected in ((0, 0, 0), (1, 9.99, 1), (2, 9.99, None), (1, 0, 1)):
            if expected is None:
                with self.assertRaisesRegex(ValueError, '置けません'):
                    place(turns, [(at, True)], 10, marks((after, '甲')))
                continue
            found = place(turns, [(at, True)], 10, marks((after, '甲')))
            merged = apply(turns, found)
            self.assertEqual(merged.index(found[0]), expected)
            self.assertLessEqual(found[0]['end'], 10)
            self.assertEqual(apply(merged, found), merged)

    def test_command_updates_the_release_only_when_the_gate_passes(self):
        output = self.root/'output'
        output.mkdir()
        turns = talk(30)
        write_draft(output, turns)
        (output/'metadata.json').write_text(json.dumps(dict(initial='work/local-only/initial', audio_reviewed=True)))
        source = dict(source=str(recorded(30, (4, 30))), duration=30)
        (self.base/'processing.json').write_text(json.dumps(source))

        def command(code):
            with patch.object(screen_share, 'gate', return_value=code) as gate:
                self.assertEqual(Agent(marks((1, '甲'))).finish(self.root), code)
                self.assertTrue(gate.call_args.kwargs['local_only'])
            return rows(output/'transcript.jsonl'), json.loads((output/'metadata.json').read_text())

        self.assertEqual(command(2), (turns, dict(initial='work/local-only/initial', audio_reviewed=True)))
        for _ in range(2):  # やり直しても印は重複しない
            saved, metadata = command(0)
            self.assertEqual([t.get('share') for t in saved], [None, 'start', *[None]*5])
            self.assertEqual(metadata, dict(initial='work/local-only/initial', audio_reviewed=True, screen_share='marked'))
        (self.base/'processing.json').write_text(json.dumps(dict(source, source=str(recorded(30)))))
        saved, metadata = command(0)
        self.assertEqual((saved, metadata['screen_share']), (turns, 'none'))
        self.assertEqual(sorted(p.name for p in self.base.parent.iterdir()), ['initial', 'quality-review.lock', 'transcript.sha256'])

    def test_each_answer_is_its_own_command_and_nothing_remains(self):
        output, work = self.root/'output', self.root/'work'
        output.mkdir()
        write_draft(output, talk(30))
        (output/'metadata.json').write_text(json.dumps(dict(initial='work/local-only/initial')))
        (self.base/'processing.json').write_text(json.dumps(dict(source=str(recorded(30, (4, 30))), duration=30)))
        before = {p.name for p in work.iterdir()}
        agent = Agent(marks((1, '甲')))
        with patch.object(screen_share, 'gate', return_value=0), \
                patch.object(screen_share, 'overview', wraps=screen_share.overview) as overview:
            self.assertEqual(agent.command(self.root), 0)
            self.assertEqual({p.name for p in work.iterdir()}-before, {'screen-share'})
            for wrong in ('{', '{"shared": [[9, 1]]}'):
                self.assertEqual(agent.command(self.root, wrong), 0)
                self.assertTrue(agent.reasons())
            while (work/'screen-share').exists():
                self.assertEqual(agent.command(self.root, agent.readline()), 0)
            self.assertEqual(overview.call_count, 1)
        self.assertEqual([t.get('share') for t in rows(output/'transcript.jsonl')][:2], [None, 'start'])
        self.assertEqual({p.name for p in work.iterdir()}, before)
        self.assertEqual(sorted(p.name for p in self.base.parent.iterdir()), ['initial', 'quality-review.lock', 'transcript.sha256'])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            agent.command(self.root, '{"next": true}')


if __name__ == '__main__':
    unittest.main()
