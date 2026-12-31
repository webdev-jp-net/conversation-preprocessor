"""Checks for the single-interval Astra hearing, without starting Codex."""
import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import partial_listen
from evidence import entries, record, totals
from local_quality_review import recording_lock


def said(text, sound='言葉', whole=''):
    return dict(whole=whole or text, text=text, sound=sound)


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

    def complete_turn(self, thread, wav, instruction):
        self.calls.append(('turn', instruction))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return partial_listen.validate_result(answer)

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
            return partial_listen.hear(self.recording/'initial', start, end), heard

    def ledger(self, *kinds):
        return entries(self.recording/'initial', *kinds)

    def test_the_words_around_are_played_but_only_the_interval_is_answered(self):
        result, heard = self.review([said('コトン', whole='どうも。コトン。では')])
        self.assertEqual(result, dict(whole='どうも。コトン。では', text='コトン', sound='言葉', start=10., end=12.))
        self.assertEqual(heard, [(5., 17.)])
        self.assertIn('5.00秒から7.00秒の対象部分', dict(FakeServer.calls)['turn'])
        self.assertEqual(self.review([said('はい')], start=0, end=2)[1], [(0, 7)])

    def test_the_same_interval_is_never_heard_twice(self):
        first, _ = self.review([said('はい')])
        again, heard = self.review([])
        self.assertEqual((again, heard), (first, []))
        for start, end in ((10., 11.9), (9.5, 12.), (12., 13.)):
            _, heard = self.review([said('別の音', sound='物音')], start, end)
            self.assertEqual(len(heard), 1)
        self.assertEqual(totals(self.recording/'initial'), dict(places=4, calls=4, retries=0, lost=0, reused=1, context=0,
                                                                match=0, again=0, voices=0, requests=[]))

    def test_an_entry_without_words_does_not_count_as_heard(self):
        record(self.recording/'initial', 'heard', 10., 12., sound='言葉')
        self.assertEqual(len(self.review([said('はい')])[1]), 1)

    def test_only_a_lost_or_malformed_reply_is_asked_for_again(self):
        with self.assertRaises(RuntimeError):
            self.review([RuntimeError('接続が切れました')])
        self.assertEqual(self.ledger('heard'), [])
        self.review([said('不明'), said('はい')])
        counts = totals(self.recording/'initial')
        self.assertEqual((counts['places'], counts['calls'], counts['retries'], counts['lost']), (1, 3, 1, 1))

    def test_a_single_hearing_needs_a_request_and_a_free_recording(self):
        command = ['partial_listen.py', str(self.recording), '10', '12']
        def run(*more):
            shown = io.StringIO()
            with patch('local_reader.said_by_user', lambda text: text == '10秒の音を教えて'), patch('sys.argv', [*command, *more]), patch('sys.stderr', shown), patch('sys.stdout', shown), \
                    patch.object(partial_listen, 'AppServer', FakeServer), patch.object(partial_listen, 'playback', return_value=b''):
                FakeServer.answers = [said('はい')]
                try:
                    partial_listen.main()
                except SystemExit:
                    pass
            return shown.getvalue()
        self.assertIn('partial_listen_all.py', run())
        self.assertIn('見つかりません', run('--request', '頼まれたので聞きます'))
        with recording_lock(self.recording.resolve()):
            self.assertIn('実行中です', run('--request', '10秒の音を教えて'))
        self.assertEqual(self.ledger('asked'), [])
        self.assertIn('はい', run('--request', '10秒の音を教えて'))
        self.assertEqual(totals(self.recording/'initial')['requests'], ['10秒の音を教えて'])

    def test_thread_inherits_no_instructions_or_tools(self):
        self.review([said('無音')])
        params = dict(FakeServer.calls)['thread/start']
        self.assertEqual(params['model'], 'gpt-6.3-astra')
        self.assertTrue(params['ephemeral'] and params['isolatedDynamicTools'])
        self.assertEqual((params['dynamicTools'], params['environments']), ([], []))
        self.assertNotIn('cwd', params)
        self.assertNotIn('sandbox', params)

    def test_rejects_an_evasive_answer(self):
        for text in ('判別不明', '聞き取れない。', '［不明］', ' '):
            with self.assertRaises(ValueError):
                partial_listen.validate_result(said(text))

    def test_rejects_an_interval_outside_the_recording(self):
        with self.assertRaises(ValueError):
            self.review([], start=59, end=61)

    def test_audio_is_sent_inline_without_a_file(self):
        server = partial_listen.AppServer.__new__(partial_listen.AppServer)
        server.pending = [
            {'method': 'item/agentMessage/delta', 'params': {'threadId': 't', 'delta': json.dumps(
                said('コトン'), ensure_ascii=False)}},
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
