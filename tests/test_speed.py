"""Check the playback clock independently of the modem and recovery loop."""

import math
import struct
import tempfile
import unittest
from pathlib import Path

from encodaurex.modem import ModemError, SAMPLE_RATE
from encodaurex.speed import Speed, simulate_file
from test_modem import read_pcm, write_pcm


class SpeedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source = self.directory / "source.wav"
        self.output = self.directory / "capture.wav"
        self.count = 4096
        write_pcm(self.source, [v for i in range(self.count) for v in (i, -i)])

    def test_zero_speed_change_is_identical(self):
        self.assertEqual(simulate_file(self.source, self.output), self.count)
        self.assertEqual(self.source.read_bytes(), self.output.read_bytes())

    def test_constant_speed_duration_interpolation_and_tail(self):
        for offset in (-1, 1):
            with self.subTest(offset=offset):
                velocity = 1 + offset / 100
                count = simulate_file(self.source, self.output, Speed(offset=offset))
                self.assertEqual(count, math.ceil(self.count / velocity))
                params, samples = read_pcm(self.output)
                self.assertEqual(params.nframes, count)
                for frame in range(count):
                    expected = min(frame * velocity, self.count - 1)
                    left, right = samples[2 * frame:2 * frame + 2]
                    self.assertEqual(left, -right)
                    self.assertLessEqual(abs(left - expected), 0.501)
                self.assertLess((count - 1) * velocity, self.count)
                self.assertGreaterEqual(count * velocity, self.count)
                self.output.unlink()

    def test_periodic_clock_matches_integral_and_channels(self):
        speed = Speed(offset=-0.7, wow=0.35, flutter=0.12, wow_hz=1.3,
                      flutter_hz=7.1, wow_phase=31, flutter_phase=127)
        count = simulate_file(self.source, self.output, speed, lead=7 / SAMPLE_RATE)
        samples = read_pcm(self.output)[1]
        self.assertEqual(samples[:14].tolist(), [0] * 14)

        def position(frame):
            seconds = frame / SAMPLE_RATE
            result = frame * (1 + speed.offset / 100)
            for depth, hz, degrees in ((speed.wow, speed.wow_hz, speed.wow_phase),
                                       (speed.flutter, speed.flutter_hz, speed.flutter_phase)):
                phase = math.radians(degrees)
                result += depth * SAMPLE_RATE / (100 * math.tau * hz) * (
                    math.cos(phase) - math.cos(math.tau * hz * seconds + phase))
            return result

        previous = -1
        for frame in range(count - 7):
            left, right = samples[2 * (frame + 7):2 * (frame + 8)]
            self.assertEqual(left, -right)
            self.assertGreaterEqual(left, previous)
            self.assertLessEqual(abs(left - min(position(frame), self.count - 1)), 0.501)
            previous = left
        self.assertLess(position(count - 8), self.count)
        self.assertGreaterEqual(position(count - 7), self.count)

    def test_invalid_controls_leave_no_output(self):
        cases = (Speed(offset=11), Speed(wow=-1), Speed(flutter=-1),
                 Speed(offset=9, wow=1, flutter=0.1), Speed(wow_hz=0),
                 Speed(flutter_hz=101), Speed(wow_phase=math.inf),
                 Speed(offset=math.nan))
        for speed in cases:
            with self.subTest(speed=speed), self.assertRaises(ModemError):
                simulate_file(self.source, self.output, speed)
            self.assertFalse(self.output.exists())
        for lead in (-0.1, 2.1, math.nan):
            with self.subTest(lead=lead), self.assertRaises(ModemError):
                simulate_file(self.source, self.output, lead=lead)
            self.assertFalse(self.output.exists())

    def test_malformed_input_and_overwrites(self):
        original = self.source.read_bytes()
        with self.assertRaises(FileExistsError):
            simulate_file(self.source, self.source)
        self.assertEqual(self.source.read_bytes(), original)
        self.output.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            simulate_file(self.source, self.output)
        self.assertEqual(self.output.read_bytes(), b"keep")
        self.output.unlink()
        body = b"JUNK" + struct.pack("<I", 100) + b"xx"
        self.source.write_bytes(b"RIFF" + struct.pack("<I", len(body) + 4) + b"WAVE" + body)
        with self.assertRaises(ModemError):
            simulate_file(self.source, self.output)
        self.assertEqual(set(self.directory.iterdir()), {self.source})


if __name__ == "__main__":
    unittest.main()
