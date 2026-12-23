"""Foreground opt-in A7Z playback with a fixed cap and independently bounded lease."""

import argparse
import ctypes
import hashlib
import importlib.util
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path


CAP = 1014000
TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent


def load_config(path):
    raw = path.read_bytes()
    if len(raw) > 16384:
        raise ValueError('oversized playback configuration')
    config = json.loads(raw)
    required = {'mode', 'input', 'input_sha256', 'split', 'fallback', 'library', 'candidate'}
    optional = {'reference', 'reference_sha256', 'seconds', 'alsa_device', 'software_alsa_test', 'gain', 'capture_wav', 'buffered', 'engine'}
    if not isinstance(config, dict) or not required <= config.keys() or config.keys() - required - optional:
        raise ValueError('invalid playback configuration fields')
    if config['mode'] not in ('validation30', 'playback'):
        raise ValueError('unknown playback mode')
    if config.get('engine', 'reference') not in ('reference', 'native'):
        raise ValueError('unknown playback engine')
    validation = config['mode'] == 'validation30'
    seconds = config.get('seconds', 1800)
    if type(seconds) is not int or (seconds != 1800 if validation else not 1 <= seconds <= 1800):
        raise ValueError('invalid bounded playback duration')
    if validation and (not {'reference', 'reference_sha256'} <= config.keys() or 'alsa_device' in config):
        raise ValueError('validation30 requires verified PCM and a silent clocked sink')
    if type(config.get('software_alsa_test', False)) is not bool:
        raise ValueError('invalid ALSA test switch')
    if type(config.get('capture_wav', False)) is not bool:
        raise ValueError('invalid WAV capture switch')
    if type(config.get('buffered', False)) is not bool or validation and config.get('buffered'):
        raise ValueError('buffered must be a boolean and is available only for normal playback')
    gain = config.get('gain', .1)
    if type(gain) not in (int, float) or not 0 < gain <= .25:
        raise ValueError('ALSA software gain must be positive and at most one quarter')
    device = config.get('alsa_device')
    if device is not None:
        import re
        if not isinstance(device, str) or not (re.fullmatch(r'hw:[A-Za-z0-9_]+,[0-9]+', device)
                                              or device == 'null' and config.get('software_alsa_test')):
            raise ValueError('select an explicit hardware PCM or labelled null test')
    config = dict(config, seconds=seconds, gain=gain)
    for key in ('input', 'split', 'fallback', 'library', 'candidate', 'reference'):
        if key in config:
            value = Path(config[key])
            config[key] = str((path.parent / value).resolve())
            if not Path(config[key]).exists():
                raise ValueError('missing configured ' + key)
    for key in ('input', 'reference'):
        if key not in config:
            continue
        digest = hashlib.sha256()
        size = 0
        with Path(config[key]).open('rb') as source:
            while part := source.read(1024 * 1024):
                size += len(part)
                if size > 100_000_000:
                    raise ValueError('playback input exceeds size bound')
                digest.update(part)
        if digest.hexdigest() != config.get(key + '_sha256'):
            raise ValueError('configured ' + key + ' hash differs')
    return config


def worker_command(config, output):
    if config.get('engine') == 'native':
        return [str(REPO / 'bin' / 'encodaurex-play'), str(output / 'native.json'), str(output / 'evidence')]
    validation = config['mode'] == 'validation30'
    command = [sys.executable, '-B', '-m', 'encodaurex.sustained' if validation else 'encodaurex.live']
    for key in ('input', 'input_sha256', 'split', 'fallback', 'library', 'candidate'):
        command.extend(['--' + key.replace('_', '-'), config[key]])
    command.extend(['--output', str(output / 'evidence'), '--seconds', str(config['seconds'])])
    if validation:
        command.extend(['--validation30', '--reference', config['reference'],
                        '--reference-sha256', config['reference_sha256']])
    elif config.get('buffered'):
        command.append('--buffered')
    if config.get('alsa_device'):
        command.extend(['--alsa-device', config['alsa_device'], '--gain', str(config['gain'])])
        if config.get('software_alsa_test'):
            command.append('--software-alsa-test')
        if config.get('capture_wav'):
            command.append('--capture-wav')
    return command


