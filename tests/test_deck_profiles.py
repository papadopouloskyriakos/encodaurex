"""Exercise the operator CLI at the audio-file boundary."""

import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

DECK = Path(__file__).resolve().parents[1] / "tools/decks/deck.py"
FS = 48000
HAS_DSP = all(importlib.util.find_spec(m) is not None for m in ("numpy", "scipy"))


@unittest.skipUnless(HAS_DSP, "deck profile tests need NumPy and SciPy")
class DeckProfiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")

    def command(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, DECK, *map(str, args)],
            text=True,
            capture_output=True,
            env=self.env,
            timeout=120,
            cwd=self.root,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        return result.stderr

    def test_aurex_indexed_tokens_and_sealed_groups(self):
        import numpy as np

        samples = FS
        # A 480-sample overlap starts a second, short encoder segment.
        steps = 150 + 2
        codes = np.random.default_rng(71).integers(
            0, 1024, (steps, 20), dtype=np.uint16
        )
        scales = np.array([0.4, 0.5], "f4")
        np.savez(self.root / "tokens.npz", codes=codes, scales=scales, samples=samples)
        master = self.command(
            "master", "aurex", "tokens.npz", "tx", "--tokens", "--edition", 29
        )
        self.assertAlmostEqual(master["transport_burst_kbps"], 34.9986014, places=5)
        received = self.command(
            "receive", "aurex", "tx/master.wav", "rx", "--edition", 29
        )
        self.assertEqual(received["source_sha256"], master["source_sha256"])
        self.assertEqual(received["programme_frames"], samples)
        self.assertEqual(received["programme_bytes"], master["file_or_used_programme_bytes"])
        self.assertEqual(received["transport_source_bytes"], master["transport_source_bytes"])
        raw = (self.root / "rx/groups/group-00000.bin").read_bytes()
        rows = np.frombuffer(raw, "u1").reshape(-1, 368)
        self.assertEqual(list(rows[:, :2].copy().view(">u2").ravel()), list(range(17)))
        # Independently unpack the first segment and all five ten-bit layers.
        body = rows[:, 2:].tobytes()
        at = 24 + int.from_bytes(body[12:16], "big") + 4
        packed = np.frombuffer(body[at : at + 150 * 25], "u1").reshape(5, 150, 5)
        bits = np.unpackbits(packed, axis=2).reshape(5, 150, 4, 10)
        actual = (
            (bits @ (1 << np.arange(9, -1, -1))).transpose(1, 0, 2).reshape(150, 20)
        )
        np.testing.assert_array_equal(actual, codes[:150])
        self.assertIn(
            "Yamaha", self.command("show", "aurex", "--mode", "s16", success=False)
        )

    @unittest.skipUnless(shutil.which("ffmpeg"), "Yamaha audio test needs FFmpeg")
    def test_yamaha_rate_and_rejection_boundaries(self):
        import numpy as np
        from scipy.io import wavfile

        t = np.arange(FS * 2) / FS
        music = np.column_stack([np.sin(2 * np.pi * f * t) for f in (523, 659)])
        wavfile.write(self.root / "song.wav", FS, (14000 * music).astype("i2"))
        args = ("--mode", "s16-6", "--edition", 73)
        tx = self.command("master", "kx-10", "song.wav", "tx", *args, "--bitrate", 40)
        received = self.command("receive", "kx-10", "tx/master.wav", "rx", *args)
        source = (self.root / "tx/source.opus").read_bytes()
        self.assertEqual((self.root / "rx/recovered.ogg").read_bytes(), source)
        digest = hashlib.sha256(source).hexdigest()
        self.assertEqual(received["source_sha256"], digest)
        self.assertEqual(tx["source_sha256"], digest)
        groups = math.ceil((len(source) + 2 * 50) / (17 * 368))
        active = groups * 20 * 480 * 6 / FS
        self.assertAlmostEqual(tx["payload_burst_kbps"], len(source) * 0.008 / active)
        self.assertAlmostEqual(
            tx["whole_master_payload_kbps"], len(source) * 0.008 / (2 + active)
        )
        self.assertAlmostEqual(
            received["measured_burst_kbps"], tx["payload_burst_kbps"], places=3
        )
        self.assertEqual(received["transport_source_bytes"], groups * 17 * 368)
        ref = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                self.root / "tx/source.opus",
                "-f",
                "s16le",
                "-c:a",
                "pcm_s16le",
                "-",
            ]
        )
        with wave.open(str(self.root / "rx/audio.wav")) as wav:
            self.assertEqual(wav.readframes(wav.getnframes()), ref)
        self.command(
            "receive",
            "kx-10",
            "tx/master.wav",
            "wrong",
            "--mode",
            "s16-6",
            "--edition",
            74,
            success=False,
        )
        self.command(
            "receive",
            "kx-10",
            "tx/master.wav",
            "wrong-mode",
            "--mode",
            "s16",
            "--edition",
            73,
            success=False,
        )
        _, pcm = wavfile.read(self.root / "tx/master.wav")
        wavfile.write(self.root / "cut.wav", FS, pcm[: FS + 20 * 480 * 6])
        self.command("receive", "kx-10", "cut.wav", "partial", *args, success=False)
        for name in ("wrong", "wrong-mode", "partial"):
            self.assertFalse((self.root / name).exists())
        split = FS + 20 * 480 * 6
        separated = np.vstack((pcm[:split], np.zeros((2 * FS, 2), pcm.dtype), pcm[split:]))
        wavfile.write(self.root / "separated.wav", FS, separated)
        self.assertIn(
            "continuous playback",
            self.command("receive", "kx-10", "separated.wav", "spliced", *args, success=False),
        )
        self.assertFalse((self.root / "spliced").exists())
        self.assertEqual(self.command("show", "kx-10")["modem"], "s16-7")
        self.command("receive", "kx-10", "tx/master.wav", "rx", *args, success=False)
        self.assertEqual((self.root / "rx/recovered.ogg").read_bytes(), source)
