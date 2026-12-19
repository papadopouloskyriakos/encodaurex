"""Real neural parity checks, enabled only with an explicit local checkpoint."""

import os
import tempfile
import unittest
from pathlib import Path

from encodaurex.codec import (WEIGHT_NAME, decode_tensor, layout, load_audio, load_model,
                            music_file, write_audio)


@unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_WEIGHTS"), "optional local neural stack not selected")
class NeuralTests(unittest.TestCase):
    def test_real_3_and_6_kbit_reference_parity(self):
        import torch
        from encodec.compress import compress, decompress
        weights = Path(os.environ["ENCODAUREX_TEST_WEIGHTS"]).resolve()
        model, _ = load_model(weights)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkpoints = root / "hub/checkpoints"
            checkpoints.mkdir(parents=True)
            (checkpoints / WEIGHT_NAME).symlink_to(weights)
            previous = torch.hub.get_dir()
            torch.hub.set_dir(str(root / "hub"))
            self.addCleanup(torch.hub.set_dir, previous)
            music_file(root / "input.wav", 1.01)
            original = load_audio(root / "input.wav")
            for rate in (3, 6):
                with self.subTest(rate=rate):
                    model.set_target_bandwidth(rate)
                    data = compress(model, original, use_lm=False)
                    self.assertGreater(layout(data)["serialized_kbit_s"], rate)
                    recovered = decode_tensor(model, data)
                    official, sample_rate = decompress(data)
                    self.assertEqual(sample_rate, 48000)
                    self.assertTrue(torch.equal(official, recovered))
                    self.assertFalse(torch.equal(original, recovered))
                    levels = write_audio(root / f"result-{rate}.wav", recovered)
                    self.assertEqual(levels["clipped_samples"], 0)


if __name__ == "__main__":
    unittest.main()