def terminate(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def completion_verdict(guard, summary):
    degraded = (guard.get('state') == 'FAILED' and guard.get('returncode') == 2
                and summary.get('status') == 'DEGRADED' and 'end_monotonic' in summary)
    if guard.get('state') != 'COMPLETE' and not degraded:
        raise RuntimeError('guarded playback did not complete')
    state = summary.get('status', 'COMPLETE')
    if state == 'FAILED' or not summary.get('playout'):
        raise RuntimeError('playback result failed or is incomplete')
    if (summary.get('fixed_deadline_misses') or summary['playout'].get('underruns')
            or summary.get('alsa', {}).get('xruns') or summary.get('alsa', {}).get('suspends')):
        state = 'DEGRADED'
    if 'alsa' in summary and not (summary['alsa'].get('drained') and summary['alsa'].get('closed')):
        raise RuntimeError('ALSA did not drain and close')
    return state


def original_ceiling(timeout=180):
    root = Path('/sys/devices/system/cpu/cpufreq/policy6')
    observations = []
    start = time.monotonic()
    while True:
        actual = int((root / 'scaling_max_freq').read_text())
        original = int((root / 'cpuinfo_max_freq').read_text())
        observations.append([time.monotonic() - start, actual])
        if original != 2002000:
            raise RuntimeError('unreviewed original A76 ceiling')
        if actual == original:
            return observations
        if time.monotonic() - start >= timeout:
            error = RuntimeError('original unrestricted ceiling was not observed')
            error.observations = observations
            raise error
        time.sleep(2)


def verify_restored(monitor, before, result, errors):
    try:
        result['protections_after'] = monitor.protections()
        result['protections_unchanged'] = result['protections_after'] == before
        if not result['protections_unchanged']:
            errors.append('final protection mismatch')
    except BaseException as error:
        errors.append('final protection verification ' + type(error).__name__)
    try:
        result['final_max_observations'] = original_ceiling(180)
        result['original_max_readback_verified'] = True
    except BaseException as error:
        result['original_max_readback_verified'] = False
        result['final_max_observations'] = getattr(error, 'observations', [])
        errors.append('final CPU verification ' + type(error).__name__)
    try:
        result['dram_restored'] = Path('/sys/class/devfreq/a020000.dmcfreq/governor').read_text().strip() == 'performance'
        if not result['dram_restored']:
            errors.append('final DRAM mismatch')
    except BaseException as error:
        errors.append('final DRAM verification ' + type(error).__name__)
    result['cleanup_errors'] = errors
    if errors:
        result['playback_state'] = result['state']
        result['state'] = 'FAILED'


def module(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def run(config, output):
    if os.geteuid() == 0:
        raise RuntimeError('run the controller and player as the unprivileged user')
    monitor = module('npu_telemetry')
    before = monitor.protections()
    monitor.benchmark_limits(before, 80)
    original_masks = sorted(os.sched_getaffinity(0))
    if original_masks != list(range(8)):
        raise RuntimeError('controller and guard require all eight CPUs')
    output.mkdir(mode=0o700)
    if config.get('engine') == 'native':
        if not (REPO / 'bin' / 'encodaurex-play').is_file():
            raise RuntimeError('native playback worker is not installed in this release')
        with (output / 'native.json').open('x') as snapshot:
            json.dump(config, snapshot)
    lease = guard = None
    lease_records = []
    result = {'profile': 'a733-1014', 'mode': config['mode'], 'cap_khz': CAP,
              'engine': config.get('engine', 'reference'),
              'controller_mask': original_masks, 'protections_before': before,
              'state': 'PREPARING', 'started_monotonic': time.monotonic()}
    result.update(startup_reserve_seconds=1.98 if config.get('buffered') else .99,
                  queue_capacity=3 if config.get('buffered') else 2)
    validation = config['mode'] == 'validation30'
    lease_seconds = 2700
    result['lease_seconds'] = lease_seconds
    helper_stderr = (output / 'lease-stderr.txt').open('x')
    try:
        result['original_max_observations'] = original_ceiling()
        command = ['sudo', '-n', '/usr/bin/python3', '-I', '-B', str(TOOLS / 'frequency_lease.py'),
                   '--cap-khz', str(CAP), '--seconds', str(lease_seconds)]
        command.extend(['--profile', 'playback30'])
        lease = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=helper_stderr)
        data = b''
        deadline = time.monotonic() + 15
        while data.count(b'\n') < 3:
            if time.monotonic() > deadline or lease.poll() is not None:
                raise RuntimeError('frequency lease startup failed')
            if select.select([lease.stdout], [], [], .2)[0]:
                part = os.read(lease.stdout.fileno(), 4096)
                if not part:
                    raise RuntimeError('frequency lease output closed')
                data += part
        lease_records = [json.loads(line) for line in data.splitlines()]
        if (not lease_records[0].get('armed') or lease_records[1].get('cap_requested_khz') != CAP
                or lease_records[1].get('readback') != 'sunxi_actmon'):
            raise RuntimeError('fixed profile was not applied')
        owner = lease_records[2]['owner_pid']
        deadline = lease_records[2]['deadline_monotonic']
        result['lease'] = lease_records
        timeout = config['seconds'] + 30
        command = [sys.executable, '-B', str(TOOLS / 'guard_npu.py'), '--profile', 'a733-benchmark80',
                   '--require-dram-demand', '--max-a76-khz', str(CAP), '--start', '59',
                   '--cooldown', '300', '--timeout', str(timeout), '--lease-pid', str(owner),
                   '--lease-deadline', str(deadline), '--output', str(output / 'guard')]
        command += ['--validation30'] if validation else ['--playback-seconds', str(config['seconds'])]
        command += ['--', *worker_command(config, output)]
        with (output / 'guard-stdout.jsonl').open('x') as out, (output / 'guard-stderr.txt').open('x') as err:
            guard = subprocess.Popen(command, cwd=REPO, stdout=out, stderr=err)
            next_report = 0.0
            while guard.poll() is None:
                if lease.poll() is not None:
                    raise RuntimeError('frequency lease ended before guard')
                now = time.monotonic()
                if now >= deadline - 20:
                    raise RuntimeError('bounded lease teardown margin exhausted')
                if now >= next_report:
                    next_report = now + 30
                    progress = output / 'guard/progress.json'
                    value = json.loads(progress.read_text()) if progress.exists() else {}
                    temps = {p.parent.name: int(p.read_text()) for p in
                             Path('/sys/class/thermal').glob('thermal_zone*/temp')}
                    print(json.dumps({'progress': True, 'monotonic': now,
                                      'worker': value, 'thermal_mC': temps}), flush=True)
                time.sleep(.2)
        guard_result = json.loads((output / 'guard/result.json').read_text())
        result.update(guard_state=guard_result['state'], reason=guard_result.get('reason'),
                      guard_returncode=guard.returncode,
                      thermal_equilibrium=bool(guard_result.get('thermal_bins')
                                               and guard_result['thermal_bins'][-1].get('equilibrium')))
        summary = json.loads((output / 'evidence/summary.json').read_text())
        result['state'] = completion_verdict(guard_result, summary)
    except BaseException as error:
        result.update(state='FAILED', error=str(error))
        raise
    finally:
        terminate(guard)
        errors = []
        if lease is not None and lease.poll() is None and len(lease_records) >= 3:
            try:
                cooling = []
                until = min(time.monotonic() + 300, lease_records[2]['deadline_monotonic'] - 30)
                count = 0
                while time.monotonic() < until and count < 3:
                    values = {p.parent.name: int(p.read_text()) for p in
                              Path('/sys/class/thermal').glob('thermal_zone*/temp')}
                    if len(values) != 8 or any(not 0 < x < 120000 for x in values.values()):
                        raise RuntimeError('invalid passive cooldown sensors')
                    cooling.append([time.monotonic(), max(values.values())])
                    count = count + 1 if max(values.values()) <= 59000 else 0
                    if count < 3:
                        time.sleep(2)
                result['passive_cooldown'] = cooling
            except BaseException as error:
                errors.append('passive cooldown ' + type(error).__name__)
        if lease is not None:
            try:
                lease.stdin.close()
                lease.stdin = None
                tail, _ = lease.communicate(timeout=10)
                lease_records += [json.loads(line) for line in tail.splitlines()]
                result['lease'] = lease_records
                result['rollback_verified'] = lease.returncode == 0 and any(x.get('rollback') for x in lease_records)
                if not result['rollback_verified']:
                    errors.append('lease rollback unverified')
            except BaseException as error:
                terminate(lease)
                errors.append('lease close ' + type(error).__name__)
        helper_stderr.close()
        verify_restored(monitor, before, result, errors)
        result['end_monotonic'] = time.monotonic()
        (output / 'profile.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({'profile_result': {k: v for k, v in result.items()
                         if k not in ('protections_before', 'protections_after')}}), flush=True)
        if errors:
            raise RuntimeError('profile teardown requires review')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    config = load_config(args.config.resolve())
    if args.output.exists():
        parser.error('output directory already exists')
    if args.dry_run:
        print(json.dumps({'dry_run': True, 'board_contact': False, 'mode': config['mode'],
                          'cap_khz': CAP, 'seconds': config['seconds'],
                          'lease_seconds': 2700,
                          'startup_reserve_seconds': 1.98 if config.get('buffered') else .99,
                          'queue_capacity': 3 if config.get('buffered') else 2,
                          'worker_command': worker_command(config, args.output.resolve())}))
        return
    parent = os.getppid()
    if ctypes.CDLL(None, use_errno=True).prctl(1, int(signal.SIGTERM), 0, 0, 0) != 0 or os.getppid() != parent:
        raise RuntimeError('controller parent lifetime binding failed')
    def interrupted(signum, frame):
        raise InterruptedError('playback controller interrupted')
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, interrupted)
    result = run(config, args.output.resolve())
    if result['state'] != 'COMPLETE':
        raise SystemExit(2)


if __name__ == '__main__':
    main()
