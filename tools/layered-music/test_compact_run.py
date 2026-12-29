"""Check the runout plan and reproduce both editions' frozen schedule comparison."""
from pathlib import Path
import json
import tempfile
import unittest

import numpy as np
from layout_contract import read_contract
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
            contract = read_contract(root/"long")
            self.assertEqual((contract["edition"], contract["frames"], contract["groups"]),
                             (9, frames, new["data_groups_including_parity"]))
            for name in ("contract.json", "source-seal.json", "source.bin", "mix.hpp"):
                self.assertEqual((root/"short"/name).read_bytes(), (root/"long"/name).read_bytes())
            with self.assertRaises(ValueError):
                prepare(source, frames, 9, root/"invalid", tail_seconds=9)
            self.assertFalse((root/"invalid").exists())

    def test_receiver_contract_for_both_full_side_editions(self):
        with tempfile.TemporaryDirectory() as work:
            kit = Path(work)
            target = kit/"contract.json"
            for edition, groups in ((1157797849, 864), (1610679515, 840)):
                expected = dict(edition=edition, frames=82608335, groups=groups, profile="EA48-L3-X5-v1")
                target.write_text(json.dumps(expected))
                self.assertEqual(read_contract(kit), expected)
            for change in ({"edition": 0}, {"edition": True}, {"groups": 841}, {"frames": 0},
                           {"profile": "unknown"}, {"unexpected_field": 1}):
                with self.subTest(change=change):
                    target.write_text(json.dumps(expected | change))
                    with self.assertRaises(ValueError):
                        read_contract(kit)

    def test_hold_quantization_and_startup(self):
        no_wait = replay([0, 20], [0, 0], [16, 16], 0, 0, 8)
        self.assertEqual((no_wait["first_music_frames"], no_wait["hold_frames"], no_wait["end_music_frames"]),
                         (0, 8, 40))
        wait = replay([0, 20], [0, 0], [16, 16], 0, 4, 8)
        self.assertEqual((wait["first_music_frames"], wait["hold_frames"], wait["end_music_frames"]),
                         (4, 0, 36))

    def test_overlap_uses_single_ready_slot(self):
        ready, lengths = [0]*4, [10]*4
        costs = [1, 1, 16, 1]
        serial = replay(ready, costs, lengths, 0, 4, 1)
        overlap = replay(ready, costs, lengths, 0, 4, 1, overlap=True)
        self.assertEqual((serial["first_music_frames"], serial["hold_frames"]), (5, 6))
        self.assertEqual((overlap["first_music_frames"], overlap["hold_frames"]), (5, 0))
        # A long startup wait cannot make room for arbitrarily many computed blocks.
        bounded = replay([0]*5, [1, 1, 1, 23, 1], [10]*5, 0, 50, 1, overlap=True)
        self.assertEqual(bounded["hold_frames"], 3)

    def test_overlap_remains_causal_and_preserves_pitch(self):
        for overlap in (False, True):
            result = replay([0, 36, 50], [1, 1, 1], [10, 10, 3], 0, 0, 4, overlap=overlap)
            self.assertEqual((result["first_music_frames"], result["hold_frames"]), (1, 32))
            self.assertEqual(result["end_music_frames"], 1+32+23)
        costs = [12]*8
        result = replay([0]*8, costs, [10]*8, 0, 0, 1, overlap=True)
        self.assertEqual(result["hold_frames"], 14)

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
