"""Optional real CPU graphs exercise the hybrid adapter without NPU claims."""

import os
import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from encodaurex.hybrid import HybridDecoder, play
from encodaurex.inference import Decoder, Segment, unpack
from encodaurex.modem import ModemError
from encodaurex.npu import read_split, session


class HybridSafetyTests(unittest.TestCase):
    def test_bad_input_and_existing_output_before_any_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination = root / "bad.ecdc", root / "out.wav"
            source.write_bytes(b"not an ECDC file")
            args = argparse.Namespace(input=source, output=destination)
            with patch("encodaurex.hybrid.HybridDecoder") as load:
                with self.assertRaises(ModemError):
                    play(args)
                load.assert_not_called()
                self.assertFalse(destination.exists())
                destination.write_bytes(b"keep")
                with self.assertRaises(FileExistsError):
                    play(args)
                self.assertEqual(destination.read_bytes(), b"keep")


@unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_SPLIT") and os.environ.get("ENCODAUREX_TEST_ONNX"),
                     "optional real graphs not selected")
class HybridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.decoder = HybridDecoder(Path(os.environ["ENCODAUREX_TEST_SPLIT"]),
                                    Path(os.environ["ENCODAUREX_TEST_ONNX"]))
        cls.back = session(read_split(Path(os.environ["ENCODAUREX_TEST_SPLIT"]))["back.onnx"])

    def test_real_graph_boundary_and_short_tail(self):
        import numpy as np
        owner = self
        class CPUProxy:
            observation = {"test_proxy": True}
            def run(self, data):
                features = np.frombuffer(data, "<f2").astype(np.float32).reshape(1, 512, 1, 150)
                return owner.back.run(None, {"features": features})[0].astype("<f2").tobytes()
        self.decoder.network = CPUProxy()
        for books in (2, 4):
            for tokens in (1, 2, 150):
                bits = books * tokens * 10
                packed = bytes((bits + 7) // 8)
                seg = Segment(0, tokens, .1, packed)
                actual = self.decoder.decode(seg, books)
                expected = self.decoder.fallback.decode(seg, books)
                self.assertEqual(actual.shape, expected.shape)
                self.assertTrue(np.isfinite(actual).all())
                if tokens < 150:
                    np.testing.assert_array_equal(actual, expected)
                else:
                    self.assertLess(np.max(np.abs(actual - expected)), .001)
        with self.assertRaises(ModemError):
            self.decoder.decode(Segment(0, 0, .1, b""), 4)
        self.decoder.network = None
        with self.assertRaisesRegex(ModemError, "not active"):
            self.decoder.decode(Segment(0, 150, .1, bytes(750)), 4)

    def test_bad_output_does_not_become_pcm(self):
        import numpy as np
        class Broken:
            def run(self, data):
                return np.full(96000, np.nan, "<f2").tobytes()
        self.decoder.network = Broken()
        with self.assertRaisesRegex(ModemError, "nonfinite"):
            self.decoder.decode(Segment(0, 150, .1, bytes(750)), 4)
        self.decoder.network = None


if __name__ == "__main__":
    unittest.main()
