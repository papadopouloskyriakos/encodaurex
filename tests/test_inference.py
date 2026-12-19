"""Bounded reader failures and optional real-model streaming parity."""

import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from encodaurex.inference import MAX_SAMPLES, Pacer, Reader, decode_file
from encodaurex.modem import ModemError


def container(samples=47521, books=2, **changes):
    meta = dict(m="encodec_48khz", al=samples, nc=books, lm=False)
    meta.update(changes)
    header = json.dumps(meta).encode()
    data = b"ECDC\0" + struct.pack(">I", len(header)) + header
    for offset in range(0, samples, 47520):
        tokens = (min(48000, samples - offset) + 319) // 320
        data += struct.pack(">f", .1) + bytes((tokens * books * 10 + 7) // 8)
    return data


class ReaderTests(unittest.TestCase):
    def test_pacer_slow_compute_and_backpressure_never_catch_up(self):
        now = [0.0]
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            now[0] += seconds

        pacer = Pacer(True, lambda: now[0], sleep)
        starts = []
        for work in (.2, 1.7, .1, 2.0, .1):
            starts.append(pacer.start()[0])
            now[0] += work
        for actual, expected in zip(starts, (0, .99, 2.69, 3.68, 5.68)):
            self.assertAlmostEqual(actual, expected)
        self.assertAlmostEqual(sum(waits), 1.68)
        unpaced = Pacer(False, lambda: now[0], sleep)
        self.assertEqual(unpaced.start()[1], 0)
        self.assertEqual(unpaced.start()[1], 0)

    def test_partial_reads_and_bounded_requests(self):
        class ShortReader(io.BytesIO):
            largest = 0

            def read(self, size=-1):
                self.largest = max(self.largest, size)
                if not 0 < size <= 4096:
                    raise AssertionError("unbounded read")
                return super().read(min(size, 3))

        source = ShortReader(container(48000 * 121, 4))
        reader = Reader(source)
        for segment in reader:
            self.assertLessEqual(len(segment.packed), 750)
        self.assertEqual(source.tell(), reader.bytes)
        self.assertLessEqual(source.largest, 750)
        with self.assertRaises(ModemError):
            list(reader)

    def test_reject_metadata(self):
        for fields in ({"m": "encodec_24khz"}, {"lm": True}, {"nc": 3}, {"nc": True},
                       {"al": 0}, {"al": MAX_SAMPLES + 1}, {"al": 1.5}):
            with self.subTest(fields=fields), self.assertRaises(ModemError):
                Reader(io.BytesIO(container(**fields)))
        raw = b'{"m":"encodec_48khz","al":1,"al":2,"nc":2,"lm":false}'
        with self.assertRaises(ModemError):
            Reader(io.BytesIO(b"ECDC\0" + struct.pack(">I", len(raw)) + raw))

    def test_reject_truncation_trailer_and_padding(self):
        good = container()
        for value in (b"", good[:8], good[:20], good[:-1], good + b"x", good[:-1] + b"\xf0"):
            with self.subTest(length=len(value)), self.assertRaises(ModemError):
                list(Reader(io.BytesIO(value)))

    def test_reject_scale(self):
        good = container()
        offset = 9 + struct.unpack(">I", good[5:9])[0]
        for value in (float("nan"), float("inf"), -.1):
            bad = good[:offset] + struct.pack(">f", value) + good[offset + 4:]
            with self.assertRaises(ModemError):
                list(Reader(io.BytesIO(bad)))

    def test_overwrite_before_dependency_loading(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "exists.wav"
            target.write_bytes(b"preserve")
            with self.assertRaises(FileExistsError):
                decode_file(target, target, Path("missing-model"))
            self.assertEqual(target.read_bytes(), b"preserve")


@unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_ONNX"), "optional CPU model not selected")
class InferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from encodaurex.inference import Decoder
        cls.model_dir = Path(os.environ["ENCODAUREX_TEST_ONNX"])
        cls.decoder = Decoder(cls.model_dir)

    def test_bad_artifacts_and_atomic_failure(self):
        from encodaurex.inference import Decoder
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = json.loads((self.model_dir / "manifest.json").read_text())
            manifest["sample_rate"] = 24000
            (root / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaises(ModemError):
                Decoder(root)
            manifest["sample_rate"] = 48000
            manifest["graph_bytes"] = 3
            (root / "manifest.json").write_text(json.dumps(manifest))
            (root / "decoder.onnx").write_bytes(b"bad")
            with self.assertRaises(ModemError):
                Decoder(root)
            source = root / "bad.ecdc"
            source.write_bytes(container() + b"trailing")
            with patch("encodaurex.inference.Decoder", return_value=self.decoder):
                with self.assertRaises(ModemError):
                    decode_file(source, root / "out.wav", self.model_dir)
            self.assertFalse((root / "out.wav").exists())
            self.assertFalse(list(root.glob(".out.wav.*")))

    def test_cli_stream_and_wav_without_training_stack(self):
        import wave
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.ecdc"
            source.write_bytes(container())
            command = [sys.executable, "-B", "-c",
                       "import sys; sys.modules['torch']=None; sys.modules['encodec']=None; "
                       "from encodaurex.__main__ import main; raise SystemExit(main())", "cpu"]
            common = ["--model", str(self.model_dir)]
            target = root / "output.wav"
            decoded = subprocess.run(command + ["decode", str(source), str(target)] + common, capture_output=True)
            self.assertEqual(decoded.returncode, 0, decoded.stderr)
            with wave.open(str(target), "rb") as reader:
                self.assertEqual(reader.getnframes(), 47521)
                expected = reader.readframes(reader.getnframes())
            piped = subprocess.run(command + ["stream", str(source)] + common, capture_output=True)
            self.assertEqual(piped.returncode, 0, piped.stderr)
            self.assertEqual(piped.stdout, expected)
            self.assertEqual(json.loads(piped.stderr)["samples"], 47521)
            paced = subprocess.run(command + ["stream", str(source), "--pace"] + common, capture_output=True)
            self.assertEqual(paced.returncode, 0, paced.stderr)
            self.assertEqual(paced.stdout, expected)
            report = json.loads(paced.stderr)
            self.assertTrue(report["paced"])
            self.assertGreater(report["pacing_wait_seconds"], 0)
            self.assertGreaterEqual(report["wall_seconds"], .99)
            again = subprocess.run(command + ["decode", str(source), str(target)] + common, capture_output=True)
            self.assertEqual(again.returncode, 1)
            self.assertNotIn(b"Traceback", again.stderr)

    def test_stream_accounts_for_slow_compute_and_blocked_sink(self):
        import numpy as np
        from encodaurex.inference import stream
        now = [0.0]
        computing = iter((.2, 1.7, .1, .1))
        blocking = iter((.1, 2.0, .1, .1))
        records = []

        class FakeDecoder:
            def decode(self, segment, books):
                now[0] += next(computing)
                return np.zeros((2, segment.tokens * 320), np.float32)

        def consume(audio):
            now[0] += next(blocking)

        def sleep(seconds):
            now[0] += seconds

        with patch("encodaurex.inference.time.perf_counter", side_effect=lambda: now[0]), \
                patch("encodaurex.inference.time.sleep", side_effect=sleep):
            result = stream(Reader(io.BytesIO(container(4 * 47520))), FakeDecoder(), consume,
                            records.append, pace=True)
        for record, expected in zip(records, (0, .99, 4.69, 5.68)):
            self.assertAlmostEqual(record["started_seconds"], expected)
        self.assertAlmostEqual(result["inference_seconds"], 2.1)
        self.assertAlmostEqual(result["sink_seconds"], 2.3)
        self.assertAlmostEqual(result["pacing_wait_seconds"], 1.48)
        self.assertEqual(result["deadline_misses"], 1)
        self.assertAlmostEqual(result["max_deadline_lateness_seconds"], 2.71)

    @unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_WEIGHTS"), "optional reference not selected")
    def test_real_varied_tails_and_reference_overlap(self):
        import numpy as np
        import torch
        from encodec.compress import compress
        from encodaurex.codec import code_frames, load_audio, load_model, music_file
        from encodaurex.inference import stream, pcm_bytes
        model, _ = load_model(Path(os.environ["ENCODAUREX_TEST_WEIGHTS"]))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "music.wav"
            music_file(path, 2.5)
            original = load_audio(path)
        checks = []
        for books in (2, 4):
            model.set_target_bandwidth(books * 1.5)
            for tail in (0, 1, 160, 161, 320, 321, 479, 480, 13771):
                samples = 2 * 47520 + tail
                audio = original[:, :samples].clone()
                audio[0] *= .41 if books == 2 else .83
                audio[1] = torch.roll(audio[1], 73) * .67
                data = compress(model, audio, use_lm=False)
                frames = code_frames(data)
                with torch.inference_mode():
                    pieces = [model._decode_frame(frame)[0] for frame in frames]
                    positions = torch.linspace(0, 1, pieces[0].shape[-1] + 2)[1:-1]
                    weights = .5 - (positions - .5).abs()
                    expected = torch.zeros(2, samples)
                    sums = torch.zeros(samples)
                    for index, piece in enumerate(pieces):
                        offset = index * 47520
                        length = min(piece.shape[-1], samples - offset)
                        expected[:, offset:offset + length] += piece[:, :length] * weights[:length]
                        sums[offset:offset + length] += weights[:length]
                    expected /= sums
                    upstream = "passed"
                    try:
                        whole = model.decode(frames)[0, :, :samples]
                        self.assertTrue(torch.equal(whole, expected))
                    except RuntimeError as error:
                        self.assertIn(tail, (161, 320))
                        self.assertIn("size", str(error))
                        upstream = "whole overlap allocation error, independent trimmed reference used"
                actual = []
                report = stream(Reader(io.BytesIO(data)), self.decoder, lambda x: actual.append(x.copy()))
                actual = np.concatenate(actual, axis=1)
                error = actual - expected.numpy()
                pcm_error = int(np.max(np.abs(
                    np.frombuffer(pcm_bytes(actual), "<i2").astype(np.int32)
                    - np.frombuffer(pcm_bytes(expected.numpy()), "<i2").astype(np.int32))))
                self.assertEqual(actual.shape, (2, samples))
                self.assertLess(float(np.max(np.abs(error))), 1e-4)
                self.assertLessEqual(pcm_error, 2)
                self.assertEqual(report["clipped_samples"], 0)
                checks.append({"books": books, "tail": tail, "samples": samples,
                               "max_float_error": float(np.max(np.abs(error))), "max_pcm_error": pcm_error,
                               "snr_db": float(10 * np.log10(np.mean(expected.numpy() ** 2) / np.mean(error ** 2))),
                               "upstream": upstream})
        if os.environ.get("ENCODAUREX_PARITY_REPORT"):
            path = Path(os.environ["ENCODAUREX_PARITY_REPORT"])
            with path.open("x") as output:
                json.dump(checks, output, indent=2)


if __name__ == "__main__":
    unittest.main()
