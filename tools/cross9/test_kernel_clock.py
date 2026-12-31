"""Exercise the real kernel timer, timestamp, PCM write and archive path."""
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

from file_sink import ClockedFile, FileSink, PERIOD_NS, ZERO, consume, empty_result
from kernel_clock import PeriodQueue


LIBRARY = os.environ.get('ENCODAUREX_TEST_CLOCK_LIBRARY')


@unittest.skipUnless(LIBRARY, 'supply a built Linux clock using ENCODAUREX_TEST_CLOCK_LIBRARY')
class KernelClockTests(unittest.TestCase):
    def test_delayed_collection_and_late_submission(self):
        with tempfile.TemporaryFile() as output:
            clock = PeriodQueue(LIBRARY, output.fileno())
            try:
                self.assertEqual(clock.capacity, 25)
                start = time.monotonic_ns() + 40_000_000
                chunks = [bytes([index]) * 8 for index in range(clock.capacity)]
                for index, pcm in enumerate(chunks):
                    clock.put(start + index * PERIOD_NS, index * 8, pcm)
                # The writer is in the kernel while the collector sleeps.
                time.sleep(.5)
                before_collecting = time.monotonic_ns()
                self.assertEqual(output.read(), b''.join(chunks))
                for index in range(len(chunks)):
                    wake, accepted = clock.take()
                    self.assertLessEqual(start + index * PERIOD_NS, wake)
                    self.assertLessEqual(wake, accepted)
                    self.assertLess(accepted, before_collecting)
                late = time.monotonic_ns() - 3 * PERIOD_NS
                clock.put(late, 0, b'tail')
                wake, accepted = clock.take()
                self.assertGreater(wake - late, PERIOD_NS)
                self.assertLessEqual(wake, accepted)
                self.assertEqual(os.pread(output.fileno(), 4, 0), b'tail')
            finally:
                clock.close()

    @unittest.skipUnless(shutil.which('cc'), 'clock-step injection requires a C compiler')
    def test_invalid_wall_stamps_use_verified_monotonic_completion(self):
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            shim = str(Path(tmp) / 'shift.so')
            subprocess.run(['cc', '-fPIC', '-shared', str(here/'test_clock_step.c'), '-ldl',
                            '-o', shim], check=True)
            env = dict(os.environ, LD_PRELOAD=shim, ENCODAUREX_TEST_CLOCK_LIBRARY=str(Path(LIBRARY).resolve()))
            subprocess.run([sys.executable, '-c', 'from test_kernel_clock import check_step; check_step()'],
                           cwd=here, env=env, check=True, timeout=8)

    def test_failed_write_and_close_with_outstanding_work(self):
        with open(os.devnull, 'rb') as readonly:
            clock = PeriodQueue(LIBRARY, readonly.fileno())
            try:
                now = time.monotonic_ns()
                for index in range(clock.capacity):
                    clock.put(now + 2 * PERIOD_NS + index * 1000, index * 4, b'abcd')
                with self.assertRaises(OSError):
                    clock.take()
            finally:
                clock.close()
        with tempfile.TemporaryFile() as output:
            clock = PeriodQueue(LIBRARY, output.fileno())
            clock.put(time.monotonic_ns() + 4 * PERIOD_NS, 0, b'abcd')
            clock.close()
            self.assertEqual(output.read(), b'abcd')

    def test_sealed_slots_wrap_and_final_partial_period_is_archived(self):
        chunks = [bytes([i]) * len(ZERO) for i in range(11)] + [b'last']
        digest = hashlib.sha256()
        result = empty_result()
        ring = mock.Mock()
        ring.take.side_effect = [(True, (0, b''.join(chunks), False)), (True, None)]
        archived = io.BytesIO()
        with mock.patch.object(ClockedFile, 'slots', 2), mock.patch.object(ClockedFile, 'block_size', 2 * len(ZERO)):
            storage = ClockedFile(mock.Mock(writeframesraw=archived.write), result)
            clock = PeriodQueue(LIBRARY, storage.fd)
            try:
                consume(storage, ring, threading.Event(), mock.Mock(), mock.Mock(), .05,
                        False, 0, result, digest, clock)
            finally:
                clock.close()
                storage.close()
        pcm = b''.join(chunks)
        self.assertEqual(result['periods'], len(chunks))
        self.assertEqual(result['archive_blocks'], 6)
        self.assertEqual(result['archive_bytes'], len(pcm))
        self.assertEqual(result['played'], len(pcm) // 4)
        self.assertEqual(result['holds'], 0)
        self.assertEqual(archived.getvalue(), pcm)
        self.assertEqual(digest.digest(), hashlib.sha256(pcm).digest())

    def test_starved_player_records_silent_holds_and_resumes(self):
        first = b'1234' * 479
        last = b'5678' * 17
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'hold.wav'
            sink = FileSink(path, .05, 2, 480, False, 4, clock_library=LIBRARY)
            try:
                sink.submit((0, first, False))
                limit = time.monotonic() + 4
                while sink.heartbeat.value <= sink.reserve_until.value or not sink.reserve_until.value:
                    self.assertLess(time.monotonic(), limit)
                    time.sleep(.005)
                time.sleep(.03)
                sink.submit((1, last, False))
                sink.submit(None)
                sink.finish()
            finally:
                sink.close()
            result = sink.result
            self.assertGreaterEqual(result['holds'], 480)
            self.assertEqual(result['events'], [dict(event='hold', after=0, output_frame=479, frames=result['holds'])])
            pcm = first + bytes(4 * result['holds']) + last
            with wave.open(str(path)) as wav:
                self.assertEqual(wav.getnframes(), len(pcm) // 4)
                self.assertEqual(wav.readframes(wav.getnframes()), pcm)
            self.assertEqual(result['digest'], hashlib.sha256(pcm).hexdigest())


def check_step():
    # All four kernel operations really execute for each period.
    result = empty_result()
    archive = io.BytesIO()
    ring = mock.Mock()
    pcm = bytes(range(256)) * 30
    ring.take.side_effect = [(True, (0, pcm, False)), (True, None)]
    storage = ClockedFile(mock.Mock(writeframesraw=archive.write), result)
    clock = PeriodQueue(LIBRARY, storage.fd)
    take = clock.take
    def shifted_take():
        if clock.collected == 0:
            time.sleep(.12)
        with mock.patch.dict(os.environ, CROSS9_TEST_SHIFT='1'):
            return take()
    try:
        with mock.patch.object(clock, 'take', shifted_take):
            consume(storage, ring, threading.Event(), mock.Mock(), mock.Mock(), .03, False, 0,
                    result, hashlib.sha256(), clock)
        assert result['monotonic_observation_periods'] == result['periods'] == 4
        assert result['late_writes'] == 4 and result['max_write_late_ns'] > PERIOD_NS
        assert result['max_write_ns'] == result['max_write_late_ns']
        # Two steps can restore the old offset. Invalidate every previously
        # queued marker despite the before and after calibrations agreeing.
        timer = next(f.name for f in Path('/proc/self/fd').iterdir()
                     if f.exists() and os.readlink(f) == 'anon_inode:[timerfd]')
        deadline = time.monotonic_ns() + 3 * PERIOD_NS
        for i in range(2):
            clock.put(deadline + i * PERIOD_NS, len(pcm) + 4*i, b'1234')
        with mock.patch.dict(os.environ, CROSS9_TEST_CANCELED_FD=timer):
            clock.take()
        assert clock.used_observation
        clock.take()
        assert clock.used_observation
        clock.put(time.monotonic_ns() + 2 * PERIOD_NS, len(pcm)+8, b'5678')
        clock.take()
        assert not clock.used_observation
    finally:
        clock.close()
        storage.close()
    assert archive.getvalue() == pcm
