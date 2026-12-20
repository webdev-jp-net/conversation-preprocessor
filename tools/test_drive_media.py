import subprocess
import unittest
from urllib.request import Request, urlopen
from pathlib import Path
from drive_auth import authorize
from drive_media import drive_reader, serve, list_folder, use_default_client
from unittest.mock import patch
from io import BytesIO
import os


class StreamTest(unittest.TestCase):
    def test_folder_uses_project_auth_and_all_pages(self):
        with patch.dict(os.environ, {}, clear=True), patch('drive_media.authorize') as auth, \
                patch('drive_media.build_opener') as opener:
            use_default_client()
            auth.return_value.return_value = 'test'
            request = opener.return_value.open
            request.side_effect = [
                BytesIO(b'{"mimeType":"application/vnd.google-apps.folder","capabilities":{"canListChildren":true}}'),
                BytesIO(b'{"files":[],"nextPageToken":"more"}'),
                BytesIO(b'{"files":[{"name":"meeting.mp4","size":"42","id":"video","md5Checksum":"abc"}]}'),
            ]
            self.assertEqual(list_folder('folder'), [dict(name='meeting.mp4', size=42, id='video', md5='abc')])
            auth.assert_called_once_with('keychain')
            self.assertIn('audio%2F', request.call_args.args[0].full_url)
            self.assertIn('video%2F', request.call_args.args[0].full_url)
            self.assertIn('pageToken=more', request.call_args.args[0].full_url)
            for call in request.call_args_list:
                self.assertEqual(call.args[0].get_header('Authorization'), 'Bearer test')

    def test_folder_empty_denied_and_incomplete(self):
        folder = b'{"mimeType":"application/vnd.google-apps.folder","capabilities":{"canListChildren":true}}'
        with patch('drive_media.drive_request') as client:
            request = client.return_value
            request.side_effect = [BytesIO(folder), BytesIO(b'{"files":[]}')]
            self.assertEqual(list_folder('folder'), [])
            request.side_effect = [BytesIO(folder.replace(b'true', b'false'))]
            with self.assertRaises(ValueError):
                list_folder('folder')
            request.side_effect = [BytesIO(folder), BytesIO(b'{"incompleteSearch":true,"files":[]}')]
            with self.assertRaises(RuntimeError):
                list_folder('folder')

    def test_keychain_reuse_after_restart(self):
        with patch('drive_auth.load_client', return_value=dict(client_id='test', client_secret='test')), \
             patch('drive_auth.read_refresh', side_effect=[None, 'saved']), \
             patch('drive_auth.save_refresh') as save, \
             patch('drive_auth.request_consent', return_value=dict(grant_type='authorization_code')) as consent, \
             patch('drive_auth.build_opener') as opener:
            opener.return_value.open.side_effect = [
                BytesIO(b'{"access_token":"one","refresh_token":"saved","expires_in":3600}'),
                BytesIO(b'{"access_token":"two","expires_in":3600}'),
            ]
            self.assertEqual(authorize('keychain')(), 'one')
            self.assertEqual(authorize('keychain')(), 'two')
            consent.assert_called_once()
            save.assert_called_once_with('test', 'saved')

    def test_missing_auth(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, '認証'):
                drive_reader('sample', 64, 'checksum')

    def test_partial_read(self):
        class Response(BytesIO):
            status = 206
            headers: dict[str, str] = {}

        payload = (Path(__file__).resolve().parents[1]/'tests/fixtures/sample.mp4').read_bytes()
        size = len(payload)
        def reply(req, timeout):
            self.assertEqual(req.get_header('Authorization'), 'Bearer test')
            if 'fields=' in req.full_url:
                return Response(('{"size":%d,"md5Checksum":"checksum"}' % size).encode())
            self.assertIn('/files/sample?', req.full_url)
            a,b = map(int,req.get_header('Range')[6:].split('-'))
            result = Response(payload[a:b+1])
            result.headers = {'Content-Range': f'bytes {a}-{b}/{size}'}
            return result

        with patch.dict(os.environ, GOOGLE_DRIVE_ACCESS_TOKEN='test'), patch('drive_media.build_opener') as opener:
            opener.return_value.open.side_effect = reply
            read = drive_reader('sample', size, 'checksum')
            self.assertEqual(read(50,99),payload[50:100])
            self.assertNotIn('GOOGLE_DRIVE_ACCESS_TOKEN', os.environ)

    def test_audio_stream(self):
        path = Path(__file__).resolve().parents[1]/'tests/fixtures/sample.mp4'
        data = subprocess.check_output(['ffmpeg','-v','error','-i',path,'-vn','-f','flac','-'])
        server, url = serve(len(data), lambda a,b: data[a:b+1])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        streams = subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_type',
                                           '-of','csv=p=0',url])
        self.assertEqual(streams.strip(), b'audio')

    def test_seek(self):
        path = Path(__file__).resolve().parents[1]/'tests/fixtures/sample.mp4'
        data = path.read_bytes()
        server, url = serve(len(data), lambda a,b: data[a:b+1])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with urlopen(Request(url, headers={'Range':'bytes=50-99'})) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.read(), data[50:100])
        for opts in (['-vn','-f','s16le'], ['-frames:v','1','-f','rawvideo']):
            def decode(source):
                return subprocess.check_output(['ffmpeg','-v','error','-ss','2','-i',source,'-t','1',*opts,'-'])
            expected = decode(path)
            self.assertTrue(expected)
            self.assertEqual(expected, decode(url))


if __name__ == '__main__':
    unittest.main()
