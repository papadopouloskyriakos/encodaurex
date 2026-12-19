"""Container, bounded queues and two-side transport without neural dependencies."""

import json
import struct
import tempfile
import unittest
from pathlib import Path

from encodaurex.buffer import Reservoir, join_sides, simulate_playback
from encodaurex.codec import layout, music_file
from encodaurex.modem import ModemError
from encodaurex.player import make_sides, recover_sides


def container(seconds=20, books=4):
    samples = round(seconds * 48000)
    meta = json.dumps({"m": "encodec_48khz", "al": samples, "nc": books, "lm": False}).encode()
    data = struct.pack(">4sBI", b"ECDC", 0, len(meta)) + meta
    for offset in range(0, samples, 47520):
        tokens = (min(48000, samples - offset) + 319) // 320
        data += struct.pack(">f", .1) + bytes((tokens * books * 10 + 7) // 8)
    return data


class PlayerTests(unittest.TestCase):
    def test_layout_boundaries_and_malformed_inputs(self):
        for seconds in (.1, .99, 1, 1.01, 20):
            data = container(seconds)
            info = layout(data)
            self.assertEqual(sum(s["samples"] for s in info["segments"]), round(seconds * 48000))
            self.assertEqual(info["segments"][-1]["end"], len(data))
            for bad in (data[:-1], data + b"x", b"xxxx" + data[4:], data[:9] + b"x" + data[10:]):
                with self.assertRaises(ModemError):
                    layout(bad)
        bad = bytearray(container())
        start = layout(bad)["segments"][0]["start"]
        bad[start:start+4] = struct.pack(">f", float("nan"))
        with self.assertRaises(ModemError):
            layout(bad)

    def test_bounded_reservoir_order_overlap_overflow_and_take(self):
        reservoir = Reservoir(6)
        reservoir.put(3, b"def")
        self.assertEqual(reservoir.available(), 0)
        with self.assertRaises(ModemError):
            reservoir.take(1)
        with self.assertRaises(ModemError):
            reservoir.put(4, b"x")
        reservoir.put(0, b"abc")
        with self.assertRaises(ModemError):
            reservoir.put(6, b"x")
        self.assertEqual(reservoir.take(4), b"abcd")
        self.assertEqual(reservoir.take(2), b"ef")
        self.assertEqual(reservoir.peak, 6)
        with self.assertRaises(ModemError):
            reservoir.put(0, b"abc")

    def test_nonzero_decoder_runs_ahead_and_slow_decoder_stalls(self):
        data = container(20)
        arrivals = [{"offset": 0, "bytes": len(data), "seconds": 0}]
        fast = simulate_playback(data, arrivals, reserve=4, decode_seconds=.1, pcm_capacity=5)
        self.assertEqual(fast["outcome"], "continuous")
        self.assertAlmostEqual(fast["finish_seconds"], fast["startup_seconds"] + 20)
        self.assertLessEqual(fast["peak_decoded_seconds"], 5 + 1e-8)
        slow = simulate_playback(data, arrivals, reserve=1, decode_seconds=1.5, pcm_capacity=5)
        self.assertEqual(slow["outcome"], "underrun")
        self.assertGreater(slow["gap_seconds"], 5)

    def test_flip_reserve_and_negative_control(self):
        data = container(80)
        split = len(data) // 2
        def events(first, last):
            return [{"offset": i-first, "bytes": min(1024, last-i), "seconds": (i-first)/1000 + 1}
                    for i in range(first, last, 1024)]
        first, second = events(0, split), events(split, len(data))
        duration = first[-1]["seconds"] + 1
        arrivals = join_sides(first, second, duration, 10, split)
        enough = simulate_playback(data, arrivals, reserve=18, decode_seconds=.1,
                                   flip_window=(duration, duration+10))
        self.assertEqual(enough["outcome"], "continuous")
        self.assertLess(enough["startup_seconds"], duration - 5)
        self.assertGreater(enough["minimum_ready_during_flip_seconds"], 0)
        margin = simulate_playback(data, arrivals, reserve=24, decode_seconds=.1,
                                   flip_window=(duration, duration+10))
        self.assertEqual(margin["outcome"], "continuous")
        self.assertGreater(margin["minimum_ready_during_flip_seconds"], enough["minimum_ready_during_flip_seconds"])
        longer = simulate_playback(data, join_sides(first, second, duration, 40, split),
                                   reserve=18, decode_seconds=.1)
        self.assertEqual(longer["outcome"], "underrun")
        self.assertEqual(longer["startup_seconds"], enough["startup_seconds"])
        insufficient = simulate_playback(data, arrivals, reserve=1, decode_seconds=.1)
        self.assertEqual(insufficient["outcome"], "underrun")
        with self.assertRaises(ModemError):
            simulate_playback(data, arrivals, reserve=18, capacity=1024)
        with self.assertRaises(ModemError):
            simulate_playback(data, arrivals[:-1])

    def test_side_identity_reassembly_and_pcm_only_child(self):
        data = container(1)
        with tempfile.TemporaryDirectory() as temporary:
            p = Path(temporary)
            sides = [p/'a.wav', p/'b.wav']
            make_sides(data, sides)
            result = recover_sides(sides[::-1], p/'result.ecdc')
            self.assertEqual((p/'result.ecdc').read_bytes(), data)
            self.assertEqual(result["bytes"], len(data))
            with self.assertRaises(ModemError):
                recover_sides([sides[0], sides[0]], p/'bad.ecdc')
            self.assertFalse((p/'bad.ecdc').exists())
            with self.assertRaises(ModemError):
                recover_sides(sides, p/'result.ecdc')

    def test_generated_music_is_deterministic_stereo_with_headroom(self):
        import wave
        import array
        with tempfile.TemporaryDirectory() as temporary:
            p = Path(temporary)
            report = music_file(p/'a.wav', .1)
            music_file(p/'b.wav', .1)
            self.assertEqual((p/'a.wav').read_bytes(), (p/'b.wav').read_bytes())
            self.assertLess(report["peak_pcm"], 32767)
            with wave.open(str(p/'a.wav')) as reader:
                self.assertEqual(reader.getparams()[:4], (2, 2, 48000, 4800))
                values = array.array("h", reader.readframes(4800))
                self.assertNotEqual(values[::2], values[1::2])
            with self.assertRaises(FileExistsError):
                music_file(p/'a.wav', .1)


if __name__ == "__main__":
    unittest.main()
