# Google Drive の録画を読み取るための認証

Google Drive 上の録画を直接処理する場合に必要な設定と、本プロジェクトの認証の仕組みを説明する。ローカルの MP4 を処理する場合は Google Cloud の設定は不要。

## Google Cloud 側の設定

Google Cloud プロジェクトは Drive API の利用設定と OAuth クライアントの管理単位になる。OAuth クライアントはアプリケーションを識別し、利用者の Google アカウントによる同意を通じて、そのアカウントが閲覧できる録画へのアクセスを取得する。

| 項目 | 設定内容 |
| --- | --- |
| Google Cloud プロジェクト | Google Cloud コンソールで既存のプロジェクトを選択するか、新規作成する。 |
| Google Drive API | 選択したプロジェクトの API ライブラリで有効にする。 |
| OAuth 同意画面 | Google Auth Platform の Branding、Audience、Data Access でアプリ名、利用者の範囲、必要なスコープを設定する。外部ユーザー向けのテスト状態では、利用する Google アカウントをテストユーザーに登録する。 |
| OAuth クライアント | Google Auth Platform の Clients で「デスクトップ アプリ」タイプを選択し、クライアントの JSON を取得する。 |
| 読み取り権限 | `https://www.googleapis.com/auth/drive.readonly`。本プロジェクトがファイルの情報と録画本体を取得するために使用する。 |

Audience の選択肢は Google アカウントの種類や所属組織によって異なる。テスト公開状態の外部アプリでは更新トークンの有効期間に制約があるため、再認証が必要になることがある。

公式資料

- [Google Cloud プロジェクトの作成](https://developers.google.com/workspace/guides/create-project)
- [OAuth 同意画面の設定](https://developers.google.com/workspace/guides/configure-oauth-consent)
- [OAuth クライアントの作成](https://developers.google.com/workspace/guides/create-credentials)
- [Google Drive API のスコープ](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)
- [デスクトップアプリの OAuth 2.0](https://developers.google.com/identity/protocols/oauth2/native-app)

## macOS キーチェーンとの連携

本プロジェクトでは取得したデスクトップ用 OAuth クライアントの JSON と、利用者が同意した後に発行される更新トークンを macOS キーチェーンに保存できる。JSON には `installed` オブジェクト内に `client_id` と `client_secret` が含まれる。

キーチェーン用の実行ファイルは [drive_keychain.swift](../../tools/drive_keychain.swift) と [drive_token.swift](../../tools/drive_token.swift) から作成できる。Swift コンパイラが利用できる Mac 上で、プロジェクトのルートから実行するコマンドは以下のとおり。

```sh
mkdir -p runtime/.local/bin
swiftc tools/drive_keychain.swift -o runtime/.local/bin/drive-keychain
swiftc tools/drive_token.swift -o runtime/.local/bin/drive-token
```

OAuth クライアントの登録と照合には次のコマンドを使用できる。パスはダウンロードした JSON の実際の保存先に合わせる。

```sh
runtime/.local/bin/drive-keychain import "$HOME/Downloads/client_secret_example.json"
runtime/.local/bin/drive-keychain verify "$HOME/Downloads/client_secret_example.json"
```

登録先はサービス名 `movie-analytics.google-drive.oauth`、アカウント名 `desktop-client` の項目。既に別のクライアントが登録されている場合、`import` は内容の相違を報告し、既存の情報は保持される。クライアント JSON とトークンは利用者固有の認証情報として扱う。

## 録画読み取り時の認証

実装は [drive_auth.py](../../tools/drive_auth.py) と [drive_media.py](../../tools/drive_media.py) にある。

- Drive の録画を処理すると、標準ではキーチェーンの OAuth クライアントを利用する。
- 初回の認証では、ローカルの認証ページを経由して Google のアカウント選択・同意画面が表示される。認証コードは PKCE とループバック接続を使って取得する。
- 更新トークンはサービス名 `movie-analytics.google-drive.readonly.refresh`、アカウント名を OAuth クライアント ID とするキーチェーン項目に保存される。その後はアクセストークンの有効期限に応じて自動更新する。
- 更新トークンが失効した場合は、再度 Google の同意画面を通じて認証する。
- Drive API に対して録画のサイズと MD5 を照合し、必要なバイト範囲を読み取る。OAuth の同意で使用する Google アカウントには対象録画の閲覧権限が必要になる。

既存の実装は、環境変数 `MOVIE_DRIVE_CLIENT` にデスクトップ用 JSON のパスを指定する方法や、`GOOGLE_DRIVE_ACCESS_TOKEN` に取得済みのアクセストークンを渡す方法にも対応している。JSON のパスを指定した場合の更新トークンはプロセス内で保持され、取得済みアクセストークンのみを渡した場合は自動更新されない。

録画を検索できても読み取りに失敗する場合は、Drive API の有効化、同意したアカウントの閲覧権限、OAuth のスコープ、キーチェーンの登録内容を確認すると原因を切り分けられる。
