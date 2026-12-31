"""Play a saved Cross9 side through a guarded, tape-speed file sink on Cubie A7Z."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from file_sink import clock_deadlines_met


def observe():
    for side in ('p', 'c'):
        if Path(f'/proc/asound/V3/pcm0{side}/sub0/status').read_text().strip() != 'closed':
            raise RuntimeError('an audio endpoint is in use')
    sensors = {(zone/'type').read_text().strip(): int((zone/'temp').read_text())
               for zone in Path('/sys/class/thermal').glob('thermal_zone*')}
    if len(sensors) != 8 or min(sensors.values()) <= 0 or max(sensors.values()) >= 80000:
        raise RuntimeError('thermal guard refused the measurement')
    return max(sensors.values()), sensors['skin_zone']


def stop(children):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for child in children:
            try:
                os.killpg(child.pid, sig)
            except ProcessLookupError:
                pass
        if sig == signal.SIGTERM:
            time.sleep(.25)
    for child in children:
        child.wait()


def interrupted(signum, frame):
    raise InterruptedError(f'replay supervisor received signal {signum}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('wav', type=Path)
    p.add_argument('out', type=Path, help='new evidence directory')
    p.add_argument('--edition', required=True, type=int)
    p.add_argument('--model', required=True, type=Path)
    p.add_argument('--clock-library', type=Path,
                   default=Path(__file__).resolve().with_name('libencodaurex-cross9-clock.so'))
    p.add_argument('--start-frame', default=0, type=int)
    p.add_argument('--stop-frame', type=int)
    args = p.parse_args()
    if Path('/proc/device-tree/model').read_bytes().rstrip(b'\0') != b'Radxa Cubie A7Z':
        p.error('this supervisor requires the qualified Cubie A7Z')
    if not args.wav.is_file() or not args.model.is_dir():
        p.error('expected an archived WAV and a prepared model directory')
    if not args.clock_library.is_file():
        p.error('the Cubie profile requires the built Cross9 native clock library')
    if not set(range(8)).issubset(os.sched_getaffinity(0)):
        p.error('the file replay profile requires all eight CPUs')
    if args.start_frame < 0 or (args.stop_frame is not None and args.stop_frame <= args.start_frame):
        p.error('invalid archive interval')
    os.umask(0o077)
    args.out.mkdir(mode=0o700)
    base = Path(__file__).resolve().parent
    groups = args.out/'groups'
    common = ['--edition', str(args.edition)]
    rx = ['taskset', '-c', '0-4,6,7', sys.executable, str(base/'stream.py'), str(args.wav), str(groups),
          *common, '--workers', '6', '--coordinator-cpu', '7', '--share-coordinator',
          '--paced', '--start-frame', str(args.start_frame)]
    if args.stop_frame is not None:
        rx += ['--stop-frame', str(args.stop_frame)]
    music = ['taskset', '-c', '6,7', sys.executable, str(base/'play.py'), *common, '--blocks', str(groups),
             '--out', str(args.out/'pcm'), '--model', str(args.model), '--threads', '2',
             '--sink-cpu', '5', '--clock-lead-ms', '1', '--standby-cpu', '4',
             '--clock-library', str(args.clock_library), '--slots', '40', '--reserve', '24']
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
    children = []
    samples = peak = skin = 0
    max_gap = 0.
    start = previous = time.monotonic()
    problem = deadlines = None
    continuous = False
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        peak, skin = observe()
        if peak > 59000:
            raise RuntimeError('board exceeds start temperature')
        with (args.out/'receiver.log').open('x') as rxlog, (args.out/'player.log').open('x') as playlog:
            recv = subprocess.Popen(rx, env=env, stdout=subprocess.PIPE, stderr=rxlog, start_new_session=True)
            children.append(recv)
            try:
                player = subprocess.Popen(music, env=env, stdin=recv.stdout, stdout=playlog,
                                          stderr=subprocess.STDOUT, start_new_session=True)
                children.append(player)
            finally:
                recv.stdout.close()
            while True:
                hot, case = observe()
                now = time.monotonic()
                samples += 1
                peak, skin = max(peak, hot), max(skin, case)
                max_gap = max(max_gap, now-previous)
                if max_gap > 2 or now-start > 2000:
                    raise RuntimeError('guard sampling or replay exceeded the time limit')
                previous = now
                exits = [child.poll() for child in children]
                if exits[0] not in (None, 0, 2) or exits[1] not in (None, 0, 3):
                    raise RuntimeError(f'unexpected process exits {exits}')
                if None not in exits:
                    break
                time.sleep(.3)
            play = json.loads((args.out/'pcm'/'receipt.json').read_text())
            deadlines = clock_deadlines_met(play)
            continuous = (exits == [0, 0] and play['outcome'] == 'COMPLETE' and
                          play['hold_frames'] == play['missing_source_frames'] == 0 and deadlines is True)
    except (OSError, RuntimeError, KeyError, ValueError, KeyboardInterrupt) as error:
        problem = str(error) or type(error).__name__
    finally:
        if children and (problem or any(child.poll() is None for child in children)):
            stop(children)
        result = dict(reason=problem, exits=[c.returncode for c in children], peak_mc=peak,
                      skin_peak_mc=skin, wall_s=time.monotonic()-start, pcm_closed_samples=samples,
                      max_sampler_gap_s=max_gap, file_clock_deadlines_met=deadlines,
                      continuous_at_tape_speed=continuous)
        (args.out/'guard.json').write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result), flush=True)
    if problem:
        return 1
    if result['exits'] != [0, 0]:
        return 3
    return 0 if continuous else 4


if __name__ == '__main__':
    sys.exit(main())
