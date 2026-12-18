# 録画の文字起こしと会話記録の活用

このプロジェクトでは、録画から話者と時刻を含む会話記録を作り、過去の発言の確認、比較、分析や記事制作に使えます。相槌や言い直しも会話の一部として扱います。共有画面が必要な箇所では、本文の「画面参照」から当時の画像を開けます。

現在の文字起こしは、Codex（GPT-6.3 Astra）での原音確認と映像照合を前提としています。音声の一次認識にはローカルの `haas-ja-v1.0-dialogue` を使用します。

## 依頼例

- 「書き起こし済みの録画を一覧にして」「先月の打ち合わせで出社について誰が何と言った？」 → [既存資料の参照](docs/catalog/USE.md)
- 「この録画を文字起こしして」 → [書き起こし手順](docs/transcription/RUNBOOK.md)
- 「この定例会の表示名を登録して」 → [台帳の運用](docs/catalog/RUNBOOK.md)

## 保存場所

[台帳](catalog/)でシリーズと録画を管理します。プロジェクト直下で `python3 catalog/list_recordings.py` を実行すると現在の一覧が得られます。

`recordings/<シリーズIDまたはsingle>/YYYY-MM-DD_HHMM/` の日時は日本時間です。各録画の `source/` に原本または取得情報、`work/` に作業データ、`output/` に成果物があります。

[AGENTS.md](AGENTS.md) はエージェントの入口です。業務別の指示は [docs/](docs/)、処理ツールは [tools/](tools/)、検証素材は [tests/](tests/)、モデルや依存ソフトは `runtime/` にあります。[初期構築資料](docs/setup/README.md)も参照できます。
