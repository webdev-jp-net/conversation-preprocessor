"""List recordings in a Drive folder or stream a selected recording."""
import argparse
import atexit
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from drive_auth import authorize, NoRedirect


def drive_request():
    token = os.environ.pop('GOOGLE_DRIVE_ACCESS_TOKEN', None)
    credentials = os.environ.pop('MOVIE_DRIVE_CLIENT', None)
    current = authorize(credentials) if credentials else None
    if not token and not current:
        raise RuntimeError('Google Drive API の読み取り認証がありません')
    def request(path, query, **headers):
        url = 'https://www.googleapis.com/drive/v3/files' + path
        req = Request(url + '?supportsAllDrives=true&' + query, headers=headers)
        req.add_unredirected_header('Authorization', 'Bearer ' + (current() if current else (token or '')))
        return build_opener(NoRedirect).open(req, timeout=45)
    return request


def list_folder(folder_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', folder_id):
        raise ValueError('Drive フォルダ ID が不正です')
    request = drive_request()
    with request('/' + folder_id, 'fields=mimeType,capabilities(canListChildren)') as response:
        folder = json.load(response)
    if folder['mimeType'] != 'application/vnd.google-apps.folder' or not folder['capabilities']['canListChildren']:
        raise ValueError('指定したフォルダを一覧できません')
    params = {
        'q': f"'{folder_id}' in parents and trashed = false and (mimeType contains 'video/' or mimeType contains 'audio/')",
        'fields': 'nextPageToken,incompleteSearch,files(id,name,size,md5Checksum)',
        'includeItemsFromAllDrives': 'true',
    }
    videos = []
    while True:
        with request('', urlencode(params)) as response:
            page = json.load(response)
        if page.get('incompleteSearch'):
            raise RuntimeError('Drive の一覧取得が一部のみ完了しました')
        for item in page['files']:
            videos.append(dict(name=item['name'], id=item['id'], size=int(item['size']),
                               md5=item['md5Checksum']))
        if not page.get('nextPageToken'):
            return sorted(videos, key=lambda video: video['name'])
        params['pageToken'] = page['nextPageToken']


def drive_reader(file_id, size, checksum):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', file_id) or size <= 0:
        raise ValueError('Drive 録画情報が不正です')
    request = drive_request()
    with request('/' + file_id, 'fields=size,md5Checksum') as response:
        meta = json.load(response)
    if int(meta['size']) != size or meta['md5Checksum'] != checksum:
        raise ValueError('Drive 録画が指定時から変更されています')
    def read(start, end):
        with request('/' + file_id, 'alt=media', Range=f'bytes={start}-{end}') as response:
            expected = f'bytes {start}-{end}/{size}'
            if response.status != 206 or response.headers.get('Content-Range') != expected:
                raise OSError('Drive 部分取得の応答が不正です')
            return response.read(end-start+2)
    read(0, min(15, size-1))
    return read


def serve(size, read):
    route = '/' + secrets.token_urlsafe(32) + '/recording'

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
            self.send_header('Content-Type', 'application/octet-stream')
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
    use_default_client()
    reader = drive_reader(spec['id'], spec['size'], spec['md5'])
    server, url = serve(spec['size'], reader)
    atexit.register(server.server_close)
    atexit.register(server.shutdown)
    return url


def use_default_client():
    if not os.getenv('GOOGLE_DRIVE_ACCESS_TOKEN') and not os.getenv('MOVIE_DRIVE_CLIENT'):
        os.environ['MOVIE_DRIVE_CLIENT'] = 'keychain'


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--list-folder', required=True, help='録画元の Drive フォルダ ID')
    args = parser.parse_args()
    use_default_client()
    try:
        print(json.dumps(list_folder(args.list_folder), ensure_ascii=False, indent=2))
    except HTTPError as exc:
        parser.error(f'Drive 一覧取得失敗 HTTP {exc.code}')
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        parser.error(f'Drive 一覧取得失敗 {exc}')
