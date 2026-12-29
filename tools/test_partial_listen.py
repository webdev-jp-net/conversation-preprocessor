"""Checks for the single-interval Astra hearing, without starting Codex."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import partial_listen


class FakeServer:
    answers: list[dict] = []
    calls: list[tuple] = []

    def __init__(self):
        type(self).calls = []

    def call(self, method, params):
        self.calls.append((method, params))
        if method == 'account/read':
            return {'account': {'type': 'chatgpt'}}
        if method == 'thread/start':
            return {'thread': {'id': 'thread'}}
        return {}

    def send(self, message):
        pass

    def complete_turn(self, thread, wav):
        self.calls.append(('turn', wav))
        return partial_listen.validate_result(self.answers.pop(0))

    def close(self):
        pass


class PartialListenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.recording = Path(tmp.name)
        base = self.recording / 'initial'
        (self.recording / 'output').mkdir()
        base.mkdir()
        (self.recording / 'output/metadata.json').write_text(json.dumps({'initial': 'initial'}))
        (base / 'processing.json').write_text(json.dumps({'duration': 60}))

    def review(self, answers, start=10.0, end=12.0):
        FakeServer.answers = list(answers)
        heard = []

        def playback(base, intervals):
            heard.append(intervals[0])
            return b'RIFF'

        with patch.object(partial_listen, 'AppServer', FakeServer), patch.object(partial_listen, 'playback', playback):
            return partial_listen.listen(self.recording, start, end), heard

    def test_returns_the_heard_sound_for_the_interval(self):
        result, heard = self.review([{'text': 'カタン', 'sound': '言葉', 'start_cut': False, 'end_cut': False}])
        self.assertEqual(result, {'text': 'カタン', 'sound': '言葉', 'start': 10.0, 'end': 12.0})
        self.assertEqual(heard, [(10.0, 12.0)])

    def test_hearing_leaves_a_record_with_the_kind_of_sound(self):
        self.review([{'text': 'カタン', 'sound': '物音', 'start_cut': False, 'end_cut': False}])
        entry = json.loads((self.recording/'initial/checked.jsonl').read_text())
        self.assertEqual(entry, dict(kind='heard', start=10.0, end=12.0, sound='物音'))
        with self.assertRaises(ValueError):
            partial_listen.validate_result({'text': 'はい', 'sound': '不明', 'start_cut': False, 'end_cut': False})

    def test_widens_only_the_cut_side(self):
        result, heard = self.review([
            {'text': 'うん', 'sound': '言葉', 'start_cut': True, 'end_cut': False},
            {'text': 'はい、どうぞ', 'sound': '言葉', 'start_cut': False, 'end_cut': False},
        ])
        self.assertEqual(result, {'text': 'はい、どうぞ', 'sound': '言葉', 'start': 9.0, 'end': 12.0})
        self.assertEqual(heard, [(10.0, 12.0), (9.0, 12.0)])

    def test_continuous_speech_returns_the_requested_interval(self):
        cut = [{'text': f'返答{n}', 'sound': '言葉', 'start_cut': True, 'end_cut': True} for n in range(4)]
        result, heard = self.review(cut)
        self.assertEqual(result, {'text': '返答0', 'sound': '言葉', 'start': 10.0, 'end': 12.0})
        self.assertEqual(len(heard), 4)

    def test_cut_at_the_edge_of_the_recording_is_returned(self):
        result, _ = self.review([{'text': 'はい', 'sound': '言葉', 'start_cut': True, 'end_cut': False}], start=0, end=2)
        self.assertEqual(result, {'text': 'はい', 'sound': '言葉', 'start': 0, 'end': 2})

    def test_thread_inherits_no_instructions_or_tools(self):
        self.review([{'text': '無音', 'sound': '言葉', 'start_cut': False, 'end_cut': False}])
        params = dict(FakeServer.calls)['thread/start']
        self.assertEqual(params['model'], 'gpt-6.3-astra')
        self.assertTrue(params['ephemeral'] and params['isolatedDynamicTools'])
        self.assertEqual((params['dynamicTools'], params['environments']), ([], []))
        self.assertNotIn('cwd', params)
        self.assertNotIn('sandbox', params)

    def test_rejects_an_evasive_answer(self):
        for text in ('判別不明', '聞き取れない。', '［不明］', ' '):
            with self.assertRaises(ValueError):
                partial_listen.validate_result({'text': text, 'sound': '言葉', 'start_cut': False, 'end_cut': False})

    def test_rejects_an_interval_outside_the_recording(self):
        with self.assertRaises(ValueError):
            self.review([], start=59, end=61)

    def test_audio_is_sent_inline_without_a_file(self):
        server = partial_listen.AppServer.__new__(partial_listen.AppServer)
        server.pending = [
            {'method': 'item/agentMessage/delta', 'params': {'threadId': 't', 'delta': json.dumps(
                {'text': 'コトン', 'sound': '言葉', 'start_cut': False, 'end_cut': False}, ensure_ascii=False)}},
            {'method': 'turn/completed', 'params': {'threadId': 't', 'turn': {'status': 'completed'}}},
        ]
        sent = {}
        server.call = lambda method, params: sent.update(params)
        self.assertEqual(server.complete_turn('t', b'RIFFdata')['text'], 'コトン')
        audio = sent['input'][1]
        self.assertEqual(audio, {'type': 'audio', 'url': 'data:audio/wav;base64,' + base64.b64encode(b'RIFFdata').decode()})
        self.assertEqual(sent['outputSchema'], partial_listen.OUTPUT_SCHEMA)

    def test_finds_codex_outside_path(self):
        with tempfile.NamedTemporaryFile() as app, patch.object(partial_listen.shutil, 'which', return_value=None):
            with patch.object(partial_listen, 'CODEX_APP', app.name):
                self.assertEqual(partial_listen.codex_command(), app.name)
            with patch.object(partial_listen, 'CODEX_APP', app.name + '.missing'), self.assertRaises(RuntimeError):
                partial_listen.codex_command()


if __name__ == '__main__':
    unittest.main()
