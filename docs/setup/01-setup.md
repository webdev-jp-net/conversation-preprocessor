# 初期環境構築の資料

この資料は、取得したリポジトリで文字起こしを利用するために必要な環境と、各構成要素の設定方法を説明する。コマンド例はプロジェクトのルート（`AGENTS.md` があるディレクトリ）を起点とする。

## 対応環境と役割

Apple Silicon 搭載 Mac 上でローカルモデルが音声認識と話者分離を行う。文字起こしは話者判定後に発言の区切りと誤認識を別々に見直し、要約作成、機械検査、出力まで進める。音声判定では、GPT-6.3 Astra が原音を1か所ずつ聞く。追加の有料 API は使用しない。

| 要素 | 用途・確認済みの環境 |
| --- | --- |
| Python 3.14 | 各処理ツールの実行。Python の標準ライブラリを使用している。 |
| FFmpeg・FFprobe | 動画情報の取得、音声抽出、区間の切り出し、画像の抽出。検証済みは 8.1。 |
| speech.cpp 0.18.1 | 音声モデルの実行。現在の Python ツールはこの版の CLI と JSON 出力を前提にしている。 |
| Swift（Xcode Command Line Tools） | macOS Vision を用いた表示名の読み取り、および Google Drive のキーチェーン連携用ヘルパーの構築。 |
| Tesseract と日本語認識データ | Meet の参加者表示名を読むための選択肢。現行環境は Tesseract 5.5.2。未導入の場合は macOS Vision を使用する。 |

Astra に聞かせる原音は、必要な秒数だけをローカルで取り出し、音声として渡す。

音声判定、リアクション判定、部分聞き取りには `codex` コマンドとそのログインが必要になる。Claude Code から依頼する場合も、ツールが内部で `codex` を起動するため同じ準備が要る。`codex` は PATH から探し、なければ ChatGPT アプリ（`/Applications/ChatGPT.app`）に同梱のものを使う。どちらもない場合は CLI を導入し、ChatGPT アカウントでログインする。

```sh
brew install --cask codex
codex login
codex login status
```

ChatGPT アプリに同梱のものを使う場合は、次のコマンドでログイン状態を確認できる。未ログインなら末尾の `status` を外して実行する。

```sh
/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex login status
```

文字起こしと通読改善では、全体を通読する担当をツールが別に起動する。`claude` にログインしていれば `claude`、なければ `codex` を使うので、上の準備だけで足りる。`claude` を使う場合は次のコマンドで準備する。

```sh
brew install --cask claude-code
claude auth login
claude auth status
```

## 依存ソフトの取得方法

Python・FFmpeg・Swift は、`python3`、`ffmpeg`、`ffprobe`、`swift` として実行できる必要がある。

```sh
python3 --version
ffmpeg -version
ffprobe -version
swift --version
```

Homebrew は導入方法の一つであり、既に対応するソフトが利用できれば流用できる。

```sh
brew install python@3.14 ffmpeg
```

Swift が利用できない場合は、Apple の Xcode Command Line Tools が導入されているか確認できる。

```sh
xcode-select -p
```

未導入の環境では `xcode-select --install` で Apple のインストール画面を開ける。

公式資料

