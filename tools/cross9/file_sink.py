"""Bounded PCM transfer to an independently scheduled, file-only playback clock."""
import ctypes
from collections import deque
import hashlib
import io
import multiprocessing as mp
import os
from pathlib import Path
import queue
import stat
import sys
import threading
import time
import wave

from native_clock import PeriodQueue

RATE = 48000
PERIOD = 480
FRAME_BYTES = 4
PERIOD_NS = PERIOD * 10**9 // RATE
ZERO = bytes(PERIOD * FRAME_BYTES)


def empty_result():
    return dict(played=0, gaps=0, holds=0, hold_events=0, first=None, drained=None,
                periods=0, late_wakeups=0, late_writes=0, max_wakeup_ns=0,
                max_write_late_ns=0, max_write_ns=0, worst_write_frame=None, late_examples=[],
                sync_s=None, clock_thread_cpu_s=0., finalized=False, clock_output=None, archive_blocks=0,
                archive_bytes=0, max_archive_write_s=0., max_archive_lag_s=0.,
                digest=hashlib.sha256().hexdigest(), events=[])


def clock_deadlines_met(play):
    """A legacy or empty receipt cannot qualify the file clock."""
    if (play['mode'] != 'clocked-software-sink' or play['first_play_s'] is None or
            'writes_over_one_period' not in play):
        return None
    frames = play['received_music_frames'] + play['missing_source_frames'] + play['hold_frames']
    return (play['file_finalized'] and play['file_sync_s'] is not None and
            play['period_frames'] == PERIOD and frames > 0 and
            play['clock_periods'] == (frames + PERIOD - 1) // PERIOD and
            play['wakeups_over_one_period'] == play['writes_over_one_period'] == 0 and
            0 <= play['max_clock_wakeup_late_s'] <= play['max_clock_write_late_s'] <= PERIOD_NS / 1e9)


class SegmentRing:
    """One producer and one consumer. Publish a slot only after copying all its bytes."""
    def __init__(self, ctx, slots, max_frames):
        self.slots = slots
        self.size = max_frames * FRAME_BYTES
        self.pcm = ctx.RawArray(ctypes.c_ubyte, slots * self.size)
        self.lengths = ctx.RawArray(ctypes.c_int, slots)
        self.indices = ctx.RawArray(ctypes.c_int, slots)
        self.gaps = ctx.RawArray(ctypes.c_bool, slots)
        self.free = ctx.Semaphore(slots)
        self.ready = ctx.Semaphore(0)
        self.taken = ctx.RawValue(ctypes.c_uint64, 0)
        self.written = self.peak_slots = 0

    def put(self, item, timeout):
        if not self.free.acquire(timeout=timeout):
            return False
        slot = self.written % self.slots
        size = 0
        if item is not None:
            index, pcm, gap = item
            size = len(pcm)
            if not 0 < size <= self.size or size % FRAME_BYTES:
                raise ValueError('invalid PCM segment length')
            offset = slot * self.size
            memoryview(self.pcm).cast('B')[offset:offset+size] = pcm
            self.indices[slot], self.gaps[slot] = index, gap
        self.lengths[slot] = size
        self.written += 1
        self.peak_slots = max(self.peak_slots, self.written - self.taken.value)
        self.ready.release()
        return True

    def take(self, timeout):
        if not self.ready.acquire(timeout=timeout):
            return False, None
        slot = self.taken.value % self.slots
        size = self.lengths[slot]
        item = None
        if size:
            offset = slot * self.size
            pcm = bytes(memoryview(self.pcm).cast('B')[offset:offset+size])
            item = self.indices[slot], pcm, self.gaps[slot]
        self.taken.value += 1
        self.free.release()
        return True, item


def wait_for_period(deadline, lead_ns):
    remaining = deadline - time.monotonic_ns() - lead_ns
    if remaining > 0:
        time.sleep(remaining / 10**9)
    # The lead only changes when the thread becomes runnable. Never submit early.
    now = time.monotonic_ns()
    while now < deadline:
        now = time.monotonic_ns()
    return now


