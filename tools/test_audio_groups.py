from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from transcribe import audio_groups, enhance_groups, run
from review import windows
from relisten import unresolved_plan


class AudioGroupTest(unittest.TestCase):
    def test_merge_across_reasons(self):
        turns=[dict(start=a,end=b) for a,b in [(0,1),(1.5,3),(2,4),(8,9)]]
        issues={'聞き直し':[1,3], '話者未確認':[2,3,4]}
        self.assertEqual(unresolved_plan(turns,issues,9),[
            dict(start=0,end=4.6,turns=[1,2,3]),
            dict(start=7.4,end=9,turns=[4])])
        self.assertEqual(unresolved_plan(turns,{},9),[])

    def test_nested_and_adjacent(self):
        items=[(6,8,4),(1,4,1),(2,3,2),(5.2,5.5,3),(10,11,5)]
        self.assertEqual([len(g) for g in audio_groups(items)],[4,1])
        self.assertEqual(list(audio_groups([])),[])

    def test_long_playback(self):
        self.assertEqual(list(windows(80,[(2,24),(24,28)])),[(1.4,23),(23,28.6)])

    def test_single_enhancement_preserves_lengths(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            def ff(*args):
                run('ffmpeg','-v','error','-y',*args)
            def clip(path,a,b):
                ff('-f','lavfi','-i','sine=frequency=440:sample_rate=16000','-t',b-a,path)
            def copy(*args):
                Path(args[-1]).write_bytes(Path(args[-3]).read_bytes())
            parts=[(2,3,1),(2.5,4,2),(5,6,3)]
            for _,_,n in parts:
                (root/'evidence'/f'{n:05}').mkdir(parents=True)
            with patch('transcribe.run',side_effect=copy) as enhance:
                enhance_groups(root,parts,clip,ff)
                enhance.assert_called_once()
            for a,b,n in parts:
                with wave.open(str(root/'evidence'/f'{n:05}'/'clean.wav')) as w:
                    self.assertEqual(w.getnframes(),(b-a)*16000)


if __name__=='__main__':
    unittest.main()
