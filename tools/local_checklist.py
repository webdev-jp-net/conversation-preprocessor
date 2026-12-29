"""Checklist for the interactive local transcription workflow."""

STEPS = (
    '一次音声認識',
    '話者判定のための全文通読',
    '話者判定結果の反映',
    '文字にできなかった声の聞き取り',
    '発言の区切りのための全文通読',
    '発言の区切りの修正反映',
    '誤認識訂正のための全文通読',
    '誤認識の訂正反映',
    '画面共有の判定',
    '専任の担当による全体の通読',
    '会議全体の要約作成（200文字以内）',
    '申し送りの消し忘れ確認',
    '成果物の機械検査',
    '成果物の出力',
    '台帳からの本文参照確認',
)


class Checklist:
    def __init__(self, *, catalog=True, dictionary=False):
        self.steps: tuple[str, ...] = STEPS if catalog else (*STEPS[:-1], '出力先からの本文参照確認')
        if dictionary:
            self.steps = (self.steps[0], 'シリーズ辞書の全文参照', *self.steps[1:-1],
                          'シリーズ辞書の追加・訂正の確認と反映', self.steps[-1])
        self.completed = 0
        print('LOCAL_CHECKLIST', flush=True)
        for step in self.steps:
            print(f'- [ ] {step}', flush=True)

    def check(self, step, *, skipped=False):
        if self.completed >= len(self.steps) or self.steps[self.completed] != step:
            raise RuntimeError(f'チェックリストの順序が不正です: {step}')
        self.completed += 1
        print(f'LOCAL_CHECKLIST - [x] {step}' + ('（該当なし）' if skipped else ''), flush=True)

    def require(self, next_step):
        if self.completed >= len(self.steps) or self.steps[self.completed] != next_step:
            raise RuntimeError(f'未完了の工程があります: {next_step}')
