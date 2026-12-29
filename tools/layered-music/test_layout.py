"""Check packing, three prefix decodes, segment scales and stripe repair using generated tokens."""
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from music_delivery import HEADER, read_rows, segment_requirements, token_edges
from prepare_payload import encode_rows, prepare, serialize


class LayerLayoutTest(unittest.TestCase):
    def test_partial_frame_prefixes_and_erasure_repair(self):
        frames = 2 * 47520 + 913
        edges = token_edges(frames)
        tokens = (np.arange(edges[-1] * 12).reshape(-1, 12) * 31) % 1024
        scales = np.array([0.125, 0.25, 0.5], dtype=np.float32)
        rows = encode_rows(tokens, scales, frames)
        deps, recovered_scales = segment_requirements(rows, frames)
        self.assertEqual(len(deps), 3)
        self.assertEqual(recovered_scales, [struct.pack(">f", s) for s in scales])
        for books in (4, 8, 12):
            decoded = np.zeros((edges[-1], books), dtype=np.uint16)
            for row in rows:
                tag, count, _, first, _, _ = HEADER.unpack_from(row)
                book = 4 * (tag - 0x90)
                if book >= books:
                    continue
                for i in range(count):
                    offset = 18 + 5 * i
                    word = int.from_bytes(row[offset:offset + 5], "little")
                    decoded[first + i, book:book + 4] = [(word >> (10 * b)) & 1023 for b in range(4)]
            np.testing.assert_array_equal(decoded, tokens[:, :books])
        blocks = serialize(rows, 1, 12)
        for lost in range(2, 7):
            restored, _, missing, _ = read_rows(lambda g: None if g == lost else blocks[g - 2], 12, 1)
            self.assertEqual(restored, rows)
            self.assertEqual(set(missing), {lost})
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            np.savez(target / "tokens.npz", codes=tokens, scales=scales)
            receipt = prepare(target / "tokens.npz", frames, 12, target / "bundle")
            self.assertEqual(bytes().join(blocks), (target / "bundle/source.bin").read_bytes())
            self.assertEqual(receipt["usable_rows"], len(rows))
            with self.assertRaises(FileExistsError):
                prepare(target / "tokens.npz", frames, 12, target / "bundle")


if __name__ == "__main__":
    unittest.main()
