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
    # Until a legacy recording is republished, its root may contain an older transcript.
    versions = [file.parent for file in output.glob("v[0-9]*/transcript.md")
                if re.fullmatch(r"v[0-9]+", file.parent.name) and file.is_file()]
    if versions:
        return max(versions, key=lambda path: int(path.name[1:]))
    return output if (output / "transcript.md").is_file() else None


def participants(path: Path) -> str:
    speakers = path / "speakers.json"
    if not speakers.is_file():
        return "未確認"
    names = json.loads(speakers.read_text(encoding="utf-8"))
    labels = [name for name in names if name and name != "話者未特定"]
    return "、".join(labels) or "未確認"


def main() -> None:
    with (CATALOG / "series.tsv").open(encoding="utf-8") as source:
        names = {row["series_id"]: row["name"] for row in csv.DictReader(source, delimiter="\t")}
    writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    writer.writerow(["録画ID", "シリーズ", "開始日時(JST)", "参加者（確認済み話者）", "内容サマリー", "成果物"])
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
            writer.writerow([
                recording_id, name, folder.name,
                participants(path), summary, path.relative_to(ROOT),
            ])


if __name__ == "__main__":
    main()
