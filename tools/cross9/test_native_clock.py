"""Exercise the native monotonic timer, PCM write and archive path."""
import ctypes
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
from native_clock import PeriodQueue


LIBRARY = os.environ.get('ENCODAUREX_TEST_CLOCK_LIBRARY')


@unittest.skipUnless(LIBRARY, 'supply a built Linux clock using ENCODAUREX_TEST_CLOCK_LIBRARY')
class NativeClockTests(unittest.TestCase):
    def test_delayed_collection_and_late_submission(self):
        with tempfile.TemporaryFile() as output:
            clock = PeriodQueue(LIBRARY, output.fileno(), lead_ms=5)
            try:
                self.assertEqual(clock.capacity, 25)
                start = time.monotonic_ns() + 40_000_000
                chunks = [bytes([index]) * 8 for index in range(clock.capacity)]
                for index, pcm in enumerate(chunks):
                    clock.put(start + index * PERIOD_NS, index * 8, pcm)
                # The writer is in a separate native thread while the collector sleeps.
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

    @unittest.skipUnless(shutil.which('cc'), 'write return injection requires a C compiler')
    def test_late_or_short_write_is_never_counted_as_on_time(self):
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            shim = str(Path(tmp) / 'write.so')
            subprocess.run(['cc', '-fPIC', '-shared', str(here/'test_clock_write.c'), '-ldl',
                            '-o', shim], check=True)
            env = dict(os.environ, LD_PRELOAD=shim, ENCODAUREX_TEST_CLOCK_LIBRARY=str(Path(LIBRARY).resolve()))
            subprocess.run([sys.executable, '-c', 'from test_native_clock import check_write, check_standby; check_write(); check_standby()'],
                           cwd=here, env=env, check=True, timeout=8)

    def test_only_the_writer_inherits_the_selected_cpu(self):
        allowed = os.sched_getaffinity(0)
        if len(allowed) < 2:
            self.skipTest('requires two allowed CPUs')
        threads = Path('/proc/self/task')
        with tempfile.TemporaryFile() as output:
            before = set(threads.iterdir())
            clock = PeriodQueue(LIBRARY, output.fileno(), cpu=min(allowed))
            try:
                worker, = set(threads.iterdir()) - before
                self.assertEqual(os.sched_getaffinity(int(worker.name)), {min(allowed)})
                self.assertEqual(os.sched_getaffinity(0), allowed)
            finally:
                clock.close()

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
            clock = PeriodQueue(LIBRARY, output.fileno(), lead_ms=5)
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


def check_write():
    for mode in ('slow', 'short'):
        with tempfile.TemporaryFile() as output:
            fd = output.fileno()
            clock = PeriodQueue(LIBRARY, fd)
            try:
                with mock.patch.dict(os.environ, CROSS9_TEST_WRITE_FD=str(fd), CROSS9_TEST_WRITE_MODE=mode):
                    start = time.monotonic_ns() + 2 * PERIOD_NS
                    clock.put(start, 0, b'abcd')
                    if mode == 'short':
                        with unittest.TestCase().assertRaises(OSError):
                            clock.take()
                        assert os.pread(fd, 4, 0) == b'abc'
                    else:
                        wake, accepted = clock.take()
                        assert wake >= start and accepted - wake >= 3 * PERIOD_NS
                        assert os.pread(fd, 4, 0) == b'abcd'
            finally:
                clock.close()


def check_standby():
    cpus = sorted(os.sched_getaffinity(0))
    count = ctypes.CDLL(None).cross9_test_write_calls
    for both_delayed in (False, True):
        with tempfile.TemporaryFile() as output:
            rd, wr = os.pipe()
            clock = PeriodQueue(LIBRARY, output.fileno(), cpu=cpus[0], standby_cpu=cpus[-1])
            before = count()
            try:
                env = dict(CROSS9_TEST_CLOCK_GATE=str(rd), CROSS9_TEST_WRITE_MODE='count',
                           CROSS9_TEST_WRITE_FD=str(output.fileno()))
                if both_delayed:
                    env['CROSS9_TEST_GATE_BOTH'] = '1'
                with mock.patch.dict(os.environ, env):
                    start = time.monotonic_ns() + 4 * PERIOD_NS
                    chunks = [i.to_bytes(4, 'little') for i in range(8)]
                    for i, data in enumerate(chunks):
                        clock.put(start + i * PERIOD_NS, 4*i, data)
                    if both_delayed:
                        time.sleep(.09)
                        os.write(wr, b'++')
                    for i in range(len(chunks)):
                        wake, accepted = clock.take()
                        assert start+i*PERIOD_NS <= wake <= accepted
                        if both_delayed and i == 0:
                            assert accepted - start > PERIOD_NS
                    if not both_delayed:
                        assert clock.standby_periods == len(chunks)
                    assert os.pread(output.fileno(), 32, 0) == b''.join(chunks)
                    os.write(wr, b'++')
                    clock.close()
                    assert count() - before == len(chunks)
            finally:
                os.close(wr)
                clock.close()
                os.close(rd)
