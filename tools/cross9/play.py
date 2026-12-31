#!/usr/bin/env python3
"""Play the verified five-layer source rows emitted by stream.py on a bounded clock."""
import argparse
import json
import math
import os
from pathlib import Path
import select
import sys
import time

from file_sink import FileSink, PERIOD, PERIOD_NS
from music import Decoder, GROUPS, Programme, RATE, ROW_BYTES, SOURCE_PER_GROUP, STRIDE, require

CONTROLS = list(range(60000, 60019))


def records(fd, sink, timeout):
    """Read complete JSONL records. A partial line cannot block the deadline."""
    buf = bytearray()
    while True:
        deadline = time.monotonic() + timeout
        while b'\n' not in buf:
            sink.poll()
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


def run(args):
    args.out.mkdir(mode=0o700)
    started = time.monotonic()
    model = Decoder(args.model, args.threads)
    setup = time.monotonic() - started
    prog = Programme(args.edition)
    events, timings, sources = [], [], []
    sink = FileSink(args.out/'accepted.wav', args.reserve, args.slots, STRIDE, args.fast,
                    args.timeout, args.sink_cpu, args.clock_lead_ms, args.clock_library, args.standby_cpu)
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
        sink.close()
    output = sink.result
    events.extend(output['events'])

    errors = integrity_errors(final, prog, controls, roles)
    if problem:
        errors.insert(0, problem)
    protocol_complete = not errors
    expected = max(0, (prog.samples or 0) - (fence+1)*STRIDE)
    if output['played'] != expected or output['gaps']:
        errors.append('incomplete PCM coverage')
    if not output['finalized']:
        errors.append('file sink did not finalize output')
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
                  clock_driver='native-pwrite' if args.clock_library else 'userspace',
                  writer_window_periods=output.get('writer_window_periods'), standby_cpu=args.standby_cpu,
                  standby_delay_ms=output.get('standby_delay_ms'), standby_periods=output.get('standby_periods'),
                  input='paced archived releases' if args.replay_from is not None else 'checked row stream',
                  edition_complete=bool(protocol_complete), capacity_segments=args.slots,
                  peak_queued_segments=sink.ring.peak_slots, startup_reserve_s=args.reserve,
                  omitted_by_restart_frames=min(prog.samples or 0, (fence+1)*STRIDE),
                  decoder_setup_s=setup, library=model.version, decoded_segments=len(timings),
                  first_pcm_ready_s=elapsed(first_ready), first_play_s=elapsed(output['first']),
                  drained_s=elapsed(output['drained']), hold_frames=output['holds'], hold_events=output['hold_events'],
                  missing_source_frames=output['gaps'], received_music_frames=output['played'],
                  max_clock_wakeup_late_s=output['max_wakeup_ns']/1e9,
                  wakeups_over_one_period=output['late_wakeups'], period_frames=PERIOD,
                  clock_periods=output['periods'], writes_over_one_period=output['late_writes'],
                  max_clock_write_late_s=output['max_write_late_ns']/1e9,
                  max_file_write_s=output['max_write_ns']/1e9, worst_write_frame=output['worst_write_frame'],
                  clock_lead_ms=args.clock_lead_ms, clock_thread_cpu_s=output['clock_thread_cpu_s'],
                  clock_output=output['clock_output'], late_examples=output['late_examples'],
                  archive_blocks=output['archive_blocks'],
                  archive_bytes=output['archive_bytes'], max_archive_write_s=output['max_archive_write_s'],
                  max_archive_lag_s=output['max_archive_lag_s'], file_sync_s=output['sync_s'],
                  file_finalized=output['finalized'], sink_cpu=args.sink_cpu,
                  programme_pcm_gain=1., hardware_xruns=None, audio_hardware_opened=False,
                  accepted_s16le_sha256=output['digest'], controls=controls,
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
    p.add_argument('--clock-lead-ms', type=int, choices=range(PERIOD_NS // 1_000_000 + 1), default=0,
                   help='wake this many milliseconds early and wait until the original period start')
    p.add_argument('--standby-cpu', type=int, help='CPU for an optional standby native writer')
    p.add_argument('--sink-cpu', type=int, help='pin the independent file writer to this CPU')
    p.add_argument('--clock-library', type=Path, help='use the native PCM writer from this shared library')
    p.add_argument('--slots', type=int, default=24)
    p.add_argument('--reserve', type=float, default=8., help='startup seconds after first decoded PCM')
    p.add_argument('--timeout', type=float, default=180.)
    p.add_argument('--resume-after-segment', type=int, default=-1,
                   help='last accepted segment; use fresh complete segments from this same read')
    p.add_argument('--fast', action='store_true', help='unpaced render for numerical comparisons')
    a = p.parse_args()
    a.blocks = a.blocks.resolve()
    if a.standby_cpu is not None and (not a.clock_library or a.standby_cpu < 0 or a.standby_cpu == a.sink_cpu):
        p.error('a standby CPU requires the native clock and must be distinct from the primary CPU')
    if a.clock_library:
        a.clock_library = a.clock_library.resolve()
        if not a.clock_library.is_file() or a.fast:
            p.error('a native clock requires a clock library file and paced playback')
    if not (1 <= a.threads <= 8 and 1 <= a.slots <= 48 and 0 <= a.reserve <= 45 and
            1 <= a.timeout <= 600 and -1 <= a.resume_after_segment < 1819 and
            not (a.fast and (a.replay_from is not None or a.clock_lead_ms))):
        p.error('invalid queue, clock or worker settings')
    return run(a)


if __name__ == '__main__':
    raise SystemExit(main())
