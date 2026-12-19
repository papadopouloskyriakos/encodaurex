"""Explicit bounded INT16 A76 playback trial with a single persistent clock."""

import argparse
import hashlib
import io
import json
import os
import resource
import sys
import time
import wave
from contextlib import contextmanager
from pathlib import Path

from .cpu import a76_candidates
from .inference import Reader, pcm_bytes, stream
from .modem import ModemError
from .playback import ClockedSink, audio_verdict


NETWORK_SHA256 = '1c2e380cc218b8e9784702d20be3cd1f871e5735cb53566cd9c49d5187f8d684'


@contextmanager
def a76_worker():
    original = os.sched_getaffinity(0)
    guard = os.sched_getaffinity(os.getppid())
    chosen = {6, 7}
    if (not chosen <= original or guard != set(range(8))
            or set(a76_candidates(Path('/proc/cpuinfo').read_text(), original)) != chosen):
        raise ModemError('sustained trial requires identified A76 cores and unrestricted guard')
    try:
        os.sched_setaffinity(0, chosen)
        if os.sched_getaffinity(0) != chosen or os.sched_getaffinity(os.getppid()) != guard:
            raise ModemError('worker or guard mask readback failed')
        print(json.dumps({'phase': 'AFFINITY', 'worker': sorted(chosen), 'guard': sorted(guard)}),
              file=sys.stderr, flush=True)
        yield
    finally:
        os.sched_setaffinity(0, original)
        if os.sched_getaffinity(0) != original:
            raise ModemError('worker mask restoration failed')


class Schedule:
    def __init__(self, origin, clock=time.monotonic, sleep=time.sleep):
        self.origin, self.clock, self.sleep = origin, clock, sleep
    def start(self, frames):
        nominal = self.origin + frames / 48000
        before = self.clock()
        now = before
        while now < nominal:
            self.sleep(nominal - now)
            now = self.clock()
        return {'nominal_monotonic': nominal, 'started_monotonic': now,
                'pacing_wait_seconds': now - before, 'schedule_debt_seconds': now - nominal}


def checked(path, expected, maximum):
    with path.open('rb') as source:
        raw = source.read(maximum + 1)
    if len(raw) > maximum or hashlib.sha256(raw).hexdigest() != expected:
        raise ModemError('fixture hash or size mismatch')
    return raw


def finished(seconds, frames, elapsed, requested, validation30=False):
    if validation30:
        return frames >= seconds * 48000
    return requested or elapsed >= seconds


