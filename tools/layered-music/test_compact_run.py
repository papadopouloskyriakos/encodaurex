"""Check the runout plan and reproduce both editions' frozen schedule comparison."""
from pathlib import Path
import json
import tempfile
import unittest

import numpy as np
from music_delivery import token_edges
from prepare_payload import prepare
from replay_deadlines import compare, replay


class CompactEdition(unittest.TestCase):
    def test_runout_changes_duration_only(self):
        frames = 47521
        edges = token_edges(frames)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            codes = np.arange(edges[-1]*12, dtype="uint16").reshape(-1,12) % 1024
            source = root/"tokens.npz"
            np.savez(source, codes=codes, scales=np.array([.25, .75], dtype="float32"))
            old = prepare(source, frames, 9, root/"short")
            new = prepare(source, frames, 9, root/"long", tail_seconds=30)
            self.assertEqual(new["planned_master_seconds"], old["planned_master_seconds"]+20)
            self.assertEqual(new["tail_seconds"], 30)
            for name in ("contract.json", "source-seal.json", "source.bin", "mix.hpp"):
                self.assertEqual((root/"short"/name).read_bytes(), (root/"long"/name).read_bytes())
            with self.assertRaises(ValueError):
                prepare(source, frames, 9, root/"invalid", tail_seconds=9)
            self.assertFalse((root/"invalid").exists())

    def test_hold_quantization_and_startup(self):
        no_wait = replay([0, 20], [0, 0], [16, 16], 0, 0, 8)
        self.assertEqual((no_wait["first_music_frames"], no_wait["hold_frames"], no_wait["end_music_frames"]),
                         (0, 8, 40))
        wait = replay([0, 20], [0, 0], [16, 16], 0, 4, 8)
        self.assertEqual((wait["first_music_frames"], wait["hold_frames"], wait["end_music_frames"]),
                         (4, 0, 36))

    def test_complete_edition_comparison(self):
        results = Path(__file__).resolve().parents[2]/"docs/results"
        expected = json.loads((results/"wagner-compact-qualification.json").read_bytes())
        measured = compare(results/"wagner-compact-deadlines.csv")
        self.assertEqual(measured, expected["clock_results_frames_at_48000_hz"])
        self.assertEqual(measured["recorded"]["board_service_model-2s"]["hold_frames"], 637920)
        self.assertEqual(measured["compact"]["board_service_model-2s"]["hold_frames"], 0)
        self.assertEqual(measured["compact"]["media_only-0s"]["hold_frames"], 22596)
        self.assertEqual(measured["compact"]["media_only-0s"]["programme_frames"], 82608335)


if __name__ == "__main__":
    unittest.main()
