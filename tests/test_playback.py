"""Clocked file consumption and hybrid routing without hardware."""

import io
import time
import unittest

from encodaurex.modem import ModemError
from encodaurex.playback import ClockedSink


class PlaybackTests(unittest.TestCase):
    def test_exact_stereo_bytes_and_sample_clock(self):
        output = io.BytesIO()
        sink = ClockedSink(output.write)
        data = bytes(range(256)) * 30
        begin = time.monotonic()
        sink.put(data)
        sink.put(data)
        result = sink.close()
        self.assertEqual(output.getvalue(), data * 2)
        self.assertEqual(result["samples"], len(data) // 2)
        self.assertEqual(result["underruns"], 0)
        self.assertGreaterEqual(time.monotonic() - begin, result["samples"] / 48000)
        self.assertLessEqual(result["queue_peak_blocks"], 2)

    def test_real_starvation_is_reported_without_missing_bytes(self):
        output = io.BytesIO()
        sink = ClockedSink(output.write)
        data = bytes(480 * 4)
        sink.put(data)
        time.sleep(.04)
        sink.put(data)
        result = sink.close()
        self.assertEqual(output.getvalue(), data * 2)
        self.assertEqual(result["underruns"], 1)
        self.assertGreater(result["gap_seconds"], .015)

    def test_startup_reserve_absorbs_jitter(self):
        output = io.BytesIO()
        origin = time.monotonic()
        sink = ClockedSink(output.write, start_at=origin + .08)
        data = bytes(480 * 4)
        sink.put(data)
        time.sleep(.04)
        sink.put(data)
        result = sink.close()
        self.assertEqual(result["underruns"], 0)
        self.assertEqual(result["start_monotonic"], origin + .08)
        self.assertLess(result["blocks"][1]["enqueued_monotonic"], result["blocks"][1]["deadline_monotonic"])

    def test_failed_sink_and_invalid_input(self):
        def broken(data):
            raise OSError("sink unavailable")
        sink = ClockedSink(broken)
        for data in (b"", b"abc", bytes(47521 * 4)):
            with self.assertRaises(ModemError):
                sink.put(data)
        sink.put(bytes(16))
        with self.assertRaises(ModemError):
            sink.close()
        self.assertFalse(sink.thread.is_alive())
        for capacity in (0, 5, True):
            with self.assertRaises(ModemError):
                ClockedSink(broken, capacity)

    def test_abort_interrupts_long_startup_wait(self):
        output = io.BytesIO()
        sink = ClockedSink(output.write, start_at=time.monotonic() + 8)
        sink.put(bytes(480 * 4))
        time.sleep(.02)
        begin = time.monotonic()
        sink.close(abort=True)
        self.assertLess(time.monotonic() - begin, 1)
        self.assertFalse(sink.thread.is_alive())
        self.assertEqual(output.getvalue(), b"")
        for start in (float("nan"), float("inf"), time.monotonic() + 20):
            with self.assertRaises(ModemError):
                ClockedSink(output.write, start_at=start)


if __name__ == "__main__":
    unittest.main()
