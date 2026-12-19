"""Exercise real PCM, independent decoding, framing faults, and safe output."""

import array
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zlib
from pathlib import Path
from unittest import mock

from encodaurex import modem as m

ROOT = Path(__file__).resolve().parents[1]


def read_pcm(path):
    with wave.open(str(path), "rb") as reader:
        params = reader.getparams()
        samples = array.array("h", reader.readframes(reader.getnframes()))
    if sys.byteorder != "little":
        samples.byteswap()
    return params, samples


def write_pcm(path, samples, channels=2, width=2, rate=48000):
    pcm = array.array("h", samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    with wave.open(str(path), "wb") as writer:
        writer.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        writer.writeframes(pcm.tobytes())


def packet_frames(payload_length):
    return (1 + 4 * (8 + 9 + (payload_length + 1) // 2 + 4)) * 20


def wire_packet(channel, sequence, kind, length, body, version=1):
    header = struct.pack(">BBBIH", version, channel, kind, sequence, length)
    return bytes.fromhex("d391c5a76e28b04f") + header + body + struct.pack(">I", zlib.crc32(header + body))


class ModemTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.source = self.directory / "input.bin"
        self.wav = self.directory / "signal.wav"
        self.output = self.directory / "recovered.bin"

    def encode(self, payload):
        self.source.write_bytes(payload)
        stats = m.encode_file(self.source, self.wav)
        self.source.unlink()
        return stats

    def reject(self, pattern):
        existing = set(self.directory.iterdir())
        with self.assertRaisesRegex(m.ModemError, pattern):
            m.decode_file(self.wav, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(existing, set(self.directory.iterdir()))

    def test_independent_round_trips_and_audio_accounting(self):
        for size in (0, 1, 257, 1023, 1024, 1025, 3089):
            with self.subTest(size=size):
                payload = bytes((i * 73 + i // 251) % 256 for i in range(size))
                encoded = self.encode(payload)
                recovered = m.decode_file(self.wav, self.output)
                self.assertEqual(self.output.read_bytes(), payload)
                self.assertEqual(encoded, recovered)
                params, samples = read_pcm(self.wav)
                self.assertEqual(params[:3], (2, 2, 48000))
                expected_frames = 2660 + sum(packet_frames(min(1024, size - i))
                                            for i in range(0, size, 1024))
                self.assertEqual(params.nframes, expected_frames)
                self.assertEqual(encoded.audio_frames, len(samples) // 2)
                self.assertAlmostEqual(encoded.payload_kbit_s,
                                       size * 8 / (expected_frames / 48000) / 1000)
                self.wav.unlink()
                self.output.unlink()

    def test_all_byte_values_and_deterministic_wav(self):
        payload = bytes(range(256)) * 5 + b"\x00\xff\x81"
        self.source.write_bytes(payload)
        second = self.directory / "second.wav"
        m.encode_file(self.source, self.wav)
        m.encode_file(self.source, second)
        self.assertEqual(self.wav.read_bytes(), second.read_bytes())
        self.source.unlink()
        m.decode_file(self.wav, self.output)
        self.assertEqual(self.output.read_bytes(), payload)

    def test_gain_and_seeded_noise(self):
        payload = random.Random(1729).randbytes(8193)
        self.encode(payload)
        params, samples = read_pcm(self.wav)
        noise = random.Random(7331)
        impaired = [round(sample * 0.5) + noise.randint(-200, 200) for sample in samples]
        write_pcm(self.wav, impaired)
        stats = m.decode_file(self.wav, self.output)
        self.assertEqual(self.output.read_bytes(), payload)
        self.assertEqual(stats.audio_frames, params.nframes)

    def test_missing_swapped_and_duplicated_channels(self):
        self.encode(bytes(range(256)) * 5)
        original = read_pcm(self.wav)[1]
        for fault in ("left dropout", "right dropout", "swapped", "duplicated"):
            with self.subTest(fault=fault):
                samples = array.array("h", original)
                for i in range(0, len(samples), 2):
                    left, right = samples[i:i + 2]
                    if fault == "left dropout":
                        samples[i] = 0
                    elif fault == "right dropout":
                        samples[i + 1] = 0
                    elif fault == "swapped":
                        samples[i], samples[i + 1] = right, left
                    else:
                        samples[i + 1] = left
                write_pcm(self.wav, samples)
                self.reject("weak signal|channel identity")

    def test_corrupted_payload_is_rejected_by_crc(self):
        self.encode(bytes(range(256)))
        samples = read_pcm(self.wav)[1]
        first_payload_symbol = (1 + 4 * (8 + 9)) * 20
        for frame in range(first_payload_symbol, first_payload_symbol + 20):
            samples[frame * 2] *= -1
        write_pcm(self.wav, samples)
        self.reject("CRC-32")

    def test_truncated_container_and_partial_symbol(self):
        self.encode(b"some bytes")
        original = self.wav.read_bytes()
        for size in (0, 8, 24, len(original) - 1, len(original) - 80):
            with self.subTest(size=size):
                self.wav.write_bytes(original[:size])
                self.reject("RIFF|truncated")
        self.wav.write_bytes(original)
        samples = read_pcm(self.wav)[1]
        write_pcm(self.wav, samples[:-2])
        self.reject("aligned symbols")

    def test_complete_final_packets_dropped(self):
        self.encode(bytes(range(256)) * 8 + b"last block")
        samples = read_pcm(self.wav)[1]
        for frames in (packet_frames(1024), packet_frames(1024) * 2,
                       packet_frames(1024) * 2 + packet_frames(10)):
            with self.subTest(frames=frames):
                write_pcm(self.wav, samples[:frames * 2])
                self.reject("missing end record")

    def test_dropped_or_repeated_packet(self):
        self.encode(bytes(range(256)) * 12)
        samples = read_pcm(self.wav)[1]
        size = packet_frames(1024) * 2
        for changed in (samples[:size] + samples[size * 2:], samples[:size] + samples):
            write_pcm(self.wav, changed)
            self.reject("sequence")

    def test_wrong_format(self):
        self.encode(b"format")
        samples = read_pcm(self.wav)[1]
        for channels, width, rate in ((1, 2, 48000), (2, 1, 48000), (2, 2, 44100)):
            with self.subTest(channels=channels, width=width, rate=rate):
                write_pcm(self.wav, samples, channels, width, rate)
                self.reject("48 kHz, 16-bit, stereo PCM")

    def test_malformed_wav_chunks(self):
        for body in (b"", b"fmt " + struct.pack("<I", 4) + b"\x01\x00\x02\x00",
                     b"data" + struct.pack("<I", 0),
                     b"JUNK" + struct.pack("<I", 100) + b"xx"):
            self.wav.write_bytes(b"RIFF" + struct.pack("<I", len(body) + 4) + b"WAVE" + body)
            self.reject("malformed or unsupported WAV")

    def test_extra_pcm_and_misaligned_start(self):
        self.encode(b"alignment")
        samples = read_pcm(self.wav)[1]
        write_pcm(self.wav, samples + array.array("h", [0] * 40))
        self.reject("after end record")
        write_pcm(self.wav, array.array("h", [0] * 40) + samples)
        self.reject("weak signal")

    def test_invalid_headers_fail_before_body_read(self):
        for version, kind, length, number, pattern in (
            (2, 0, 1, 0, "version"),
            (1, 2, 1, 0, "kind"),
            (1, 0, 65535, 0, "length"),
            (1, 0, 0, 0, "length"),
            (1, 1, 1, 0, "length"),
            (1, 0, 1, 5, "sequence"),
        ):
            with self.subTest(version=version, kind=kind, length=length, number=number):
                packets = [wire_packet(channel, number, kind, length, b"", version)
                           for channel in (0, 1)]
                with wave.open(str(self.wav), "wb") as writer:
                    writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                    writer.writeframes(m._modulate(*packets))
                self.reject(pattern)

    def test_end_length_and_whole_payload_crc(self):
        for length, checksum in ((1, 0), (0, 1)):
            packets = [wire_packet(channel, 0, 1, 0, struct.pack(">QI", length, checksum))
                       for channel in (0, 1)]
            with wave.open(str(self.wav), "wb") as writer:
                writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                writer.writeframes(m._modulate(*packets))
            self.reject("end record")

    def test_input_size_limit(self):
        with self.source.open("wb") as payload:
            payload.truncate(m.MAX_PAYLOAD + 1)
        with self.assertRaisesRegex(m.ModemError, "16 MiB"):
            m.encode_file(self.source, self.wav)
        self.assertFalse(self.wav.exists())

    def test_no_overwrites_or_input_replacement(self):
        self.source.write_bytes(b"keep the source")
        m.encode_file(self.source, self.wav)
        self.output.write_bytes(b"keep the output")
        operations = (
            lambda: m.encode_file(self.source, self.output),
            lambda: m.decode_file(self.wav, self.output),
            lambda: m.demo_file(self.output),
            lambda: m.calibrate_file(self.output),
            lambda: m.encode_file(self.source, self.source),
            lambda: m.decode_file(self.wav, self.wav),
        )
        for operation in operations:
            with self.assertRaises(FileExistsError):
                operation()
        self.assertEqual(self.source.read_bytes(), b"keep the source")
        self.assertEqual(self.output.read_bytes(), b"keep the output")
        broken = self.directory / "broken"
        broken.symlink_to(self.directory / "missing")
        with self.assertRaises(FileExistsError):
            m.encode_file(self.source, broken)
        self.assertTrue(broken.is_symlink())

    def test_output_race_preserves_other_writer(self):
        self.source.write_bytes(b"test")
        original_link = os.link

        def competing_writer(source, destination):
            Path(destination).write_bytes(b"other work")
            original_link(source, destination)

        with mock.patch.object(m.os, "link", side_effect=competing_writer):
            with self.assertRaises(FileExistsError):
                m.encode_file(self.source, self.wav)
        self.assertEqual(self.wav.read_bytes(), b"other work")
        self.assertEqual(set(self.directory.iterdir()), {self.source, self.wav})

    def test_cli_separate_process_and_failures(self):
        payload = bytes(range(256)) * 4 + b"odd"
        self.source.write_bytes(payload)

        def cli(*args):
            return subprocess.run([sys.executable, "-B", "-m", "encodaurex", *map(str, args)],
                                  cwd=ROOT, capture_output=True, text=True)

        encoded = cli("encode", self.source, self.wav)
        self.assertEqual(encoded.returncode, 0, encoded.stderr)
        self.source.unlink()
        decoded = cli("decode", self.wav, self.output)
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        self.assertEqual(self.output.read_bytes(), payload)
        self.assertIn("net verified payload", decoded.stdout)
        again = cli("decode", self.wav, self.output)
        self.assertEqual(again.returncode, 1)
        self.assertNotIn("Traceback", again.stderr)
        self.wav.write_bytes(b"not a WAV")
        bad = cli("decode", self.wav, self.directory / "bad.bin")
        self.assertEqual(bad.returncode, 1)
        self.assertFalse((self.directory / "bad.bin").exists())
        self.assertEqual(cli("--help").returncode, 0)
        self.assertEqual(cli().returncode, 2)
        demo = cli("demo", self.directory / "demo.wav")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("4097 bytes", demo.stdout)
        calibration = cli("calibrate", self.directory / "tones.wav")
        self.assertEqual(calibration.returncode, 0, calibration.stderr)

    def test_calibration_channels_frequencies_and_headroom(self):
        self.assertEqual(m.calibrate_file(self.wav), 144000)
        params, samples = read_pcm(self.wav)
        self.assertEqual(params[:3], (2, 2, 48000))
        self.assertLessEqual(max(abs(value) for value in samples), 8192)
        for segment, enabled in enumerate(((True, False), (False, True), (True, True))):
            for channel, active in enumerate(enabled):
                signal = samples[segment * 96000 + channel:(segment + 1) * 96000:2]
                self.assertEqual(signal[0], 0)
                self.assertEqual(signal[-1], 0)
                if not active:
                    self.assertFalse(any(signal))
                    continue
                expected = (1000, 1500)[channel]
                other = (1500, 1000)[channel]
                level = abs(sum(x * math.sin(2 * math.pi * expected * i / 48000)
                                for i, x in enumerate(signal)))
                leakage = abs(sum(x * math.sin(2 * math.pi * other * i / 48000)
                                  for i, x in enumerate(signal)))
                self.assertGreater(level, 100 * max(leakage, 1))


if __name__ == "__main__":
    unittest.main()