- [Homebrew](https://brew.sh/)
- [Python 3.14](https://formulae.brew.sh/formula/python@3.14)
- [FFmpeg](https://ffmpeg.org/)
- [Xcode Command Line Tools](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools/)

## speech.cpp とローカル実行環境

`tools/transcribe.py` は `runtime/.local/bin/speech` を呼び出す。コード内では speech.cpp のプロセスに `runtime/` を HOME として渡すため、認識モデルも `runtime/Library/Caches/speech.cpp/models/` に保存される。この配置によって他のプロジェクトのモデル環境と分けて利用できる。

speech.cpp 0.18.1 の公式インストーラーをこの配置で利用するコマンド例を示す。インストーラーには配布物の SHA-256 を照合する処理がある。

```sh
mkdir -p runtime/setup
curl -fsSL https://raw.githubusercontent.com/nyosegawa/speech.cpp/v0.18.1/install.sh \
  -o runtime/setup/install-speech.sh
HOME="$PWD/runtime" sh runtime/setup/install-speech.sh --version 0.18.1 --no-modify-path
```

`--no-modify-path` によりシェルの起動設定は変更されない。プロジェクトの Python ツールは speech の配置先を直接参照する。既存の導入状況は以下で確認できる。

```sh
HOME="$PWD/runtime" SPEECH_NO_UPDATE_CHECK=1 runtime/.local/bin/speech --version
HOME="$PWD/runtime" SPEECH_NO_UPDATE_CHECK=1 runtime/.local/bin/speech models
```

- [speech.cpp 0.18.1 の配布元](https://github.com/nyosegawa/speech.cpp/releases/tag/v0.18.1)
- [同版の CLI 仕様](https://github.com/nyosegawa/speech.cpp/blob/v0.18.1/docs/cli.md)

## 音声モデル

speech.cpp はモデル ID から元の配布先を解決し、未取得のモデルをダウンロードする。`pull` で事前に取得することもできる。モデル本体はリポジトリに同梱していない。

| モデル ID | 役割 | 利用される場面 |
| --- | --- | --- |
| `haas-ja-v1.0-dialogue` | 日本語の対話認識 | 通常の一次認識 |
| `silero-vad` | 発話区間の検出 | 一次認識 |
| `nemotron-3-diarization` | 話者ごとの発話区間の推定 | 話者の照合 |
| `haas-ja-v1.0` | 通常版の日本語音声認識 | `--audit` による比較検証など |

通常処理で使う3モデルの事前取得例は以下のとおり。`haas-ja-v1.0` は比較検証などを行う際に追加取得できる。

```sh
HOME="$PWD/runtime" SPEECH_NO_UPDATE_CHECK=1 runtime/.local/bin/speech pull \
  haas-ja-v1.0-dialogue silero-vad nemotron-3-diarization
```

既定のモデルサイズの合計は約 0.76 GB。実際の処理では元の録画と作業用音声、候補、参照画像の保存容量も必要になる。現行コードは一次認識と話者分離を CPU で実行する。

## 参加者表示名の読み取り

Meet の録画に表示される氏名を読むため、次の二方式に対応している。

- Tesseract が PATH 上にあり、`runtime/cache/tessdata/jpn.traineddata` がある場合は Tesseract を使用する。
- それ以外の場合は `tools/labels.swift` から macOS Vision を利用する。Swift のモジュールキャッシュは `runtime/cache/swift/` に置かれる。

Tesseract を利用する場合の導入例は以下のとおり。

```sh
brew install tesseract
mkdir -p runtime/cache/tessdata
curl -fsSL https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/jpn.traineddata \
  -o runtime/cache/tessdata/jpn.traineddata
tesseract --tessdata-dir runtime/cache/tessdata --list-langs
```

一覧に `jpn` が表示されれば日本語認識データを参照できている。文字の読み取り結果は話者の候補であり、声と映像の照合によって氏名が確定する。

- [Tesseract](https://tesseract-ocr.github.io/)
- [日本語認識データの配布元](https://github.com/tesseract-ocr/tessdata_fast)

## 利用者固有の設定

Claude Code の TODO は `.claude/settings.json` で有効にしている。

録画の保存先はローカル MP4 または Google Drive を利用できる。Drive の認証設定は、現在の録画処理手順の Drive に関する項目から参照できる。

台帳には各利用者のシリーズ情報を登録する。台帳の作成方法は [台帳の運用](../catalog/RUNBOOK.md) に記載している。`recordings/`、`runtime/`、`catalog/series.tsv` は Git の管理対象外となっている。

## 動作を確認するための情報

`tests/fixtures/sample.mp4` は合成音声と静止画からなる検証用録画で、正解文は `tests/fixtures/ref.txt` にある。既存の検証記録の整合性は以下で確認できる。

```sh
python3 tools/verify.py
python3 tools/test_quality.py
python3 tools/test_improve.py
python3 catalog/test_list_recordings.py
```

新たに用意した実行環境で一次認識を試す場合は、既存の検証結果とは別の保存先に出力できる。

```sh
mkdir -p runtime/setup
sample_dir=$(mktemp -d "$PWD/runtime/setup/smoke.XXXXXX")
python3 tools/transcribe.py tests/fixtures/sample.mp4 "$sample_dir" --initial-only \
  --reference tests/fixtures/ref.txt
```

`processing.json` の `status` が `complete` なら一次認識処理が終了している。`cer` は正解がある検証素材に対する文字誤り率。`--initial-only` は一次認識だけで終える診断用の実行方法で、品質検査による保留と終了コード 2 が返る場合がある。録画処理は [AGENTS.md](../../AGENTS.md) から実行環境に合う手順を選ぶ。
