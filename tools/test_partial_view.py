"""画像を作れなかったときに、画面を見た記録が残らないことを確認する。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import partial_view
from evidence import entries


class PartialViewTest(unittest.TestCase):
    def test_only_a_picture_counts_as_a_look(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root/'output').mkdir()
            (root/'output/metadata.json').write_text(json.dumps(dict(initial='.')))
            (root/'processing.json').write_text(json.dumps(dict(duration=9, source='x')))
            image = root/'view.png'
            image.write_bytes(b'old')
            with patch.object(partial_view, 'media', return_value='x'), patch.object(partial_view.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, '前後1秒'):
                    partial_view.view(root, 1., 1.1, image)
                self.assertEqual(entries(root, 'seen'), [])
                run.side_effect = lambda *a, **k: image.write_bytes(b'new')
                partial_view.view(root, 0., 2., image)
                self.assertEqual(len(entries(root, 'seen')), 1)


if __name__ == '__main__':
    unittest.main()
