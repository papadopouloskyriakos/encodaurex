"""Compare the progressive equalizer's numerical shortcuts with the cold equations."""
import unittest
from unittest.mock import patch

from dsp import fb, nearest, np, streaming_fit, streaming_llr
import recover_adc


class StreamingFitTests(unittest.TestCase):
    def test_weighted_ridge_including_zero_weights(self):
        rng = np.random.default_rng(12)
        a = rng.normal(size=(48, 7)) + 1j*rng.normal(size=(48, 7))
        t = rng.normal(size=48) + 1j*rng.normal(size=48)
        w = rng.uniform(size=48)
        w[::2] = 0
        _, fit = streaming_fit(a)
        expected = np.linalg.solve(a.conj().T@(w[:, None]*a)+.5*np.eye(7), a.conj().T@(w*t))
        np.testing.assert_allclose(fit(t, w), expected, rtol=2e-5, atol=2e-6)
        np.testing.assert_array_equal(fit(t, w*0), np.zeros(7))

    def test_batch_preserves_slot_lane_and_bit_order(self):
        rng = np.random.default_rng(41)
        values = rng.normal(size=(5, 416, 2)) + 1j*rng.normal(size=(5, 416, 2))
        variance = np.clip(np.mean(abs(values-nearest(values))**2, axis=1)*.55, .009, .065)
        expected = np.stack([fb.llr(slot[None], v)[0] for slot, v in zip(values, variance)])
        np.testing.assert_allclose(streaming_llr(values), expected, atol=1e-12)

    def test_failed_streaming_solve_retries_cold_fit_on_original_seeds(self):
        seen = []
        def soft(slots, design, rows, *, streaming):
            seen.append((streaming, dict(rows)))
            if streaming:
                raise np.linalg.LinAlgError()
            return []
        rows = {0: b'seed'}
        with patch.object(recover_adc, 'coherent_design', return_value=(None, [])), \
             patch.object(recover_adc, 'soft_group', side_effect=soft), \
             patch.object(recover_adc, 'admit') as admit:
            self.assertEqual(recover_adc.pooled({}, rows, {}, streaming=True), [1, 1])
            self.assertEqual(seen, [(True, rows), (False, rows)])
            admit.assert_called_once_with(rows, 0, b'seed', {})
