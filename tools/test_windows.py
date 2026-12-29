import unittest

from review import windows


class WindowsTest(unittest.TestCase):
    def test_long_playback(self):
        self.assertEqual(list(windows(80,[(2,24),(24,28)])),[(1.4,23),(23,28.6)])


if __name__=='__main__':
    unittest.main()