def consume(wav, ring, abort, heartbeat, reserve_until, reserve, fast, lead_ns, result, digest, writer=None):
    while not abort.is_set():
        ready, item = ring.take(.05)
        if ready:
            break
    else:
        return
    if item is None:
        result['drained'] = time.monotonic()
        return
    index, pcm, gap = item
    first = time.monotonic_ns() + round(reserve * 1e9)
    if not fast:
        reserve_until.value = first / 1e9
        ahead = writer.capacity * PERIOD_NS if writer else 0
        if abort.wait(max(0., (first - time.monotonic_ns() - ahead) / 1e9)):
            return
    cpu_start = time.thread_time()
    if writer is None:
        first = time.monotonic_ns()
        result['first'] = first / 10**9
    pos = submitted = 0
    hold_start = None
    pending = deque()

    def account(chunk, kind, start_frame, deadline, wake, accepted):
        if not fast:
            wake_late = wake - deadline
            write_late = accepted - deadline
            result['periods'] += 1
            write_span = accepted - wake
            result['late_wakeups'] += wake_late > PERIOD_NS
            result['late_writes'] += write_late > PERIOD_NS
            if write_late > PERIOD_NS and len(result['late_examples']) < 12:
                result['late_examples'].append(dict(frame=start_frame, wake_ns=wake_late,
                                                    write_ns=write_span,
                                                    completion_late_ns=write_late))
            result['max_wakeup_ns'] = max(result['max_wakeup_ns'], wake_late)
            result['max_write_ns'] = max(result['max_write_ns'], write_span)
            if write_late > result['max_write_late_ns']:
                result['max_write_late_ns'] = write_late
                result['worst_write_frame'] = start_frame
        digest.update(chunk)
        result[kind] += len(chunk) // FRAME_BYTES
        heartbeat.value = accepted / 1e9

    def collect():
        wake, accepted = writer.take()
        chunk, kind, start_frame, deadline, block = pending.popleft()
        if start_frame == 0:
            result['first'] = accepted / 1e9
        account(chunk, kind, start_frame, deadline, wake, accepted)
        if block is not None:
            wav.blocks.put((*block, accepted / 1e9))

    def drain():
        while pending:
            collect()

    while not abort.is_set():
        deadline = first + submitted * 10**9 // RATE
        if pos == len(pcm):
            # A queued period must not force a premature hold decision.
            timeout = max(0., (deadline-time.monotonic_ns()) / 1e9) if writer else 0
            ready, item = ring.take(.05 if fast else timeout)
            if ready:
                if hold_start is not None:
                    result['events'].append(dict(event='hold', after=index, output_frame=hold_start,
                                                 frames=submitted-hold_start))
                    hold_start = None
                if item is None:
                    break
                index, pcm, gap = item
                pos = 0
            elif fast:
                continue
            elif hold_start is None:
                hold_start = submitted
                result['hold_events'] += 1
        chunk = pcm[pos:pos+len(ZERO)] if pos < len(pcm) else ZERO
        kind = 'holds' if hold_start is not None else 'gaps' if gap else 'played'
        if hold_start is None:
            pos += len(chunk)
        if writer:
            if len(pending) == writer.capacity:
                collect()
            offset, block = wav.reserve_period(len(chunk), drain)
            writer.put(deadline, offset, chunk)
            pending.append((chunk, kind, submitted, deadline, block))
        else:
            wake = None if fast else wait_for_period(deadline, lead_ns)
            wav.writeframesraw(chunk)
            account(chunk, kind, submitted, deadline, wake, time.monotonic_ns())
        submitted += len(chunk) // FRAME_BYTES
    drain()
    if hold_start is not None:
        result['events'].append(dict(event='hold', after=index, output_frame=hold_start,
                                     frames=submitted-hold_start))
    if not fast:
        abort.wait(max(0, (first + submitted * 10**9 // RATE - time.monotonic_ns()) / 10**9))
    result['drained'] = time.monotonic()
    result['clock_thread_cpu_s'] = time.thread_time() - cpu_start


class OutputFile(io.FileIO):
    def write(self, data):
        # wave assumes its stream accepts the entire chunk, including header patches.
        if super().write(data) != len(data):
            raise OSError('short write to output WAV')
        return len(data)


class ClockedFile:
    """Write periods into a bounded Linux memory file while a second thread archives them."""
    block_size = 25 * len(ZERO)
    slots = 64

    def __init__(self, wav, result):
        self.wav, self.result = wav, result
        self.fd = os.memfd_create('cross9-pcm')
        try:
            # Fault in all 16 seconds of storage before starting the sample clock.
            if os.pwrite(self.fd, bytes(self.block_size * self.slots), 0) != self.block_size * self.slots:
                raise OSError('could not reserve the PCM memory file')
            self.available = threading.Semaphore(self.slots)
            self.blocks = queue.SimpleQueue()
            self.slot = self.used = 0
            self.error = None
            self.thread = threading.Thread(target=self.archive, daemon=True)
            self.thread.start()
        except BaseException:
            os.close(self.fd)
            raise

    def archive(self):
        try:
            shown = 0
            while (block := self.blocks.get()) is not None:
                offset, size, sealed = block
                pcm = os.pread(self.fd, size, offset)
                if len(pcm) != size:
                    raise OSError('short read from PCM memory file')
                begin = time.monotonic()
                self.wav.writeframesraw(pcm)
                end = time.monotonic()
                self.result['archive_blocks'] += 1
                self.result['archive_bytes'] += size
                self.result['max_archive_write_s'] = max(self.result['max_archive_write_s'], end-begin)
                self.result['max_archive_lag_s'] = max(self.result['max_archive_lag_s'], end-sealed)
                self.available.release()
                for sample in self.result['late_examples'][shown:]:
                    print('File clock missed a period', sample, file=sys.stderr, flush=True)
                    shown += 1
        except Exception as error:
            self.error = error
            self.available.release()

    def seal(self):
        self.blocks.put((self.slot * self.block_size, self.used, time.monotonic()))
        self.slot = (self.slot + 1) % self.slots
        self.used = 0

    def reserve_period(self, size, drain):
        # Publish a sealed block to the archiver only after its last queued
        # write has a verified completion. Never split an individual period.
        if not self.used and not self.available.acquire(blocking=False):
            drain()
            self.available.acquire()
        if self.error:
            raise self.error
        start = self.slot * self.block_size
        offset = start + self.used
        self.used += size
        block = None
        if self.block_size - self.used < len(ZERO):
            block = start, self.used
            self.slot = (self.slot + 1) % self.slots
            self.used = 0
        return offset, block

    def writeframesraw(self, data):
        # A partial final period or a following hold can straddle a storage block.
        while data:
            if not self.used:
                self.available.acquire()
            if self.error:
                raise self.error
            size = min(len(data), self.block_size - self.used)
            if os.pwrite(self.fd, data[:size], self.slot * self.block_size + self.used) != size:
                raise OSError('short write to PCM memory file')
            self.used += size
            if self.used == self.block_size:
                self.seal()
            data = data[size:]

    def close(self):
        try:
            if self.used:
                self.seal()
            self.blocks.put(None)
            self.thread.join()
            if self.error:
                raise self.error
        finally:
            os.close(self.fd)


def exit_with_parent():
    # A signalled standalone player cannot join its writer or unblock a stuck archive.
    mp.parent_process().join()
    os._exit(1)


def write_output(path, ring, abort, heartbeat, reserve_until, reserve, fast, cpu, lead_ns, reply, clock_library=None, standby_cpu=None):
    result = empty_result()
    digest = hashlib.sha256()
    error = None
    try:
        threading.Thread(target=exit_with_parent, daemon=True).start()
        with OutputFile(path, 'wb') as output:
            with wave.open(output, 'wb') as wav:
                wav.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
                staged = None if fast or not hasattr(os, 'memfd_create') else ClockedFile(wav, result)
                result['clock_output'] = 'bounded-memory-file' if staged else 'direct-wav'
                writer = None
                try:
                    if cpu is not None and not clock_library:
                        os.sched_setaffinity(0, {cpu})
                    if clock_library:
                        if not staged:
                            raise ValueError('native clock requires a Linux PCM memory file')
                        writer = PeriodQueue(clock_library, staged.fd, lead_ns // 1_000_000, cpu, standby_cpu)
                        result['writer_window_periods'] = writer.capacity
                        result['standby_delay_ms'] = writer.standby_delay_ms
                    consume(staged or wav, ring, abort, heartbeat, reserve_until, reserve, fast, lead_ns,
                            result, digest, writer)
                except Exception:
                    if writer:
                        # Discard the unsealed tail after a failed writer operation.
                        staged.used = 0
                    raise
                finally:
                    if writer:
                        result['clock_thread_cpu_s'] = writer.close()
                        result['standby_periods'] = writer.standby_periods
                    if staged:
                        staged.close()
                frames = result['played'] + result['gaps'] + result['holds']
                if staged and result['archive_bytes'] != FRAME_BYTES * frames:
                    raise OSError('archived PCM length disagrees with the output clock')
            if stat.S_ISREG(os.fstat(output.fileno()).st_mode):
                started = time.monotonic()
                os.fsync(output.fileno())
                result['sync_s'] = time.monotonic() - started
        result['finalized'] = True
    except Exception as exc:
        error = str(exc) or type(exc).__name__
    finally:
        result['digest'] = digest.hexdigest()
        reply.send((result, error))
        reply.close()


class FileSink:
    def __init__(self, path, reserve, slots, max_frames, fast, timeout, cpu=None, lead_ms=0, clock_library=None, standby_cpu=None):
        ctx = mp.get_context('spawn')
        self.ring = SegmentRing(ctx, slots, max_frames)
        self.abort = ctx.Event()
        self.heartbeat = ctx.RawValue(ctypes.c_double, time.monotonic())
        self.reserve_until = ctx.RawValue(ctypes.c_double, 0.)
        self.result = empty_result()
        self.error = None
        self.timeout = timeout
        self.reply, sender = ctx.Pipe(duplex=False)
        self.process = ctx.Process(target=write_output, daemon=True,
                                   args=(Path(path), self.ring, self.abort, self.heartbeat,
                                         self.reserve_until, reserve, fast, cpu, lead_ms * 1000000, sender, clock_library, standby_cpu))
        self.process.start()
        sender.close()

    def poll(self):
        if self.reply.closed or not self.reply.poll():
            return
        try:
            self.result, error = self.reply.recv()
            if error:
                self.error = OSError(error)
        except EOFError:
            self.error = RuntimeError('file sink exited without its receipt')
        finally:
            self.reply.close()

    def check_progress(self, started):
        self.poll()
        if self.error:
            raise self.error
        if time.monotonic() - max(started, self.heartbeat.value, self.reserve_until.value) >= self.timeout:
            raise TimeoutError('timed out waiting for file sink')

    def submit(self, item):
        started = time.monotonic()
        while True:
            self.check_progress(started)
            if self.reply.closed:
                raise RuntimeError('file sink closed before submission')
            if self.ring.put(item, .05):
                return

    def finish(self):
        started = time.monotonic()
        while self.process.is_alive():
            self.check_progress(started)
            self.process.join(.05)
        self.poll()
        if self.error:
            raise self.error
        if self.process.exitcode or not self.result['finalized']:
            raise RuntimeError('file sink did not finalize output')

    def close(self):
        self.abort.set()
        deadline = time.monotonic() + .25
        while self.process.is_alive() and time.monotonic() < deadline:
            self.poll()
            self.process.join(.02)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()
        self.poll()
        self.reply.close()
        self.process.close()
