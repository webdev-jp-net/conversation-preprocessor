"""Interactive maintenance of a series vocabulary."""
import csv
import json
import re
import tempfile
from pathlib import Path

HEADER = ('表記', '読み', '種別')


def dictionary_path(root, output):
    recordings = root / 'recordings'
    if output.is_relative_to(recordings) and len(output.relative_to(recordings).parts) == 3:
        return output.parent.parent / 'dictionary.tsv'
    return None


def entry(value):
    if (not isinstance(value, list) or len(value) != 3 or
            any(not isinstance(v, str) or not v.strip() or v != v.strip() or
                any(c in v for c in '\t\r\n') for v in value)):
        raise ValueError('表記・読み・種別の3列を指定してください')
    if any(v.startswith(('#', '※', '//')) or
           any(mark in v for mark in ('（', '）', '(', ')', '【', '】', '［', '］', '※'))
           for v in value):
        raise ValueError('辞書の各列には用語・読み・種別のみを指定し、注釈やコメントを入れないでください')
    if not re.fullmatch(r"[ァ-ヺー]+", value[1]):
        raise ValueError("読みは全角カタカナで指定してください")
    return tuple(value)


def reading_order(row):
    return row[1], row[0], row[2]


def load(path):
    if not path.exists():
        return []
    with path.open(encoding='utf-8', newline='') as stream:
        reader = csv.reader(stream, delimiter='\t')
        if tuple(next(reader, [])) != HEADER:
            raise ValueError('辞書のヘッダーが不正です')
        rows = [entry(row) for row in reader]
    if len(set(rows)) != len(rows):
        raise ValueError('辞書に重複があります')
    if rows != sorted(rows, key=reading_order):
        raise ValueError("辞書を読み順に並べてください")
    return rows


def read_dictionary(path):
    if not path.exists():
        print('DICTIONARY_READ 該当なし（辞書未作成）', flush=True)
        return False
    rows = load(path)
    print('DICTIONARY_READ', path, flush=True)
    print('\t'.join(HEADER), flush=True)
    for row in rows:
        print('\t'.join(row), flush=True)
    print('DICTIONARY_MATCH_HINTS', flush=True)
    for spelling, reading, _ in rows:
        hiragana = ''.join(chr(ord(char) - 0x60) if 'ァ' <= char <= 'ヶ' else char
                           for char in reading)
        print(json.dumps(list(dict.fromkeys((spelling, reading, hiragana))), ensure_ascii=False),
              flush=True)
    while True:
        print('辞書全文を参照して {"read":true} を送ってください', flush=True)
        try:
            if json.loads(input()) == {'read': True}:
                return True
        except ValueError:
            pass


def update_dictionary(path):
    rows = load(path)
    print('DICTIONARY_UPDATE', path, flush=True)
    while True:
        print('今回判明した用語の追加・訂正を送ってください', flush=True)
        try:
            reply = json.loads(input())
            if not isinstance(reply, dict) or set(reply) != {'add', 'replace'}:
                raise ValueError('add と replace を指定してください')
            if not all(isinstance(reply[key], list) for key in reply):
                raise ValueError('add と replace は配列にしてください')
            updated = list(rows)
            for change in reply['replace']:
                if not isinstance(change, list) or len(change) != 2:
                    raise ValueError('訂正前と訂正後の行を指定してください')
                old, new = map(entry, change)
                updated[updated.index(old)] = new
            for value in reply['add']:
                row = entry(value)
                if row not in updated:
                    updated.append(row)
            if len(set(updated)) != len(updated):
                raise ValueError('辞書に重複があります')
            updated.sort(key=reading_order)
            break
        except ValueError as exc:
            print('DICTIONARY_UPDATE 再送', exc, flush=True)
    if updated != rows or not path.exists():
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=path.parent,
                                         delete=False) as stream:
            temp = Path(stream.name)
            try:
                writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
                writer.writerow(HEADER)
                writer.writerows(updated)
                stream.close()
                if load(temp) != updated:
                    raise ValueError("辞書の書き込み内容が更新結果と一致しません")
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
    if not path.is_file() or load(path) != updated:
        raise ValueError('保存後の辞書が更新結果と一致しません')
    print('DICTIONARY_UPDATE OK', flush=True)


def main():
    import argparse

    parser = argparse.ArgumentParser(description='シリーズ辞書の単独メンテナンス')
    parser.add_argument('series_id', help='シリーズID')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / 'recordings'
    series = root / args.series_id
    if (not args.series_id or Path(args.series_id).name != args.series_id
            or args.series_id in ('.', '..') or not series.is_dir()
            or series.resolve().parent != root.resolve()):
        parser.error('既存のシリーズIDを指定してください')
    path = series / 'dictionary.tsv'
    read_dictionary(path)
    update_dictionary(path)


if __name__ == '__main__':
    main()
