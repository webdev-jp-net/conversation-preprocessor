"""Desktop OAuth with refresh tokens held in macOS Keychain. No token files or request logs."""
from base64 import urlsafe_b64encode
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import subprocess
from threading import Lock, Thread, Event
from http.client import HTTPConnection
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def load_client(path):
    if path == 'keychain':
        helper = Path(__file__).resolve().parents[1]/'runtime/.local/bin/drive-keychain'
        try:
            data = subprocess.check_output([helper, 'read'])
        except subprocess.CalledProcessError:
            raise RuntimeError('Google Drive クライアントをキーチェーンから取得できません') from None
    else:
        data = Path(path).read_bytes()
    return json.loads(data)['installed']


TOKEN_HELPER = Path(__file__).resolve().parents[1]/'runtime/.local/bin/drive-token'


def read_refresh(client_id):
    result = subprocess.run([TOKEN_HELPER, 'read', client_id], stdout=subprocess.PIPE)
    if result.returncode == 2:
        return None
    if result.returncode or not result.stdout:
        raise RuntimeError('キーチェーンから更新トークンを読み取れません')
    return result.stdout.decode()


def save_refresh(client_id, token):
    result = subprocess.run([TOKEN_HELPER, 'save', client_id], input=token.encode())
    if result.returncode:
        raise RuntimeError('キーチェーンに更新トークンを保存できません')


def request_consent(client):
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip('=')
    result: dict[str,str] = {}
    start = '/start/' + secrets.token_urlsafe(18)

    done = Event()

    class Callback(BaseHTTPRequestHandler):
        timeout = 10
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get('Host') != host:
                return self.send_error(400)
            if self.path == start:
                self.send_response(302)
                self.send_header('Location', url)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                return
            parsed = urlsplit(self.path)
            q = parse_qs(parsed.query)
            if parsed.path != '/' or q.get('state') != [state]:
                return self.send_error(404)
            result['code'] = q.get('code',[''])[0]
            self.send_response(200)
            self.send_header('Content-Type','text/plain; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            msg = 'Googleから応答を受け取りました。この画面を閉じてください。' if result['code'] else '認証はキャンセルされました。'
            try:
                self.wfile.write(msg.encode())
            finally:
                done.set()

    with ThreadingHTTPServer(('127.0.0.1',0),Callback) as server:
        host = f'127.0.0.1:{server.server_port}'
        redirect = f'http://{host}/'
        url = 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(dict(
            client_id=client['client_id'], redirect_uri=redirect, response_type='code',
            scope='https://www.googleapis.com/auth/drive.readonly', state=state,
            code_challenge=challenge, code_challenge_method='S256',
            access_type='offline', prompt='select_account consent'))
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            probe = HTTPConnection(host,timeout=5)
            try:
                probe.request('GET',start)
                response = probe.getresponse()
                if response.status != 302 or response.getheader('Location') != url:
                    raise RuntimeError('認証ページの転送確認に失敗しました')
            finally:
                probe.close()
            print(f'Google 認証 http://{host}{start}',flush=True)
            done.wait(3 * 60 * 60)
        finally:
            server.shutdown()
    if not result.get('code'):
        raise RuntimeError('認証のキャンセルまたは時間切れ')

    return dict(grant_type='authorization_code', code=result['code'],
                code_verifier=verifier, redirect_uri=redirect)


class InvalidGrant(RuntimeError):
    pass


def authorize(path):
    client = load_client(path)
    client_id = client['client_id']
    persistent = path == 'keychain'
    def exchange(**fields):
        data = urlencode(dict(client_id=client['client_id'],client_secret=client['client_secret'],**fields))
        req = Request('https://oauth2.googleapis.com/token',data.encode())
        try:
            with build_opener(NoRedirect).open(req,timeout=30) as response:
                token = json.load(response)
        except HTTPError as exc:
            if exc.code == 400 and fields['grant_type'] == 'refresh_token':
                try:
                    error = json.load(exc).get('error')
                except (ValueError, AttributeError):
                    error = None
                if error == 'invalid_grant':
                    raise InvalidGrant('Google の許可が失効しました') from None
            raise RuntimeError(f'Google トークン交換失敗 HTTP {exc.code}') from None
        token['expires'] = monotonic()+int(token['expires_in'])-90
        return token

    def renew(refresh):
        if refresh:
            try:
                token = exchange(grant_type='refresh_token', refresh_token=refresh)
                token.setdefault('refresh_token', refresh)
            except InvalidGrant:
                refresh = None
        if not refresh:
            token = exchange(**request_consent(client))
            if persistent and not token.get('refresh_token'):
                raise RuntimeError('Google から更新トークンが発行されませんでした')
        if persistent and token.get('refresh_token') != refresh:
            save_refresh(client_id, token['refresh_token'])
        return token

    session = renew(read_refresh(client_id) if persistent else None)
    lock = Lock()

    def current():
        nonlocal session
        with lock:
            if monotonic() >= session['expires']:
                session = renew(session.get('refresh_token'))
            return session['access_token']
    return current
