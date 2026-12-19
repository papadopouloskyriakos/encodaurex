"""Exercise recovered timing on complete captures and reject damaged data."""

import array
import math
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from encodaurex import modem as m
from encodaurex.speed import Speed, simulate_file
from test_modem import ROOT, packet_frames, read_pcm, wire_packet, write_pcm


class TimingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source = self.directory / "payload.bin"
        self.original = self.directory / "original.wav"
        self.capture = self.directory / "capture.wav"
        self.output = self.directory / "decoded.bin"

    def encode(self, payload):
        self.source.write_bytes(payload)
        stats = m.encode_file(self.source, self.original)
        self.source.unlink()
        return stats

    def recovered(self, payload):
        stats = m.decode_file(self.capture, self.output, recover=True)
        self.assertEqual(self.output.read_bytes(), payload)
        self.assertEqual(stats.audio_frames, read_pcm(self.capture)[0].nframes)
        self.output.unlink()
        return stats

    def rejected(self, pattern=".", recover=True):
        before = set(self.directory.iterdir())
        with self.assertRaisesRegex(m.ModemError, pattern):
            m.decode_file(self.capture, self.output, recover=recover)
        self.assertEqual(before, set(self.directory.iterdir()))

    def test_clean_empty_odd_and_packet_boundaries(self):
        for size in (0, 1, 1024, 1025, 8193):
            with self.subTest(size=size):
                payload = bytes(i % 256 for i in range(size))
                encoded = self.encode(payload)
                self.capture.write_bytes(self.original.read_bytes())
                self.assertEqual(self.recovered(payload), encoded)
                fixed = m.decode_file(self.capture, self.output)
                self.assertEqual(self.output.read_bytes(), payload)
                self.assertEqual(fixed, encoded)
                self.output.unlink()
                self.original.unlink()

    def test_constant_offsets_wow_flutter_and_phases(self):
        payload = random.Random(1729).randbytes(8193)
        self.encode(payload)
        cases = (Speed(offset=0.1), Speed(offset=-0.1), Speed(offset=1),
                 Speed(offset=-1), Speed(wow=0.3), Speed(flutter=0.1),
                 Speed(wow=0.3, flutter=0.1),
                 Speed(offset=-1, wow=0.3, flutter=0.1, wow_phase=73, flutter_phase=191),
                 Speed(offset=1, wow=0.3, flutter=0.1, wow_phase=217, flutter_phase=41))
        for speed in cases:
            with self.subTest(speed=speed):
                simulate_file(self.original, self.capture, speed)
                self.recovered(payload)
                if speed.offset or speed.wow:
                    self.rejected(recover=False)
                else:
                    m.decode_file(self.capture, self.output)
                    self.assertEqual(self.output.read_bytes(), payload)
                    self.output.unlink()
                self.capture.unlink()

    def test_same_length_wow_flutter_requires_local_timing(self):
        payload = random.Random(773).randbytes(8193)
        encoded = self.encode(payload)
        self.assertEqual(encoded.audio_frames, 345720)
        duration = encoded.duration
        speed = Speed(wow=0.35, flutter=0.12, wow_hz=4 / duration, flutter_hz=57 / duration)
        count = simulate_file(self.original, self.capture, speed)
        self.assertIn(count, (encoded.audio_frames, encoded.audio_frames + 1))
        if count != encoded.audio_frames:
            samples = read_pcm(self.capture)[1]
            write_pcm(self.capture, samples[:-2])
        self.assertEqual(read_pcm(self.capture)[0].nframes, encoded.audio_frames)
        displacement = [sum(depth * m.SAMPLE_RATE / (100 * math.tau * hz) * (
            1 - math.cos(math.tau * hz * frame / m.SAMPLE_RATE))
            for depth, hz in ((speed.wow, speed.wow_hz), (speed.flutter, speed.flutter_hz)))
            for frame in range(0, encoded.audio_frames, 100)]
        self.assertGreater(max(displacement) - min(displacement), 98)
        self.assertLess(max(displacement) - min(displacement), 100)
        self.rejected(recover=False)
        self.recovered(payload)

    def test_unaligned_noisy_lead_and_early_click(self):
        payload = random.Random(44).randbytes(4097)
        self.encode(payload)
        speed = Speed(offset=-0.46, wow=0.35, flutter=0.12,
                      wow_phase=31, flutter_phase=127)
        simulate_file(self.original, self.capture, speed, lead=4807 / m.SAMPLE_RATE)
        samples = read_pcm(self.capture)[1]
        samples[200:202] = array.array("h", [16000, -16000])
        write_pcm(self.capture, samples)
        self.recovered(payload)
        noise = random.Random(150)
        for index, value in enumerate(samples):
            samples[index] = round(value * (0.46, 0.64)[index % 2] + noise.gauss(0, 150))
        samples[200:202] = array.array("h", [16000, -16000])
        write_pcm(self.capture, samples)
        self.recovered(payload)

    def test_repetitive_data_keeps_clock_running(self):
        payload = b"\x00" * 8192 + b"\xff" * 8192 + b"\x55" * 8193
        self.encode(payload)
        simulate_file(self.original, self.capture,
                      Speed(offset=0.8, wow=0.35, flutter=0.12, wow_phase=91), lead=37 / 48000)
        self.recovered(payload)

    def test_channel_loss_swap_duplicate_and_crc(self):
        self.encode(bytes(range(256)) * 5)
        original = read_pcm(self.original)[1]
        for fault in ("dropout", "left dropout", "right dropout", "swapped", "duplicate", "crc"):
            with self.subTest(fault=fault):
                samples = array.array("h", original)
                if fault == "dropout":
                    samples[4000:4200] = array.array("h", [0] * 200)
                elif fault in ("left dropout", "right dropout"):
                    channel = 0 if fault == "left dropout" else 1
                    for frame in range(2000, 2100):
                        samples[frame * 2 + channel] = 0
                elif fault == "swapped":
                    samples[::2], samples[1::2] = samples[1::2], samples[::2]
                elif fault == "duplicate":
                    samples[1::2] = samples[::2]
                else:
                    start = (1 + 4 * (8 + 9)) * 20
                    for frame in range(start, start + 20):
                        samples[frame * 2] *= -1
                write_pcm(self.capture, samples)
                self.rejected("CRC-32" if fault == "crc" else "weak signal|channel identity")

    def test_truncation_missing_end_and_packet_loss(self):
        self.encode(bytes(range(256)) * 9)
        samples = read_pcm(self.original)[1]
        first = packet_frames(1024) * 2
        cases = (samples[:-6], samples[:-40], samples[:-2660 * 2],
                 samples[first:], samples[:first] + samples[first * 2:])
        for damaged in cases:
            with self.subTest(length=len(damaged)):
                write_pcm(self.capture, damaged)
                self.rejected("truncated|sequence")
        self.capture.write_bytes(self.original.read_bytes()[:-4])
        self.rejected("RIFF|truncated")

    def test_trailing_tolerance_and_lead_bound(self):
        payload = b"trailing input"
        self.encode(payload)
        samples = read_pcm(self.original)[1]
        write_pcm(self.capture, samples.tolist() + [0] * 24000)
        self.recovered(payload)
        write_pcm(self.capture, samples.tolist() + [0] * 24100)
        self.rejected("trailing PCM")
        write_pcm(self.capture, samples.tolist() + [2000] * 100)
        self.rejected("unexpected signal")
        write_pcm(self.capture, [0] * 192100 + samples.tolist())
        self.rejected("onset")

    def test_malformed_headers_and_end_record(self):
        cases = ((0, 0, 1025, b"", 1), (0, 0, 1, b"x", 2),
                 (1, 1, 0, b"\0" * 12, 1), (0, 1, 0, b"\0" * 11 + b"\1", 1))
        for sequence, kind, length, body, version in cases:
            packets = [wire_packet(channel, sequence, kind, length, body, version)
                       for channel in (0, 1)]
            raw = array.array("h", m._modulate(*packets))
            if sys.byteorder != "little":
                raw.byteswap()
            write_pcm(self.capture, raw)
            self.rejected("length|version|sequence|end record")

    def test_cli_separate_process_and_no_overwrite(self):
        payload = random.Random(32).randbytes(1025)
        self.encode(payload)

        def cli(*args):
            return subprocess.run([sys.executable, "-B", "-m", "encodaurex", *map(str, args)],
                                  cwd=ROOT, capture_output=True, text=True)

        simulated = cli("simulate", self.original, self.capture, "--offset", "-1",
                        "--wow", "0.3", "--flutter", "0.1", "--lead", "0.101")
        self.assertEqual(simulated.returncode, 0, simulated.stderr)
        self.original.unlink()
        decoded = cli("decode", "--recover", self.capture, self.output)
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        self.assertEqual(self.output.read_bytes(), payload)
        again = cli("decode", "--recover", self.capture, self.output)
        self.assertEqual(again.returncode, 1)
        self.assertNotIn("Traceback", again.stderr)
        self.assertEqual(self.output.read_bytes(), payload)
        self.capture.write_bytes(b"not a WAV")
        bad = cli("decode", "--recover", self.capture, self.directory / "bad.bin")
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn("Traceback", bad.stderr)
        self.assertFalse((self.directory / "bad.bin").exists())


if __name__ == "__main__":
    unittest.main()
