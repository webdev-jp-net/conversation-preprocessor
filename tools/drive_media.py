"""Read a fixed Drive MP4 through a process-local seekable URL."""
import atexit
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from threading import Thread
from urllib.request import Request, build_opener
from drive_auth import authorize, NoRedirect


def drive_reader(file_id, size, checksum):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', file_id) or size <= 0:
        raise ValueError('Drive 録画情報が不正です')
    token = os.environ.pop('GOOGLE_DRIVE_ACCESS_TOKEN', None)
    credentials = os.environ.pop('MOVIE_DRIVE_CLIENT', None)
    current = authorize(credentials) if credentials else None
    if not token and not current:
        raise RuntimeError('Google Drive API の読み取り認証がありません')
    base = 'https://www.googleapis.com/drive/v3/files/' + file_id
    def request(query, **headers):
        req = Request(base + '?supportsAllDrives=true&' + query, headers=headers)
        req.add_unredirected_header('Authorization', 'Bearer ' + (current() if current else (token or '')))
        return build_opener(NoRedirect).open(req, timeout=45)
    with request('fields=size,md5Checksum') as response:
        meta = json.load(response)
    if int(meta['size']) != size or meta['md5Checksum'] != checksum:
        raise ValueError('Drive 録画が指定時から変更されています')
    def read(start, end):
        with request('alt=media', Range=f'bytes={start}-{end}') as response:
            expected = f'bytes {start}-{end}/{size}'
            if response.status != 206 or response.headers.get('Content-Range') != expected:
                raise OSError('Drive 部分取得の応答が不正です')
            return response.read(end-start+2)
    read(0, min(15, size-1))
    return read


def serve(size, read):
    route = '/' + secrets.token_urlsafe(32) + '/recording.mp4'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != route or self.headers.get('Host') != host:
                return self.send_error(404)
            value = self.headers.get('Range')
            match = re.fullmatch(r'bytes=(\d+)-(\d*)', value or 'bytes=0-')
            if not match:
                return self.send_error(416)
            pos = int(match[1])
            end = min(size-1, int(match[2] or size-1))
            if pos > end:
                return self.send_error(416)
            self.send_response(206 if value else 200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(end-pos+1))
            if value:
                self.send_header('Content-Range', f'bytes {pos}-{end}/{size}')
            self.end_headers()
            while pos <= end:
                last = min(end, pos+4*1024*1024-1)
                try:
                    data = read(pos, last)
                    if len(data) != last-pos+1:
                        return
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    return
                pos = last+1

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    host = f'127.0.0.1:{server.server_port}'
    Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://' + host + route


@lru_cache
def media(source):
    path = Path(source)
    if path.name != 'recording.drive.json':
        return str(path)
    spec = json.loads(path.read_text())
    if not os.getenv('GOOGLE_DRIVE_ACCESS_TOKEN') and not os.getenv('MOVIE_DRIVE_CLIENT'):
        os.environ['MOVIE_DRIVE_CLIENT'] = 'keychain'
    reader = drive_reader(spec['id'], spec['size'], spec['md5'])
    server, url = serve(spec['size'], reader)
    atexit.register(server.server_close)
    atexit.register(server.shutdown)
    return url