def play(args):
    from .hybrid import HybridDecoder, wait_guard
    encoded = checked(args.input, args.input_sha256, 16384)
    reference = checked(args.reference, args.reference_sha256, 1_000_000)
    with wave.open(io.BytesIO(reference)) as wav:
        if (wav.getnframes(), wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (190560, 48000, 2, 2):
            raise ModemError('expected verified 3.97 second stereo fixture')
        expected_pcm = hashlib.sha256(wav.readframes(190560)).hexdigest()
    del reference
    test = Reader(io.BytesIO(encoded))
    segments = list(test)
    if test.samples != 190560 or test.books != 4 or [s.tokens for s in segments] != [150, 150, 150, 150, 2]:
        raise ModemError('expected verified 6 kbit/s fixture')
    progress_path = Path(os.environ['EA_PROGRESS_FILE'])
    stop_path = Path(os.environ['EA_STOP_FILE'])
    args.output.mkdir(mode=0o700)
    sequence = 0
    origin = None
    sink = None
    decoder = None
    blocks = cycles = frames = misses = full_misses = clipped = 0
    compute = 0.0
    pcm_hash = hashlib.sha256()

    def heartbeat(phase):
        nonlocal sequence
        sequence += 1
        value = {'sequence': sequence, 'phase': phase, 'monotonic': time.monotonic(),
                 'origin_monotonic': origin, 'blocks': blocks, 'cycles': cycles,
                 'produced_frames': frames, 'fixed_deadline_misses': misses}
        if sink is not None:
            value.update(played_frames=sink.metrics['samples'], underruns=sink.metrics['underruns'],
                         gap_seconds=sink.metrics['gap_seconds'],
                         scheduler_late_seconds=sink.metrics['scheduler_late_seconds'])
        temp = progress_path.with_suffix('.tmp')
        temp.write_text(json.dumps(value) + '\n')
        temp.replace(progress_path)

    def save(name, pcm):
        with wave.open(str(args.output / name), 'wb') as wav:
            wav.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            wav.writeframes(pcm)

    try:
        begin = time.monotonic()
        decoder = HybridDecoder(args.split, args.fallback, args.candidate)
        if decoder.output_dfp != 13 or decoder.manifest['files']['network.nb']['sha256'] != NETWORK_SHA256:
            raise ModemError('sustained trial requires the exact verified full INT16 graph')
        prepared = time.monotonic()
        wait_guard()
        heartbeat('activation')
        decoder.activate(args.library, None)
        warm_start = time.monotonic()
        decoder.decode(segments[0], 4)
        warmup = time.monotonic() - warm_start
        origin = time.monotonic()
        cpu_origin = time.process_time()
        schedule = Schedule(origin)
        heartbeat('playback')
        last_snapshot = -60.0
        with (args.output / 'blocks.jsonl').open('x') as log, \
                (args.output / 'sink.jsonl').open('x') as sink_log, \
                (args.output / 'cycles.jsonl').open('x') as cycle_log:
            def sink_event(record):
                sink_log.write(json.dumps(record) + '\n')
                sink_log.flush()
            sink = ClockedSink(pcm_hash.update, start_at=origin + .99, on_block=sink_event)
            while True:
                cycle_pcm = bytearray()
                base = frames
                timing = {}
                available = enqueued = 0.0
                class ScheduledReader:
                    samples = test.samples
                    books = 4
                    bytes = len(encoded)
                    def __iter__(self):
                        nonlocal timing
                        for segment in segments:
                            timing = schedule.start(base + segment.offset)
                            yield segment
                def consume(audio):
                    nonlocal available, enqueued
                    data = pcm_bytes(audio)
                    cycle_pcm.extend(data)
                    available = time.monotonic()
                    enqueued = sink.put(data)
                def observe(record):
                    nonlocal blocks, frames, misses, full_misses, compute
                    blocks += 1
                    frames += record['samples']
                    fixed_late = max(0.0, enqueued - timing['nominal_monotonic'] - .99)
                    misses += fixed_late > 0
                    full_misses += record['tokens'] == 150 and record['wall_seconds'] > .99
                    compute += record['wall_seconds']
                    record.update(timing, block=blocks - 1, cycle=cycles,
                                  global_frame_offset=base + record['offset'],
                                  available_monotonic=available, enqueued_monotonic=enqueued,
                                  completed_monotonic=time.monotonic(),
                                  cpu_seconds=time.process_time() - cpu_origin,
                                  fixed_deadline_lateness_seconds=fixed_late)
                    log.write(json.dumps(record) + '\n')
                    log.flush()
                    heartbeat('playback')
                result = stream(ScheduledReader(), decoder, consume, observe)
                clipped += result['clipped_samples']
                digest = hashlib.sha256(cycle_pcm).hexdigest()
                if digest != expected_pcm or result['samples'] != test.samples or clipped:
                    raise ModemError('repeated playback PCM differs from verified fixture')
                elapsed = time.monotonic() - origin
                cycle_log.write(json.dumps({'cycle': cycles, 'end_seconds': elapsed,
                                             'pcm_sha256': digest, 'clipped': result['clipped_samples']}) + '\n')
                cycle_log.flush()
                if elapsed - last_snapshot >= 60:
                    save(f'cycle-{cycles:04d}.wav', cycle_pcm)
                    last_snapshot = elapsed
                cycles += 1
                if finished(args.seconds, frames, elapsed, stop_path.exists(), getattr(args, 'validation30', False)):
                    save('last.wav', cycle_pcm)
                    break
            playout = sink.close()
            sink = None
        if playout['samples'] != frames:
            raise ModemError('sustained sink sample count mismatch')
        summary = {'origin_monotonic': origin, 'end_monotonic': time.monotonic(),
                   'wall_seconds': time.monotonic() - origin, 'cpu_seconds': time.process_time() - cpu_origin,
                   'setup_seconds': prepared - begin, 'warmup_seconds': warmup,
                   'cycles': cycles, 'blocks': blocks, 'frames': frames, 'audio_seconds': frames / 48000,
                   'full_compute_misses': full_misses, 'fixed_deadline_misses': misses,
                   'inference_seconds': compute, 'clipped': clipped, 'all_cycles_pcm_identical': True,
                   'stream_pcm_sha256': pcm_hash.hexdigest(), 'reference_pcm_sha256': expected_pcm,
                   'startup_reserve_seconds': .99, 'playout': playout,
                   'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
        summary.update(audio_verdict(playout, misses))
        (args.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        heartbeat('complete')
        return summary
    finally:
        if sink is not None:
            sink.close(abort=True)
        if decoder is not None:
            decoder.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('input', 'reference', 'output', 'split', 'fallback', 'library', 'candidate'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--input-sha256', required=True)
    parser.add_argument('--reference-sha256', required=True)
    parser.add_argument('--seconds', type=int, default=1320)
    parser.add_argument('--screen', action='store_true')
    parser.add_argument('--validation30', action='store_true')
    args = parser.parse_args()
    if args.validation30 and (args.screen or args.seconds != 1800):
        parser.error('validation30 requires exactly 1800 seconds without screening')
    lower, upper = (1800, 1800) if args.validation30 else ((60, 90) if args.screen else (600, 1320))
    if not lower <= args.seconds <= upper:
        parser.error('duration must be 600 to 1320 seconds, or 60 to 90 for explicit screening')
    with a76_worker():
        result = play(args)
        print(json.dumps(result), flush=True)
        if result['status'] != 'COMPLETE':
            raise SystemExit(2)


if __name__ == '__main__':
    main()
