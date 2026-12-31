"""シリーズ表と保存済みの成果物から、参照時点の録画表を返す。"""
import csv
import json
import re
import sys
from pathlib import Path

CATALOG = Path(__file__).resolve().parent
ROOT = CATALOG.parent


def current_recording(folder: Path) -> Path | None:
    output = folder / "output"
    return output if (output / "transcript.md").is_file() else None


def participants(path: Path) -> str:
    speakers = path / "speakers.json"
    if not speakers.is_file():
        return "未確認"
    names = json.loads(speakers.read_text(encoding="utf-8"))
    labels = [name for name in names if name and name != "話者未特定"]
    return "、".join(labels) or "未確認"


def series_names(path: Path) -> dict[str, str]:
    if not path.is_file():
        print("シリーズ表 catalog/series.tsv がまだありません。catalog/series.example.tsv をコピーして作成してください"
              "（docs/catalog/RUNBOOK.md）。シリーズ名の代わりに ID を表示します。", file=sys.stderr)
        return {}
    with path.open(encoding="utf-8") as source:
        return {row["series_id"]: row["name"] for row in csv.DictReader(source, delimiter="\t")}


def main() -> None:
    names = series_names(CATALOG / "series.tsv")
    writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    writer.writerow(["録画ID", "シリーズ", "開始日時(JST)", "参加者（記録された話者）", "内容サマリー", "判定記録", "成果物"])
    recordings = ROOT / "recordings"
    for folder in sorted(recordings.glob("*/*")):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{4}", folder.name):
            continue
        path = current_recording(folder)
        if path:
            series = folder.parent.name
            name = "単発" if series == "single" else names.get(series, series)
            recording_id = folder.relative_to(recordings).as_posix()
            summary_file = path / "summary.txt"
            summary = summary_file.read_text(encoding="utf-8").strip() if summary_file.is_file() else ""
            metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
            marks = "、".join(label for key, label in (
                ("audio_reviewed", "音声判定済"), ("reactions_reviewed", "リアクション判定済")
            ) if metadata[key])
            writer.writerow([
                recording_id, name, folder.name,
                participants(path), summary, marks, path.relative_to(ROOT),
            ])


if __name__ == "__main__":
    main()
