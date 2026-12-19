"""台帳が現在の成果物の話者名をそのまま使うことを確認する。"""
import json
import tempfile
import unittest
from pathlib import Path

from list_recordings import current_recording, participants


class ParticipantNamesTest(unittest.TestCase):
    def test_work_revision_is_not_listed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            output = folder / "output"
            output.mkdir()
            revision = folder / "work" / "draft"
            revision.mkdir(parents=True)
            (revision / "transcript.md").touch()
            (output / "nested").mkdir()
            (output / "nested" / "transcript.md").touch()
            self.assertIsNone(current_recording(folder))
            (output / "transcript.md").touch()
            self.assertEqual(current_recording(folder), output)

    def test_first_recording_without_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "new_series" / "2026-01-01_0900"
            output = folder / "output"
            output.mkdir(parents=True)
            (output / "transcript.md").touch()
            self.assertEqual(current_recording(folder), output)
            self.assertEqual(participants(output), "未確認")
            (output / "speakers.json").write_text('{"初参加者": [1]}', encoding="utf-8")
            self.assertEqual(participants(output), "初参加者")

    def test_current_speakers_without_name_inference(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "output"
            path.mkdir()
            (path / "transcript.md").touch()
            for names in (["鈴木さん"], ["鈴木一郎", "鈴木次郎"]):
                speakers = {name: [index] for index, name in enumerate(names)}
                (path / "speakers.json").write_text(json.dumps(speakers), encoding="utf-8")
                result = current_recording(folder)
                assert result is not None
                self.assertEqual(participants(result), "、".join(names))


if __name__ == "__main__":
    unittest.main()
