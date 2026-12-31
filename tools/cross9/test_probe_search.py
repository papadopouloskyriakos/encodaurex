"""Check the streaming FFT against the cold receiver on the same stereo windows."""
import unittest

from probe_search import cc, fb, np, tags
from radio import tag
from stream import find_probe


class ProbeSearchTests(unittest.TestCase):
    def test_adjacent_predictions_preserve_probe_phase(self):
        origin, frame = 301, 24001
        clip = np.zeros((48000, 2), dtype='<i4')
        chirp = cc.five_receive.reference(cc.five_receive.WIDE)
        clip[frame:frame+len(chirp)] = np.int32(chirp[:, None]*2**29)
        class Input:
            def window(self, lo, hi):
                return clip[lo:hi]
        fb.rx.SCALE = 2**31
        for predicted in (frame-1, frame, frame+2):
            pos, speed, score = find_probe(Input(), predicted, 1., origin)
            self.assertEqual((pos, speed), (frame, 1.))
            self.assertGreater(score, .9)

    def test_valid_window_edges_and_silence(self):
        fb.rx.SCALE = 2**31
        for wide, chirp, baseline in (
            (False, tag(), cc.wide_headers.fine_tags),
            (True, cc.five_receive.reference(cc.five_receive.WIDE), cc.five_receive.wide_tags),
        ):
            stereo = np.int32(np.column_stack((chirp, -chirp*.65))*2**29)
            quiet = np.zeros((14561, 2), dtype='<i4')
            for raw in (np.vstack((stereo, quiet)), np.vstack((quiet, stereo)), quiet, quiet[:31]):
                expected = baseline(raw)
                found = tags(raw, wide)
                self.assertEqual([(p,s) for p,s,_ in expected], [(p,s) for p,s,_ in found])
                np.testing.assert_allclose([r for _,_,r in found], [r for _,_,r in expected],
                                           atol=1.e-12, rtol=0.)


if __name__ == '__main__':
    unittest.main()
