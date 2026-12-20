# 簡易版の文字起こし

実行前に [話者判定の周回](SPEAKERS.md) を読む。一次認識後の `SPEAKER_REVIEW` にエージェント自身が応答する。

Drive の録画は、所在の確認を始める前に必ず [プロジェクトの Drive 接続手順](../setup/google-drive.md) を読む。

[台帳の運用](../catalog/RUNBOOK.md) に従い、指定録画の保存先を特定する。ローカルでは `source/recording.mp4` を使う。Drive では対象動画の id、size（整数）、md5 を `source/recording.drive.json` に保存し、下記の入力をそのファイルに替える。

```sh
meeting="recordings/シリーズID/YYYY-MM-DD_HHMM"
python3 tools/transcribe.py "$meeting/source/recording.mp4" --local-only --speaker-review
```

Haas の対話モデルで各区間を1回認識し、話者の区別、文脈による話者判定と機械検査を経て `output/` に出力する。正常終了後に台帳から本文を開けることを確認し、文字起こしへのリンクを返して完了する。

既存資料の参照や分析は [既存資料の参照](../catalog/USE.md) に従う。原音を聞いての訂正を求められた場合は、原音照合が必要な旨を伝え、既存の成果物を維持する。

処理に失敗した場合は原因と停止箇所を報告する。確認できない発話や話者、照合記録を推測で補わない。
