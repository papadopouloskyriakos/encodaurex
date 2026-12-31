#!/usr/bin/env python3
"""Play the verified five-layer source rows emitted by stream.py on a bounded clock."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import select
import sys
import threading
import time
import wave

from music import Decoder, GROUPS, Programme, RATE, ROW_BYTES, SOURCE_PER_GROUP, STRIDE, require

PERIOD = 480
ZERO = bytes(PERIOD * 4)
CONTROLS = list(range(60000, 60019))


def records(fd, sink, timeout):
    """Read complete JSONL records. A partial line cannot block the deadline."""
    buf = bytearray()
    while True:
        deadline = time.monotonic() + timeout
        while b'\n' not in buf:
            if sink.error:
                raise sink.error
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('timed out waiting for input record')
            if select.select([fd], [], [], min(.1, left))[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    if buf:
                        yield json.loads(buf)
                    return
                buf.extend(chunk)
                require(len(buf) <= 1024 * 1024, 'input record too large')
        line, _, buf = buf.partition(b'\n')
        yield json.loads(line)


def integrity_errors(final, prog, controls, roles):
    if final is None:
        return ['stream closed without end record']
    errors = []
    if final.get('complete') is not True:
        errors.append('receiver did not verify completion')
        if final.get('reason') and final['reason'] != 'both protected ends':
            errors.append(final['reason'])
    if final.get('controls') != controls or controls != CONTROLS:
        errors.append('observed and required controls disagree')
    if roles != ['START'] * 2 + ['PRIMARY'] * (len(CONTROLS)-4) + ['END'] * 2:
        errors.append('protected control roles disagree')
    count = final.get('ordered_available_bytes')
    if type(count) is not int or count != prog.source_bytes:
        errors.append('source byte count disagrees or is unavailable')
    if final.get('sha256') != prog.source_digest.hexdigest():
        errors.append('source digest disagrees or is unavailable')
    if prog.gid != GROUPS or prog.source_bytes != GROUPS * SOURCE_PER_GROUP * ROW_BYTES:
        errors.append('incomplete source groups')
    if not prog.samples or prog.segment != math.ceil(prog.samples / STRIDE):
        errors.append('incomplete programme')
    return errors


class Sink(threading.Thread):
    """One consumer clock, with explicit zero holds when verified PCM runs out."""
    def __init__(self, directory, reserve, slots, records, fast, timeout):
        super().__init__(daemon=True)
        self.directory, self.reserve, self.records = directory, reserve, records
        self.fast, self.timeout = fast, timeout
        self.queue = queue.Queue(slots)
        self.error = None
        self.aborting = threading.Event()
        self.holds = self.gaps = self.played = self.hold_events = self.late_periods = 0
        self.peak_slots = self.peak_wakeup_late = 0
        self.first = self.drained = None
        self.hash = hashlib.sha256()
        self.last_progress = time.monotonic()
        self.reserve_until = 0.

    def check_progress(self, started):
        if self.error:
            raise self.error
        if time.monotonic() - max(started, self.last_progress, self.reserve_until) >= self.timeout:
            raise TimeoutError('timed out waiting for file sink')

    def submit(self, item):
        started = time.monotonic()
        while True:
            self.check_progress(started)
            try:
                self.queue.put(item, timeout=.05)
                self.peak_slots = max(self.peak_slots, self.queue.qsize())
                return
            except queue.Full:
                pass

    def finish(self):
        started = time.monotonic()
        while self.is_alive():
            self.check_progress(started)
            self.join(.05)
        if self.error:
            raise self.error

    def run(self):
        try:
            with wave.open(str(self.directory/'accepted.wav'), 'wb') as wav:
                wav.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
                self.consume(wav)
        except Exception as error:
            self.error = error

    def consume(self, wav):
        while not self.aborting.is_set():
            try:
                item = self.queue.get(timeout=.1)
                break
            except queue.Empty:
                continue
        else:
            return
        if item is None:
            self.drained = time.monotonic()
            return
        index, pcm, gap = item
        if not self.fast:
            self.reserve_until = time.monotonic() + self.reserve
            if self.aborting.wait(self.reserve):
                return
        self.first = time.monotonic()
        pos = 0
        hold_start = None
        submitted = 0
        while not self.aborting.is_set():
            if pos == len(pcm):
                try:
                    item = self.queue.get_nowait() if not self.fast else self.queue.get(timeout=.1)
                    if hold_start is not None:
                        self.records.append(dict(event='hold', after=index, output_frame=hold_start,
                                                 frames=submitted-hold_start))
                        hold_start = None
                    if item is None:
                        break
                    index, pcm, gap = item
                    pos = 0
                except queue.Empty:
                    if self.fast:
                        continue
                    if hold_start is None:
                        hold_start = submitted
                        self.hold_events += 1
            if pos < len(pcm):
                chunk = pcm[pos:pos+PERIOD*4]
                pos += len(chunk)
            else:
                chunk = ZERO
            if not self.fast:
                deadline = self.first + submitted/RATE
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                late = time.monotonic() - deadline
                self.peak_wakeup_late = max(self.peak_wakeup_late, late)
                self.late_periods += late > PERIOD/RATE
            wav.writeframesraw(chunk)
            self.hash.update(chunk)
            if hold_start is not None:
                self.holds += len(chunk)//4
            elif gap:
                self.gaps += len(chunk)//4
            else:
                self.played += len(chunk)//4
            self.last_progress = time.monotonic()
            submitted += len(chunk)//4
        if hold_start is not None:
            self.records.append(dict(event='hold', after=index, output_frame=hold_start,
                                     frames=submitted-hold_start))
        if not self.fast:
            self.aborting.wait(max(0, self.first + submitted/RATE - time.monotonic()))
        self.drained = time.monotonic()


def run(args):
    args.out.mkdir(mode=0o700)
    started = time.monotonic()
    model = Decoder(args.model, args.threads)
    setup = time.monotonic() - started
    prog = Programme(args.edition)
    events, timings, sources = [], [], []
    sink = Sink(args.out, args.reserve, args.slots, events, args.fast, args.timeout)
    sink.start()
    origin = time.monotonic()
    final = None
    fence = args.resume_after_segment
    if fence >= 0:
        events.append(dict(event='restart_fence', through_segment=fence))
    first_ready = None
    controls, roles = [], []
    sink_closed = False
    problem = None
    try:
        with (open(args.input, 'rb', opener=lambda p, f: os.open(p, f | os.O_NONBLOCK))
              if args.input else sys.stdin.buffer) as pipe:
            for event in records(pipe.fileno(), sink, args.timeout):
                require(isinstance(event, dict) and final is None, 'invalid record or record after end')
                require(event.get('edition', args.edition) == args.edition, 'edition mismatch')
                if args.replay_from is not None:
                    clock = (event['adc_ready_frame'] - args.replay_from)/RATE
                    time.sleep(max(0., origin + clock - time.monotonic()))
                if event.get('end') is True:
                    final = event
                    continue
                if 'control' in event:
                    require(type(event['control']) is int, 'invalid control number')
                    controls.append(event['control'])
                    roles.append(event.get('role'))
                    if event['control'] == 60000:
                        events.append(dict(event='start', since_start_s=time.monotonic()-origin))
                    continue
                published = time.monotonic()
                for index, steps, use, data in prog.feed(event, args.blocks):
                    if index <= fence:
                        continue
                    begin = time.monotonic()
                    if data is None:
                        model.reset()
                        events.append(dict(event='missing', segment=index, silence_frames=use))
                        audio = bytes(use * 4)
                    else:
                        audio = model.render(data, steps, use, (min(prog.samples, RATE)+319)//320)
                        timings.append(time.monotonic()-begin)
                    if first_ready is None:
                        first_ready = time.monotonic()
                    sink.submit((index, audio, data is None))
                if not sink_closed and prog.samples and prog.segment * STRIDE >= prog.samples:
                    # The last source segment can precede the protected END controls.
                    sink.submit(None)
                    sink_closed = True
                sources.append(dict(first_gid=event['first_gid'], groups=event['groups'],
                                    available_s=published-origin, adc_ready_frame=event['adc_ready_frame']))
        if not sink_closed:
            sink.submit(None)
        sink.finish()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        problem = str(error)
        (args.out/'failure.json').write_text(json.dumps(dict(error=problem, last_group=prog.gid-1,
                                                            segments=prog.segment))+'\n')
    finally:
        sink.aborting.set()
        sink.join(.25)

    errors = integrity_errors(final, prog, controls, roles)
    if problem:
        errors.insert(0, problem)
    protocol_complete = not errors
    expected = max(0, (prog.samples or 0) - (fence+1)*STRIDE)
    if sink.played != expected or sink.gaps:
        errors.append('incomplete PCM coverage')
    if sink.is_alive():
        errors.append('file sink did not stop')
    complete = not errors
    def elapsed(stamp):
        return None if stamp is None else stamp-origin
    final = final or {}
    result = dict(outcome='COMPLETE' if complete else 'PARTIAL', edition=args.edition,
                  reasons=errors, receiver_complete=final.get('complete'),
                  source_bytes=prog.source_bytes, receiver_bytes=final.get('ordered_available_bytes'),
                  source_sha256=prog.source_digest.hexdigest(), receiver_sha256=final.get('sha256'),
                  receiver_controls=final.get('controls'), observed_roles=roles,
                  mode='unpaced-render' if args.fast else 'clocked-software-sink',
                  input='paced archived releases' if args.replay_from is not None else 'checked row stream',
                  edition_complete=bool(protocol_complete), capacity_segments=args.slots,
                  peak_queued_segments=sink.peak_slots, startup_reserve_s=args.reserve,
                  omitted_by_restart_frames=min(prog.samples or 0, (fence+1)*STRIDE),
                  decoder_setup_s=setup, library=model.version, decoded_segments=len(timings),
                  first_pcm_ready_s=elapsed(first_ready), first_play_s=elapsed(sink.first),
                  drained_s=elapsed(sink.drained), hold_frames=sink.holds, hold_events=sink.hold_events,
                  missing_source_frames=sink.gaps, received_music_frames=sink.played,
                  max_clock_wakeup_late_s=sink.peak_wakeup_late,
                  wakeups_over_one_period=sink.late_periods, period_frames=PERIOD,
                  programme_pcm_gain=1., hardware_xruns=None, audio_hardware_opened=False,
                  accepted_s16le_sha256=sink.hash.hexdigest(), controls=controls,
                  inference_total_s=sum(timings), inference_max_s=max(timings, default=None),
                  inference_median_s=sorted(timings)[len(timings)//2] if timings else None)
    (args.out/'events.json').write_text(json.dumps(events)+'\n')
    (args.out/'block-timing.json').write_text(json.dumps(sources)+'\n')
    (args.out/'receipt.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result), flush=True)
    return 0 if complete else 3


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model', type=Path, required=True)
    p.add_argument('--edition', type=int, required=True)
    p.add_argument('--blocks', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--input', type=Path, help='JSONL file, default is live standard input')
    p.add_argument('--replay-from', type=int, help='pace archived releases from this ADC frame')
    p.add_argument('--threads', type=int, default=2)
    p.add_argument('--slots', type=int, default=24)
    p.add_argument('--reserve', type=float, default=8., help='startup seconds after first decoded PCM')
    p.add_argument('--timeout', type=float, default=180.)
    p.add_argument('--resume-after-segment', type=int, default=-1,
                   help='last accepted segment; use fresh complete segments from this same read')
    p.add_argument('--fast', action='store_true', help='unpaced render for numerical comparisons')
    a = p.parse_args()
    a.blocks = a.blocks.resolve()
    if not (1 <= a.threads <= 8 and 1 <= a.slots <= 48 and 0 <= a.reserve <= 45 and
            1 <= a.timeout <= 600 and -1 <= a.resume_after_segment < 1819 and
            not (a.fast and a.replay_from is not None)):
        p.error('invalid queue, clock or worker settings')
    return run(a)


if __name__ == '__main__':
    raise SystemExit(main())
