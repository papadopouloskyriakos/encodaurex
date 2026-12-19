"""Bounded normal ECDC file playback through a clocked sink and optional ALSA."""

import argparse
import hashlib
import json
import os
import resource
import sys
import time
import wave
from contextlib import ExitStack, nullcontext
from pathlib import Path

from .alsa import AlsaPcm, attenuate
from .inference import Decoder, Reader, pcm_bytes, stream
from .modem import ModemError, _output
from .playback import ClockedSink, audio_verdict
from .sustained import NETWORK_SHA256, Schedule, a76_worker


def inspect_input(path, expected, seconds):
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if size > 100_000_000:
                raise ModemError('ECDC file exceeds playback bound')
            digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ModemError('ECDC input hash mismatch')
        source.seek(0)
        reader = Reader(source)
        if reader.samples > seconds * 48000:
            raise ModemError('ECDC duration exceeds bounded playback window')
        for _ in reader:
            pass
        return reader.samples, reader.books


def play(args):
    samples, books = inspect_input(args.input, args.input_sha256, args.seconds)
    args.output.mkdir(mode=0o700)
    decoder = sink = device = None
    sequence = blocks = frames = misses = 0
    origin = None
    progress = os.environ.get('EA_PROGRESS_FILE')
    digest = hashlib.sha256()
    device_digest = hashlib.sha256()
    reserve, capacity = (1.98, 3) if getattr(args, 'buffered', False) else (.99, 2)
    def heartbeat(phase):
        nonlocal sequence
        sequence += 1
        record = {'sequence': sequence, 'phase': phase, 'monotonic': time.monotonic(),
                  'origin_monotonic': origin, 'blocks': blocks, 'produced_frames': frames,
                  'fixed_deadline_misses': misses, 'startup_reserve_seconds': reserve,
                  'queue_capacity': capacity}
        if sink is not None:
            record.update(played_frames=sink.metrics['samples'], underruns=sink.metrics['underruns'],
                          gap_seconds=sink.metrics['gap_seconds'])
        if progress:
            target = Path(progress)
            temp = target.with_suffix('.tmp')
            temp.write_text(json.dumps(record) + '\n')
            temp.replace(target)
    begin = time.monotonic()
    try:
        if args.backend == 'hybrid':
            from .hybrid import HybridDecoder, wait_guard
            decoder = HybridDecoder(args.split, args.fallback, args.candidate)
            if decoder.output_dfp != 13 or decoder.manifest['files']['network.nb']['sha256'] != NETWORK_SHA256:
                raise ModemError('profile requires the verified full INT16 DFP13 graph')
            prepared = time.monotonic()
            wait_guard()
        else:
            decoder = Decoder(args.fallback)
            prepared = time.monotonic()
        heartbeat('activation')
        if args.alsa_device:
            device = AlsaPcm(args.alsa_device, args.software_alsa_test)
        if args.backend == 'hybrid':
            decoder.activate(args.library, None)
        with args.input.open('rb') as source:
            first = next(iter(Reader(source)))
        warm_begin = time.monotonic()
        decoder.decode(first, books)
        warmup = time.monotonic() - warm_begin
        origin = time.monotonic()
        cpu_origin = time.process_time()
        schedule = Schedule(origin)
        heartbeat('playback')
        with (args.output / 'blocks.jsonl').open('x') as log, \
                (args.output / 'sink.jsonl').open('x') as sink_log, \
                ExitStack() as storage:
            wav = None
            capture = not args.alsa_device or getattr(args, 'capture_wav', False)
            if capture:
                output = storage.enter_context(_output(args.output / 'playback.wav'))
                wav = storage.enter_context(wave.open(output, 'wb'))
                wav.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            def write(data):
                digest.update(data)
                if wav is not None:
                    wav.writeframesraw(data)
                if device is not None:
                    quiet = attenuate(data, args.gain)
                    device.write(quiet)
                    device_digest.update(quiet)
            def sink_event(record):
                sink_log.write(json.dumps(record) + '\n')
                sink_log.flush()
            sink = ClockedSink(write, capacity=capacity, start_at=origin + reserve, on_block=sink_event)
            timing = {}
            previous_observer = {}
            available = enqueued = 0.0
            with args.input.open('rb') as source:
                reader = Reader(source)
                class Scheduled:
                    samples = reader.samples
                    books = reader.books
                    bytes = args.input.stat().st_size
                    def __iter__(self):
                        nonlocal timing
                        for segment in reader:
                            timing = schedule.start(segment.offset)
                            timing.update(previous_observer)
                            yield segment
                def consume(audio):
                    nonlocal available, enqueued
                    data = pcm_bytes(audio)
                    available = time.monotonic()
                    enqueued = sink.put(data)
                def observe(record):
                    nonlocal blocks, frames, misses, previous_observer
                    late = max(0.0, enqueued - timing['nominal_monotonic'] - reserve)
                    misses += late > 0
                    record.update(timing, block=blocks, global_frame_offset=record['offset'],
                                  cycle=0, available_monotonic=available, enqueued_monotonic=enqueued,
                                  completed_monotonic=time.monotonic(),
                                  cpu_seconds=time.process_time() - cpu_origin,
                                  fixed_deadline_lateness_seconds=late)
                    blocks += 1
                    frames += record['samples']
                    log_start = time.monotonic()
                    log.write(json.dumps(record) + '\n')
                    log.flush()
                    log_end = time.monotonic()
                    heartbeat('playback')
                    heartbeat_end = time.monotonic()
                    previous_observer = {'previous_log_seconds': log_end - log_start,
                                         'previous_heartbeat_seconds': heartbeat_end - log_end,
                                         'previous_observer_end_monotonic': heartbeat_end}
                decoded = stream(Scheduled(), decoder, consume, observe)
            playout = sink.close()
            sink = None
            if frames != samples or playout['samples'] != samples:
                raise ModemError('normal playback sample count differs')
            if device is not None:
                device.close()
        result = dict(decoded, origin_monotonic=origin, end_monotonic=time.monotonic(),
                      wall_seconds=time.monotonic() - origin, cpu_seconds=time.process_time() - cpu_origin,
                      setup_seconds=prepared - begin, warmup_seconds=warmup, frames=frames, blocks=blocks,
                      audio_seconds=frames / 48000, fixed_deadline_misses=misses,
                      startup_reserve_seconds=reserve, queue_capacity=capacity,
                      stream_pcm_sha256=digest.hexdigest(),
                      playout=playout, captured_wav=capture, status='COMPLETE',
                      peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if device is not None:
            result['alsa'] = dict(device.metrics, gain=args.gain, submitted_pcm_sha256=device_digest.hexdigest())
        result.update(audio_verdict(playout, misses, device.metrics if device else None))
        if args.backend == 'hybrid':
            result['hardware'] = dict(decoder.network.settings)
        (args.output / 'summary.json').write_text(json.dumps(result, indent=2) + '\n')
        heartbeat('complete')
        return result
    except BaseException as error:
        failed = {'status': 'FAILED', 'error': str(error), 'blocks': blocks, 'frames': frames,
                  'fixed_deadline_misses': misses, 'stream_pcm_sha256': digest.hexdigest()}
        if device is not None:
            failed['alsa'] = device.metrics
        elif hasattr(error, 'alsa_metrics'):
            failed['alsa'] = error.alsa_metrics
        (args.output / 'summary.json').write_text(json.dumps(failed, indent=2) + '\n')
        raise
    finally:
        try:
            if sink is not None:
                sink.close(abort=True)
        finally:
            try:
                if device is not None:
                    try:
                        device.close(abort=True)
                    finally:
                        (args.output / 'alsa.json').write_text(json.dumps(device.metrics, indent=2) + '\n')
            finally:
                if decoder is not None and args.backend == 'hybrid':
                    decoder.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('input', 'output', 'fallback'):
        parser.add_argument('--' + key, type=Path, required=True)
    for key in ('split', 'library', 'candidate'):
        parser.add_argument('--' + key, type=Path)
    parser.add_argument('--input-sha256', required=True)
    parser.add_argument('--seconds', type=int, default=1800)
    parser.add_argument('--backend', choices=('hybrid', 'cpu'), default='hybrid')
    parser.add_argument('--alsa-device')
    parser.add_argument('--software-alsa-test', action='store_true')
    parser.add_argument('--gain', type=float, default=.1)
    parser.add_argument('--capture-wav', action='store_true')
    parser.add_argument('--buffered', action='store_true',
                        help='use a fixed 1.98 second startup reserve and three queue slots')
    args = parser.parse_args(argv)
    if not 1 <= args.seconds <= 1800 or not 0 < args.gain <= .25:
        parser.error('require 1 to 1800 seconds and a positive gain at most one quarter')
    if args.backend == 'hybrid' and not all((args.split, args.library, args.candidate)):
        parser.error('hybrid playback requires split, library and candidate')
    if args.backend == 'cpu' and args.alsa_device and not (args.alsa_device == 'null' and args.software_alsa_test):
        parser.error('CPU control permits only silent or labelled software output')
    with a76_worker() if args.backend == 'hybrid' else nullcontext():
        result = play(args)
        print(json.dumps(result), flush=True)
        if result['status'] != 'COMPLETE':
            raise SystemExit(2)


if __name__ == '__main__':
    main()
