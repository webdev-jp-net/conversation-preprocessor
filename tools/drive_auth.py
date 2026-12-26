"""Desktop OAuth with refresh tokens held in macOS Keychain. No token files or request logs."""
import argparse
from base64 import urlsafe_b64encode
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from threading import Lock, Thread, Event
from http.client import HTTPConnection
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


LOCAL = Path(__file__).resolve().parents[1]/'runtime/.local'
CLIENT_HELPER = LOCAL/'bin/drive-keychain'
# 同じソースから作る追加アカウント用。既定用を作り直すと、キーチェーンの許可を求める確認が再度出るため分ける。
ACCOUNT_HELPER = LOCAL/'bin/drive-keychain-accounts'
ACCOUNTS = LOCAL/'drive-accounts.json'


def read_accounts():
    """base は最初に登録したアカウントの名前。own_client は専用の OAuth クライアントを登録した名前か。"""
    if not ACCOUNTS.exists():
        return dict(base='default', own_client={})
    return json.loads(ACCOUNTS.read_text())


def write_accounts(accounts):
    temp = ACCOUNTS.with_suffix('.tmp')
    temp.write_text(json.dumps(accounts, ensure_ascii=False, indent=2) + '\n')
    os.replace(temp, ACCOUNTS)


def account_path(name):
    accounts = read_accounts()
    if name == accounts['base']:
        return 'keychain'
    if name not in accounts['own_client']:
        raise RuntimeError(f'登録されていないアカウント名です {name}')
    return 'keychain:' + name


def account_names():
    accounts = read_accounts()
    return [accounts['base'], *accounts['own_client']]


def load_client(path):
    if path == 'keychain' or path.startswith('keychain:'):
        name = path.partition(':')[2]
        if name:
            account_path(name)
        own = name and read_accounts()['own_client'][name]
        try:
            data = subprocess.check_output([ACCOUNT_HELPER, 'read', name] if own else [CLIENT_HELPER, 'read'])
        except subprocess.CalledProcessError:
            raise RuntimeError('Google Drive クライアントをキーチェーンから取得できません') from None
    else:
        data = Path(path).read_bytes()
    return json.loads(data)['installed']


TOKEN_HELPER = LOCAL/'bin/drive-token'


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


class ConsentRequired(RuntimeError):
    pass


def authorize(path, ask=True):
    client = load_client(path)
    client_id = client['client_id']
    persistent = path == 'keychain' or path.startswith('keychain:')
    # 同じクライアントを複数の Google アカウントで使えるよう、更新トークンは名前ごとに分ける。
    token_key = path.removeprefix('keychain:') + ':' + client_id if path.startswith('keychain:') else client_id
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
            if not ask:
                raise ConsentRequired('Google の許可が必要です')
            token = exchange(**request_consent(client))
            if persistent and not token.get('refresh_token'):
                raise RuntimeError('Google から更新トークンが発行されませんでした')
        if persistent and token.get('refresh_token') != refresh:
            save_refresh(token_key, token['refresh_token'])
        return token

    session = renew(read_refresh(token_key) if persistent else None)
    lock = Lock()

    def current():
        nonlocal session
        with lock:
            if monotonic() >= session['expires']:
                session = renew(session.get('refresh_token'))
            return session['access_token']
    return current


def account_email(path):
    req = Request('https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)')
    req.add_unredirected_header('Authorization', 'Bearer ' + authorize(path)())
    with build_opener(NoRedirect).open(req, timeout=30) as response:
        return json.load(response)['user']['emailAddress']


def add_account(name, client_json=None):
    accounts = read_accounts()
    if name == accounts['base'] or not re.fullmatch(r'[A-Za-z0-9_-]+', name):
        raise ValueError(f'アカウント名は {accounts["base"]} 以外の英数字・ハイフン・下線で指定してください')
    known = accounts['own_client'].get(name)
    if client_json:
        if known is False:
            raise ValueError(f'{name} は既定のクライアントで登録済みです。別の名前を指定してください')
        if subprocess.run([ACCOUNT_HELPER, 'import', client_json, name]).returncode:
            raise RuntimeError('OAuth クライアントを登録できませんでした')
    if known is None:
        accounts['own_client'][name] = bool(client_json)
        write_accounts(accounts)
    return account_email('keychain:' + name)


def main():
    parser = argparse.ArgumentParser(description='Google Drive のアカウントの登録')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('list', help='登録済みの名前を表示')
    add = commands.add_parser('add', help='アカウントを登録して Google の同意画面を開く')
    add.add_argument('name')
    add.add_argument('client_json', nargs='?', help='デスクトップ用 OAuth クライアントの JSON。省略時は既定のクライアントを使う')
    args = parser.parse_args()
    try:
        if args.command == 'add':
            print(f'登録しました {args.name} {add_account(args.name, args.client_json)}')
        else:
            print(*account_names(), sep='\n')
    except HTTPError as exc:
        sys.exit(f'Google Drive の確認に失敗しました HTTP {exc.code}')
    except (ValueError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))


if __name__ == '__main__':
    main()
