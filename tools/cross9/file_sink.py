"""Bounded PCM transfer to an independently scheduled, file-only playback clock."""
import ctypes
import hashlib
import io
import multiprocessing as mp
import os
from pathlib import Path
import stat
import time
import wave

RATE = 48000
PERIOD = 480
FRAME_BYTES = 4
PERIOD_NS = PERIOD * 10**9 // RATE
ZERO = bytes(PERIOD * FRAME_BYTES)


def empty_result():
    return dict(played=0, gaps=0, holds=0, hold_events=0, first=None, drained=None,
                periods=0, late_wakeups=0, late_writes=0, max_wakeup_ns=0,
                max_write_late_ns=0, max_write_ns=0, worst_write_frame=None,
                sync_s=None, finalized=False, digest=hashlib.sha256().hexdigest(), events=[])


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
        self.read = self.written = 0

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
        self.ready.release()
        return True

    def take(self, timeout):
        if not self.ready.acquire(timeout=timeout):
            return False, None
        slot = self.read % self.slots
        size = self.lengths[slot]
        item = None
        if size:
            offset = slot * self.size
            pcm = bytes(memoryview(self.pcm).cast('B')[offset:offset+size])
            item = self.indices[slot], pcm, self.gaps[slot]
        self.read += 1
        self.free.release()
        return True, item


def consume(wav, ring, abort, heartbeat, reserve_until, reserve, fast, result, digest):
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
    if not fast:
        reserve_until.value = time.monotonic() + reserve
        if abort.wait(reserve):
            return
    first = time.monotonic_ns()
    result['first'] = first / 10**9
    pos = submitted = 0
    hold_start = None
    while not abort.is_set():
        if pos == len(pcm):
            ready, item = ring.take(.05 if fast else 0)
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
        if hold_start is None:
            pos += len(chunk)
        if not fast:
            deadline = first + submitted * 10**9 // RATE
            left = deadline - time.monotonic_ns()
            if left > 0:
                time.sleep(left / 10**9)
            wake = time.monotonic_ns()
        wav.writeframesraw(chunk)
        accepted = time.monotonic_ns()
        if not fast:
            wake_late = wake - deadline
            write_late = accepted - deadline
            result['periods'] += 1
            result['late_wakeups'] += wake_late > PERIOD_NS
            result['late_writes'] += write_late > PERIOD_NS
            result['max_wakeup_ns'] = max(result['max_wakeup_ns'], wake_late)
            result['max_write_ns'] = max(result['max_write_ns'], accepted-wake)
            if write_late > result['max_write_late_ns']:
                result['max_write_late_ns'] = write_late
                result['worst_write_frame'] = submitted
        digest.update(chunk)
        frames = len(chunk) // FRAME_BYTES
        result['holds' if hold_start is not None else 'gaps' if gap else 'played'] += frames
        heartbeat.value = accepted / 10**9
        submitted += frames
    if hold_start is not None:
        result['events'].append(dict(event='hold', after=index, output_frame=hold_start,
                                     frames=submitted-hold_start))
    if not fast:
        abort.wait(max(0, (first + submitted * 10**9 // RATE - time.monotonic_ns()) / 10**9))
    result['drained'] = time.monotonic()


class OutputFile(io.FileIO):
    def write(self, data):
        # wave assumes its stream accepts the entire chunk, including header patches.
        if super().write(data) != len(data):
            raise OSError('short write to output WAV')
        return len(data)


def write_output(path, ring, abort, heartbeat, reserve_until, reserve, fast, cpu, reply):
    result = empty_result()
    digest = hashlib.sha256()
    error = None
    try:
        if cpu is not None:
            os.sched_setaffinity(0, {cpu})
        # FileIO submits each period to the kernel before the acceptance timestamp.
        with OutputFile(path, 'wb') as output:
            with wave.open(output, 'wb') as wav:
                wav.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
                consume(wav, ring, abort, heartbeat, reserve_until, reserve, fast, result, digest)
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
    def __init__(self, path, reserve, slots, max_frames, fast, timeout, cpu=None):
        ctx = mp.get_context('spawn')
        self.ring = SegmentRing(ctx, slots, max_frames)
        self.abort = ctx.Event()
        self.heartbeat = ctx.RawValue(ctypes.c_double, time.monotonic())
        self.reserve_until = ctx.RawValue(ctypes.c_double, 0.)
        self.result = empty_result()
        self.error = None
        self.peak_slots = 0
        self.timeout = timeout
        self.reply, sender = ctx.Pipe(duplex=False)
        self.process = ctx.Process(target=write_output, daemon=True,
                                   args=(Path(path), self.ring, self.abort, self.heartbeat,
                                         self.reserve_until, reserve, fast, cpu, sender))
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
                self.peak_slots = max(self.peak_slots, self.ring.ready.get_value())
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
