"""Exercise output deadlines, bounded storage, and persisted samples."""
import hashlib
import io
import os
import select
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

from file_sink import ClockedFile, FileSink, PERIOD, ZERO, clock_deadlines_met, empty_result, wait_for_period


class FileClockTests(unittest.TestCase):
    def test_wake_lead_preserves_the_deadline_and_exposes_excess_delay(self):
        deadline = 100_000_000
        for oversleep, expected_late in [(0, 0), (10_450_000, 7_450_000), (15_000_000, 12_000_000)]:
            with self.subTest(oversleep=oversleep):
                after_sleep = 97_000_000 + oversleep
                ticks = [0, after_sleep, max(deadline, after_sleep)]
                with mock.patch('file_sink.time.monotonic_ns', side_effect=ticks), mock.patch('file_sink.time.sleep') as pause:
                    actual = wait_for_period(deadline, 3_000_000)
                pause.assert_called_once_with(.097)
                self.assertEqual(actual - deadline, expected_late)

    def test_full_period_lead_stays_runnable_until_the_scheduled_start(self):
        deadlines = [100_000_000, 110_000_000]
        ticks = [90_100_000, 99_999_999, deadlines[0], 100_100_000, 109_999_999, deadlines[1]]
        with mock.patch('file_sink.time.monotonic_ns', side_effect=ticks), mock.patch('file_sink.time.sleep') as pause:
            actual = [wait_for_period(deadline, 10_000_000) for deadline in deadlines]
        pause.assert_not_called()
        self.assertEqual(actual, deadlines)

    def test_paused_clock_counts_misses_and_preserves_pcm(self):
        pcm = bytes(range(256)) * 450
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'output.wav'
            sink = FileSink(path, 0, 2, len(pcm)//4, False, 3, lead_ms=10)
            try:
                started = sink.heartbeat.value
                sink.submit((0, pcm, False))
                sink.submit(None)
                deadline = time.monotonic() + 3
                while sink.heartbeat.value == started:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.002)
                os.kill(sink.process.pid, signal.SIGSTOP)
                try:
                    time.sleep(.09)
                finally:
                    os.kill(sink.process.pid, signal.SIGCONT)
                sink.finish()
            finally:
                sink.close()
            result = sink.result
            self.assertGreater(result['late_wakeups'], 0)
            self.assertGreaterEqual(result['late_writes'], result['late_wakeups'])
            self.assertEqual(result['periods'], 60)
            self.assertEqual(result['holds'], 0)
            self.assertIsNotNone(result['sync_s'])
            self.assertEqual(result['digest'], hashlib.sha256(pcm).hexdigest())
            with wave.open(str(path)) as wav:
                self.assertEqual(wav.readframes(wav.getnframes()), pcm)

    @unittest.skipUnless(hasattr(os, 'memfd_create'), 'Linux memory file')
    def test_hold_crosses_archive_boundary_and_resumes_at_the_right_frame(self):
        # One stereo frame remains in the first storage block when the first hold arrives.
        first = b'\x13\x00' * (2 * (25 * PERIOD - 1))
        last = b'\x09\x00' * 34
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'hold.wav'
            sink = FileSink(path, 0, 2, len(first)//4, False, 3)
            try:
                sink.submit((0, first, False))
                deadline = time.monotonic() + 3
                while not path.exists() or path.stat().st_size < 44 + ClockedFile.block_size:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.005)
                sink.submit((1, last, False))
                sink.submit(None)
                sink.finish()
            finally:
                sink.close()
            result = sink.result
            self.assertGreaterEqual(result['holds'], PERIOD)
            self.assertEqual(result['events'], [dict(event='hold', after=0, output_frame=len(first)//4,
                                                    frames=result['holds'])])
            expected = first + bytes(4 * result['holds']) + last
            self.assertEqual(result['archive_bytes'], len(expected))
            with wave.open(str(path)) as wav:
                self.assertEqual(wav.readframes(wav.getnframes()), expected)

    @unittest.skipUnless(hasattr(os, 'pidfd_open'), 'requires Linux pidfds')
    def test_writer_exits_if_standalone_player_disappears(self):
        script = ("import sys, time\n"
                  "from file_sink import FileSink, PERIOD\n"
                  "sink = FileSink(sys.argv[1], 0, 1, PERIOD, False, 3)\n"
                  "print(sink.process.pid, flush=True)\n"
                  "time.sleep(30)\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'interrupted.wav'
            with subprocess.Popen([sys.executable, '-c', script, str(path)], cwd=Path(__file__).parent,
                                  stdout=subprocess.PIPE, text=True) as parent:
                pid = int(parent.stdout.readline())
                fd = os.pidfd_open(pid)
                try:
                    deadline = time.monotonic() + 5
                    while not path.exists():
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.01)
                    parent.kill()
                    parent.wait(timeout=2)
                    self.assertTrue(select.select([fd], [], [], 2)[0], 'orphaned file clock')
                finally:
                    if not select.select([fd], [], [], 0)[0]:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    os.close(fd)
                    if parent.poll() is None:
                        parent.kill()

    def test_write_deadline_is_independent_of_wakeup(self):
        receipt = dict(mode='clocked-software-sink', first_play_s=1., received_music_frames=PERIOD+1,
                       missing_source_frames=0, hold_frames=0, file_finalized=True, file_sync_s=.1,
                       period_frames=PERIOD, clock_periods=2, wakeups_over_one_period=0,
                       writes_over_one_period=0, max_clock_wakeup_late_s=.0001, max_clock_write_late_s=.01)
        self.assertTrue(clock_deadlines_met(receipt))
        for changes in [dict(writes_over_one_period=1), dict(max_clock_write_late_s=.010000001),
                        dict(clock_periods=1), dict(period_frames=PERIOD*2), dict(file_finalized=False)]:
            self.assertFalse(clock_deadlines_met(receipt | changes))
        del receipt['writes_over_one_period']
        self.assertIsNone(clock_deadlines_met(receipt))

    @unittest.skipUnless(hasattr(os, 'memfd_create'), 'Linux memory file')
    def test_stalled_archive_applies_backpressure_before_reusing_storage(self):
        entered = threading.Event()
        release = threading.Event()
        archived = io.BytesIO()

        def archive(pcm):
            entered.set()
            if not release.wait(2):
                raise TimeoutError('test archive was not released')
            archived.write(pcm)

        result = empty_result()
        with mock.patch.object(ClockedFile, 'slots', 2), mock.patch.object(ClockedFile, 'block_size', len(ZERO)):
            sink = ClockedFile(mock.Mock(writeframesraw=archive), result)
            chunks = [b'a' * len(ZERO), b'b' * len(ZERO), b'c' * 8]
            writer = threading.Thread(target=sink.writeframesraw, args=(chunks[-1],))
            try:
                for chunk in chunks[:2]:
                    sink.writeframesraw(chunk)
                self.assertTrue(entered.wait(1))
                writer.start()
                writer.join(.05)
                self.assertTrue(writer.is_alive())
            finally:
                release.set()
                writer.join(2)
                sink.close()
            self.assertEqual(archived.getvalue(), b''.join(chunks))
            self.assertEqual(result['archive_bytes'], sum(map(len, chunks)))

    @unittest.skipUnless(hasattr(os, 'memfd_create'), 'Linux memory file')
    def test_storage_error_reaches_clock_and_finalization(self):
        writer = mock.Mock()
        writer.writeframesraw.side_effect = OSError('archive full')
        with mock.patch.object(ClockedFile, 'slots', 1), mock.patch.object(ClockedFile, 'block_size', len(ZERO)):
            sink = ClockedFile(writer, empty_result())
            sink.writeframesraw(ZERO)
            with self.assertRaisesRegex(OSError, 'archive full'):
                sink.writeframesraw(ZERO)
            with self.assertRaisesRegex(OSError, 'archive full'):
                sink.close()
