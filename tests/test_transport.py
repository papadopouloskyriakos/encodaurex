"""Exercise v2 erasures on PCM and keep failure outputs unpublished."""

import array
import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from encodaurex import transport as t
from encodaurex.defects import Dropout, impair_file
from encodaurex.modem import ModemError, SAMPLE_RATE
from encodaurex.speed import Speed, simulate_file


class TransportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "input.bin"
        self.tape = self.root / "tape.wav"
        self.capture = self.root / "capture.wav"
        self.output = self.root / "output.bin"

    def encode(self, size=8193, fec=True):
        self.raw = bytes((i * 73 + i // 7) % 256 for i in range(size))
        self.source.write_bytes(self.raw)
        t.encode_file(self.source, self.tape, fec)
        self.events = t.scan_file(self.tape)["packets"]

    def recover(self, path=None):
        result = t.decode_file(path or self.capture, self.output)
        self.assertEqual(self.output.read_bytes(), self.raw)
        self.output.unlink()
        return result

    def reject(self):
        with self.assertRaises(ModemError):
            t.decode_file(self.capture, self.output)
        self.assertFalse(self.output.exists())
        self.assertFalse(list(self.root.glob(".output.bin.*")))

    def damage(self, sequences, header=False):
        drops = [Dropout("both", self.events[n]["start"] + (0.03 if header else 0.1), .015)
                 for n in sequences]
        return impair_file(self.tape, self.capture, drops)

    def rewrite_pcm(self, transform):
        with wave.open(str(self.tape), "rb") as reader:
            params = reader.getparams()
            values = array.array("h", reader.readframes(params.nframes))
        if sys.byteorder != "little":
            values.byteswap()
        transform(values)
        if sys.byteorder != "little":
            values.byteswap()
        with wave.open(str(self.capture), "wb") as writer:
            writer.setparams(params)
            writer.writeframes(values.tobytes())

    def test_sizes_and_partial_last_groups(self):
        for size in (0, 1, 1024, 1025, 4096, 8193, 17409):
            with self.subTest(size=size):
                self.encode(size)
                self.assertEqual(self.recover(self.tape).repaired_blocks, 0)
                self.tape.unlink()

    def test_interleaved_two_erasure_repair_and_arrival(self):
        self.encode()
        self.damage((2, 3))
        result = self.recover()
        self.assertEqual(result.repaired_blocks, 2)
        self.assertEqual(result.missing_packets, (2, 3))
        for block, parity in ((0, 10), (4, 11)):
            self.assertAlmostEqual(result.arrivals[block]["seconds"], self.events[parity]["end"], places=4)

    def test_headers_start_copy_and_partial_group_repair(self):
        self.encode()
        self.damage((0, 2, 12), header=True)
        result = self.recover()
        self.assertEqual(result.repaired_blocks, 2)
        self.assertEqual(result.missing_packets, (0, 2, 12))

    def test_reacquisition_after_missing_pcm_packet(self):
        self.encode()
        start = round((self.events[2]["start"] - .012) * SAMPLE_RATE)
        end = round(self.events[2]["end"] * SAMPLE_RATE)
        self.rewrite_pcm(lambda values: values.__delitem__(slice(start * 2, end * 2)))
        self.assertEqual(self.recover().repaired_blocks, 1)

    def test_too_many_erasures_and_uncoded_control(self):
        self.encode()
        self.damage((2, 4))
        self.reject()
        self.capture.unlink()
        self.tape.unlink()
        self.encode(fec=False)
        self.damage((2,))
        self.reject()

    def test_end_and_both_starts_are_mandatory(self):
        self.encode()
        for lost in ((0, 1), (len(self.events) - 1,)):
            with self.subTest(lost=lost):
                self.damage(lost, header=True)
                self.reject()
                self.capture.unlink()

    def test_channel_loss_swap_truncation_and_trailing_signal(self):
        self.encode()
        def swap(values):
            values[::2], values[1::2] = values[1::2], values[::2]
        for transform in (swap, lambda v: v.__setitem__(slice(1, None, 2), array.array("h", [0]) * (len(v)//2)),
                          lambda v: v.__delitem__(slice(-2000, None)),
                          lambda v: v.extend(array.array("h", [5000]) * 1000)):
            self.rewrite_pcm(transform)
            self.reject()
            self.capture.unlink()

    def test_independent_crc_and_manifest_integrity(self):
        self.encode(1025)
        for change in ("data", "parity", "length", "sequence"):
            with self.subTest(change=change), wave.open(str(self.capture), "wb") as writer:
                writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
                digest = t.hashlib.sha256(self.raw).digest()
                manifest = t.MANIFEST.pack(len(self.raw), digest, 1)
                shards = [t._seal(i, self.raw[i*1024:(i+1)*1024]) for i in range(2)]
                for seq, desc in enumerate(t.schedule(len(self.raw), True)):
                    kind, group, slot = desc
                    body = manifest if kind in (t.START, t.END) else t._xor(shards) if kind == t.PARITY else shards[slot]
                    if change == "data" and kind == t.DATA and slot == 0:
                        body = bytes([body[0] ^ 1]) + body[1:]
                    if change == "parity" and kind == t.PARITY:
                        body = body[:-1] + bytes([body[-1] ^ 1])
                    if change == "length" and kind == t.END:
                        body = t.MANIFEST.pack(len(self.raw) + 1, digest, 1)
                    t._write(writer, desc, 2 if change == "sequence" and seq == 3 else seq, digest[:8], body)
                writer.writeframesraw(b"\0" * 2304)
            self.reject()
            self.capture.unlink()

    def test_mixed_capture_and_burst_across_packet_boundary(self):
        self.encode(16385)
        moved = self.root / "speed.wav"
        simulate_file(self.tape, moved, Speed(offset=-1, wow=.35, flutter=.12,
                                             wow_phase=31, flutter_phase=127), .101)
        for milliseconds in (10, 50, 100, 250, 500):
            with self.subTest(milliseconds=milliseconds):
                report = impair_file(moved, self.capture, [Dropout("both", 1.25, milliseconds/1000)],
                                     (.46, .64), 45, .02, 91)
                self.assertEqual(report["dropout_frames"]["left"]["effective_frames"], milliseconds * 48)
                self.assertGreaterEqual(self.recover().repaired_blocks, 1)
                self.capture.unlink()

    def test_cli_pcm_only_and_overwrite_safety(self):
        self.encode(2049)
        self.source.unlink()
        result = subprocess.run([sys.executable, "-B", "-m", "encodaurex", "decode", "--format", "v2",
                                 str(self.tape), str(self.output), "--report", str(self.root / "report.json")],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_bytes(), self.raw)
        self.assertEqual(json.loads((self.root / "report.json").read_text())["payload_bytes"], len(self.raw))
        with self.assertRaises(FileExistsError):
            t.decode_file(self.tape, self.output)
        with self.assertRaises(FileExistsError):
            t.encode_file(self.output, self.tape)
        self.assertEqual(self.output.read_bytes(), self.raw)


    def test_coverage_clipping_overlap_and_invalid_controls(self):
        self.encode(1)
        frames = round(self.events[-1]["end"] * SAMPLE_RATE) + t.GUARD_FRAMES
        report = impair_file(self.tape, self.capture,
                             [Dropout("left", 0, .1, .5), Dropout("both", .05, 10)], seed=2)
        left, right = (report["dropout_frames"][side] for side in ("left", "right"))
        self.assertEqual(left["effective_frames"], frames)
        self.assertEqual(left["overlap_frames"], 2400)
        self.assertEqual(right["effective_frames"], frames - 2400)
        self.assertGreater(left["outside_frames"], 0)
        self.capture.unlink()
        for item in (Dropout("both", 0, 1e-10), Dropout("left", 100, 1),
                     Dropout("both", 1e300, 1), Dropout("both", 0, 1, 1)):
            with self.assertRaises(ModemError):
                impair_file(self.tape, self.capture, [item])
            self.assertFalse(self.capture.exists())


if __name__ == "__main__":
    unittest.main()
