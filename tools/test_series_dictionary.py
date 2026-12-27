"""Check the dictionary format on loading and interactive updates."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from series_dictionary import load, read_dictionary, update_dictionary


class SeriesDictionaryTest(unittest.TestCase):
    header = '表記\t読み\t種別\n'
    valid = 'Sample SDK\tサンプルエスディケー\t技術\n'

    def test_only_three_columns_and_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dictionary.tsv'
            path.write_text(self.header + self.valid, encoding='utf-8')
            self.assertEqual(load(path), [('Sample SDK', 'サンプルエスディケー', '技術')])

            for content in (
                '更新日: 2000-01-01\n' + self.header + self.valid,
                '表記\t読み\t種別\t備考\n' + self.valid,
                self.header + 'Sample SDK\tサンプルエスディケー\t技術\t補足情報\n',
                self.header + self.valid + '# 更新履歴\n',
                self.header + self.valid + '\n',
                self.header + '# コメント\t読み\t種別\n',
                self.header + 'Sample SDK（補足説明）\tサンプルエスディケー\t技術\n',
                self.header + 'Sample SDK\tサンプルエスディケー（要確認）\t技術\n',
                self.header + 'Sample SDK\tサンプルエスディケー\t技術 ※暫定\n',
                self.header + '名前太郎\tやまだ\t人名\n',
                self.header + 'API\tAPI\t技術\n',
                self.header + 'Example API\tｴｸﾞｻﾞﾝﾌﾟﾙ\t技術\n',
                self.header + '名前太郎\tヤマだ\t人名\n',
                self.header + self.valid + 'Example API\tエグザンプルエーピーアイ\t技術\n',
            ):
                with self.subTest(content=content):
                    path.write_text(content, encoding='utf-8')
                    with self.assertRaises(ValueError):
                        load(path)

    def test_invalid_updates_are_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dictionary.tsv'
            path.write_text(self.header + self.valid, encoding='utf-8')
            replies = [
                {'add': [['Example API', 'エグザンプルエーピーアイ', '技術', '補足']], 'replace': []},
                {'add': [], 'replace': [], 'metadata': '更新日'},
                {'add': [], 'replace': [[['Sample SDK', 'サンプルエスディケー', '技術'],
                                        ['Sample SDK', 'サンプルエスディケー', '技術（確認済み）']]]},
                {'add': [['名前太郎', 'やまだ', '人名']], 'replace': []},
                {'add': [['Example API', 'エグザンプルエーピーアイ', '技術']], 'replace': []},
            ]
            with patch('builtins.input', side_effect=[json.dumps(reply) for reply in replies]):
                with redirect_stdout(io.StringIO()) as output:
                    update_dictionary(path)
            self.assertEqual(output.getvalue().count('DICTIONARY_UPDATE 再送'), 4)
            self.assertEqual(load(path), [('Example API', 'エグザンプルエーピーアイ', '技術'), ('Sample SDK', 'サンプルエスディケー', '技術')])

    def test_saved_dictionary_is_checked_before_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dictionary.tsv'
            path.write_text(self.header + self.valid, encoding='utf-8')
            reply = json.dumps({'add': [['Example API', 'エグザンプルエーピーアイ', '技術']], 'replace': []})
            original_load = load
            calls = []

            def verify(path_to_load):
                calls.append(path_to_load)
                result = original_load(path_to_load)
                if len(calls) == 3:
                    return result[:-1]
                return result

            with patch('builtins.input', return_value=reply):
                with patch('series_dictionary.load', side_effect=verify):
                    with redirect_stdout(io.StringIO()) as output:
                        with self.assertRaisesRegex(ValueError, '保存後の辞書'):
                            update_dictionary(path)
            self.assertEqual(calls[-1], path)
            self.assertNotIn('DICTIONARY_UPDATE OK', output.getvalue())

    def test_dictionary_read_shows_spelling_and_both_readings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dictionary.tsv'
            path.write_text(self.header + self.valid, encoding='utf-8')
            with patch('builtins.input', return_value='{"read":true}'):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertTrue(read_dictionary(path))
            self.assertIn('DICTIONARY_MATCH_HINTS', output.getvalue())
            self.assertIn('["Sample SDK", "サンプルエスディケー", "さんぷるえすでぃけー"]', output.getvalue())
            self.assertEqual(path.read_text(encoding='utf-8'), self.header + self.valid)


if __name__=='__main__':
    unittest.main()
