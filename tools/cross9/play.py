#!/usr/bin/env python3
"""Play the verified five-layer source rows emitted by stream.py on a bounded clock."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import queue
import sys
import threading
import time
import wave

from music import Decoder, GROUPS, Programme, RATE, require

PERIOD = 480
ZERO = bytes(PERIOD * 4)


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

    def submit(self, item):
        while not self.error:
            try:
                self.queue.put(item, timeout=.2)
                self.peak_slots = max(self.peak_slots, self.queue.qsize())
                return
            except queue.Full:
                pass
        raise self.error

    def run(self):
        try:
            with wave.open(str(self.directory/'accepted.wav'), 'wb') as wav:
                wav.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
                self.consume(wav)
        except Exception as error:
            self.error = error

    def consume(self, wav):
        deadline = time.monotonic() + self.timeout
        while not self.aborting.is_set():
            try:
                item = self.queue.get(timeout=.1)
                break
            except queue.Empty:
                require(time.monotonic() < deadline, 'timed out waiting for first PCM')
        else:
            return
        if item is None:
            raise ValueError('empty music input')
        index, pcm, gap = item
        if not self.fast:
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
                        self.records.append(dict(event='hold', after=index, frames=submitted-hold_start))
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
                    require((submitted-hold_start)/RATE < self.timeout, 'music input stalled')
            if pos < len(pcm):
                chunk = pcm[pos:pos+PERIOD*4]
                pos += len(chunk)
                if gap:
                    self.gaps += len(chunk)//4
                else:
                    self.played += len(chunk)//4
            else:
                chunk = ZERO
                self.holds += PERIOD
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
            submitted += len(chunk)//4
        if not self.fast:
            time.sleep(max(0, self.first + submitted/RATE - time.monotonic()))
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
    controls = []
    sink_closed = False
    try:
        with (args.input.open() if args.input else sys.stdin) as pipe:
            for line in pipe:
                event = json.loads(line)
                require(isinstance(event, dict) and not final, 'record after end')
                require(event.get('edition', args.edition) == args.edition, 'edition mismatch')
                if args.replay_from is not None:
                    clock = (event['adc_ready_frame'] - args.replay_from)/RATE
                    time.sleep(max(0., origin + clock - time.monotonic()))
                if event.get('end'):
                    final = event
                    break
                if 'control' in event:
                    controls.append(event['control'])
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
                if not sink_closed and prog.samples and prog.segment * 47520 >= prog.samples:
                    # The last source segment can precede the protected END controls.
                    sink.submit(None)
                    sink_closed = True
                sources.append(dict(first_gid=event['first_gid'], groups=event['groups'],
                                    available_s=published-origin, adc_ready_frame=event['adc_ready_frame']))
        require(final is not None, 'stream closed without end record')
        if not sink_closed:
            sink.submit(None)
        sink.join()
        if sink.error:
            raise sink.error
        expected = max(0, (prog.samples or 0) - (fence+1)*47520)
        protocol_complete = (final.get('controls') == list(range(60000,60019)) and
                             prog.gid == GROUPS and prog.samples and
                             prog.segment == math.ceil(prog.samples/47520))
        complete = bool(protocol_complete and sink.played == expected and not sink.gaps)
        result = dict(outcome='COMPLETE' if complete else 'PARTIAL', edition=args.edition,
                      mode='unpaced-render' if args.fast else 'clocked-software-sink',
                      input='paced archived releases' if args.replay_from is not None else 'checked row stream',
                      edition_complete=bool(protocol_complete), capacity_segments=args.slots,
                      peak_queued_segments=sink.peak_slots, startup_reserve_s=args.reserve,
                      omitted_by_restart_frames=min(prog.samples or 0, (fence+1)*47520),
                      decoder_setup_s=setup, library=model.version, decoded_segments=len(timings),
                      first_pcm_ready_s=first_ready-origin, first_play_s=sink.first-origin,
                      drained_s=sink.drained-origin, hold_frames=sink.holds, hold_events=sink.hold_events,
                      missing_source_frames=sink.gaps, received_music_frames=sink.played,
                      max_clock_wakeup_late_s=sink.peak_wakeup_late,
                      wakeups_over_one_period=sink.late_periods, period_frames=PERIOD,
                      programme_pcm_gain=1., hardware_xruns=None, audio_hardware_opened=False,
                      accepted_s16le_sha256=sink.hash.hexdigest(), controls=final.get('controls', []),
                      inference_total_s=sum(timings), inference_max_s=max(timings, default=None),
                      inference_median_s=sorted(timings)[len(timings)//2] if timings else None)
        (args.out/'events.json').write_text(json.dumps(events)+'\n')
        (args.out/'block-timing.json').write_text(json.dumps(sources)+'\n')
        (args.out/'receipt.json').write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result), flush=True)
        return 0 if complete else 3
    except BaseException as error:
        sink.aborting.set()
        sink.join()
        (args.out/'failure.json').write_text(json.dumps(dict(error=str(error), last_group=prog.gid-1,
                                                            segments=prog.segment))+'\n')
        raise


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
