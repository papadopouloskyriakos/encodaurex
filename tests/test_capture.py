"""An independent cubic capture with triangular drift and chirped flutter."""

import array
import hashlib
import math
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from encodaurex import modem as m
from test_modem import ROOT, read_pcm, write_pcm


def chirped_capture(source: Path, destination: Path) -> int:
    samples = read_pcm(source)[1]
    count = len(samples) // 2
    output = array.array("h", [0] * (1777 * 2))
    position = 0.0
    frame = 0
    while position < count:
        index = math.floor(position)
        fraction = position - index
        for channel in (0, 1):
            a, b, c, d = [samples[2 * min(max(index + step, 0), count - 1) + channel]
                          for step in (-1, 0, 1, 2)]
            value = b + 0.5 * fraction * (c - a + fraction * (
                2 * a - 5 * b + 4 * c - d + fraction * (3 * (b - c) + d - a)))
            output.append(round(value))
        seconds = frame / 48000
        triangle = 4 * abs((0.43 * seconds + 0.17) % 1 - 0.5) - 1
        velocity = 0.996 + 0.0032 * triangle + 0.0011 * math.sin(
            math.tau * (5.2 * seconds + 0.025 * seconds**2) + 0.7)
        position += velocity
        frame += 1
    write_pcm(destination, output)
    return frame + 1777


class IndependentCaptureTests(unittest.TestCase):
    def test_long_chirped_capture_without_source_or_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, original, capture, output = (root / name for name in (
                "payload.bin", "original.wav", "capture.wav", "decoded.bin"))
            source.write_bytes(random.Random(91273).randbytes(32769))
            expected = hashlib.sha256(source.read_bytes()).digest()
            m.encode_file(source, original)
            source.unlink()
            frames = chirped_capture(original, capture)
            original.unlink()
            result = subprocess.run(
                [sys.executable, "-B", "-m", "encodaurex", "decode", "--recover",
                 str(capture), str(output)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.stat().st_size, 32769)
            self.assertEqual(hashlib.sha256(output.read_bytes()).digest(), expected)
            self.assertEqual(read_pcm(capture)[0].nframes, frames)
            output.unlink()
            with self.assertRaises(m.ModemError):
                m.decode_file(capture, output)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
