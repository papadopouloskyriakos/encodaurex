"""Read-only Linux idle telemetry with process names and no command lines."""

import argparse
import json
import os
import statistics
import time
from pathlib import Path


def read(path):
    try:
        return Path(path).read_text().strip()
    except (OSError, UnicodeError):
        return None


def fields(root, names):
    return {name: value for name in names if (value := read(root / name)) is not None}


def thermal():
    result = {}
    for path in sorted(Path('/sys/class/thermal').glob('thermal_zone*')):
        value = int((path / 'temp').read_text())
        if not 0 < value < 120000:
            raise RuntimeError('invalid thermal sensor')
        result[path.name + '/' + (path / 'type').read_text().strip()] = value
    if len(result) != 8:
        raise RuntimeError('expected eight thermal zones')
    return result


def policies():
    return {path.name: fields(path, ['affected_cpus', 'scaling_driver', 'scaling_governor',
            'scaling_available_governors', 'scaling_available_frequencies', 'scaling_min_freq',
            'scaling_max_freq', 'scaling_cur_freq', 'cpuinfo_min_freq', 'cpuinfo_max_freq',
            'stats/time_in_state']) for path in sorted(Path('/sys/devices/system/cpu/cpufreq').glob('policy*'))}


def idle():
    result = {}
    for cpu in sorted(Path('/sys/devices/system/cpu').glob('cpu[0-9]*')):
        result[cpu.name] = {p.name: fields(p, ['name', 'desc', 'latency', 'residency', 'disable', 'time', 'usage'])
                           for p in sorted((cpu / 'cpuidle').glob('state*'))}
    return result


def devices():
    result = {}
    for path in sorted(Path('/sys/class/devfreq').glob('*')):
        result[path.name] = fields(path, ['name', 'governor', 'available_governors', 'available_frequencies',
                                         'cur_freq', 'min_freq', 'max_freq', 'trans_stat'])
        result[path.name]['power'] = fields(path / 'device/power', ['control', 'runtime_status',
                                         'runtime_active_time', 'runtime_suspended_time', 'autosuspend_delay_ms'])
    return result


def interrupts():
    data = read('/proc/interrupts') or ''
    result = {}
    for line in data.splitlines()[1:]:
        words = line.split()
        count = []
        for word in words[1:]:
            if not word.isdecimal():
                break
            count.append(int(word))
        if count:
            result[words[-1]] = result.get(words[-1], 0) + sum(count)
    return result


def processes():
    result = {}
    for path in Path('/proc').glob('[0-9]*'):
        try:
            stat = (path / 'stat').read_text()
            end = stat.rindex(')')
            values = stat[end + 2:].split()
            status = (path / 'status').read_text().splitlines()
            switches = sum(int(s.split()[1]) for s in status if s.startswith(('voluntary_ctxt_switches:', 'nonvoluntary_ctxt_switches:')))
            result[int(path.name)] = {'name': stat[stat.index('(') + 1:end], 'state': values[0],
                                     'ticks': int(values[11]) + int(values[12]), 'start': int(values[19]),
                                     'switches': switches}
        except (OSError, ValueError, IndexError):
            continue
    return result


def counters():
    stat = {}
    for line in Path('/proc/stat').read_text().splitlines():
        words = line.split()
        if words[0].startswith('cpu'):
            stat[words[0]] = list(map(int, words[1:9]))
    return {'cpu': stat, 'processes': processes(), 'irq': interrupts(), 'idle': idle(),
            'policies': policies(), 'devices': devices(),
            'pressure': {name: read('/proc/pressure/' + name) for name in ('cpu', 'io', 'memory')}}


def inventory():
    zones = {}
    for path in sorted(Path('/sys/class/thermal').glob('thermal_zone*')):
        zone = fields(path, ['type', 'mode', 'policy', 'sustainable_power'])
        zone['trips'] = {p.name: read(p) for p in sorted(path.glob('trip_point_*'))}
        zone['cooling'] = {p.name: p.resolve().name for p in path.glob('cdev[0-9]*') if p.is_symlink()}
        zones[path.name] = zone
    cooling = {p.name: fields(p, ['type', 'cur_state', 'max_state'])
               for p in sorted(Path('/sys/class/thermal').glob('cooling_device*'))}
    hwmon = {}
    for path in Path('/sys/class/hwmon').glob('hwmon*'):
        hwmon[path.name] = {'name': read(path / 'name')}
        for pattern in ('fan*_input', 'pwm[0-9]', 'power*_input', 'power*_average', 'in*_input', 'curr*_input'):
            for value in path.glob(pattern):
                hwmon[path.name][value.name] = read(value)
    return {'kernel': os.uname().release, 'architecture': os.uname().machine,
            'model': (read('/sys/firmware/devicetree/base/model') or '').rstrip('\0'),
            'uptime_seconds': float(Path('/proc/uptime').read_text().split()[0]),
            'thermal': thermal(), 'zones': zones, 'cooling': cooling, 'hwmon': hwmon,
            'policies': policies(), 'idle': idle(), 'devices': devices(),
            'idle_driver': read('/sys/devices/system/cpu/cpuidle/current_driver'),
            'idle_governor': read('/sys/devices/system/cpu/cpuidle/current_governor_ro'),
            'display': {p.parent.name: read(p) for p in Path('/sys/class/drm').glob('card*-*/status')},
            'power_supply': {p.name: fields(p, ['type', 'online', 'voltage_now', 'current_now', 'power_now'])
                             for p in Path('/sys/class/power_supply').glob('*')},
            'irq': interrupts(), 'load': os.getloadavg()}


def delta(first, last, elapsed, ticks):
    cpu = {}
    for name in first['cpu'].keys() & last['cpu'].keys():
        values = [b - a for a, b in zip(first['cpu'][name], last['cpu'][name])]
        total = sum(values)
        cpu[name] = {'busy_percent': 100 * (total - values[3] - values[4]) / total if total else 0,
                     'iowait_percent': 100 * values[4] / total if total else 0}
    top = []
    for pid in first['processes'].keys() & last['processes'].keys():
        a, b = first['processes'][pid], last['processes'][pid]
        if a['start'] == b['start']:
            top.append({'name': b['name'], 'cpu_seconds': (b['ticks'] - a['ticks']) / ticks,
                        'context_switches': b['switches'] - a['switches'], 'state': b['state']})
    irq = {k: last['irq'][k] - v for k, v in first['irq'].items() if k in last['irq']}
    residence = {}
    for name, states in first['idle'].items():
        residence[name] = {}
        for state, values in states.items():
            end = last['idle'][name][state]
            residence[name][state] = {'name': values['name'], 'time_us': int(end['time']) - int(values['time']),
                                      'entries': int(end['usage']) - int(values['usage'])}
    return {'elapsed_seconds': elapsed, 'cpu': cpu,
            'top_cpu': sorted(top, key=lambda x: x['cpu_seconds'], reverse=True)[:12],
            'top_switches': sorted(top, key=lambda x: x['context_switches'], reverse=True)[:12],
            'irq': dict(sorted(irq.items(), key=lambda x: x[1], reverse=True)[:12]),
            'npu_irq_delta': irq.get('vipcore_0'), 'idle_residency': residence,
            'zombie_processes': sum(x['state'] == 'Z' for x in last['processes'].values())}


def window(seconds=120, interval=5, progress=None):
    start = time.monotonic()
    first = counters()
    samples = []
    while True:
        now = time.monotonic()
        sample = {'seconds': now - start, 'monotonic': now, 'thermal_mC': thermal(),
                  'load': os.getloadavg(), 'cpu_khz': {p.name: int((p / 'scaling_cur_freq').read_text())
                  for p in Path('/sys/devices/system/cpu/cpufreq').glob('policy*')},
                  'devfreq_hz': {p.name: int((p / 'cur_freq').read_text())
                  for p in Path('/sys/class/devfreq').glob('*')},
                  'fan_pwm': {p.name: read(p / 'pwm1') for p in Path('/sys/class/hwmon').glob('hwmon*')
                              if read(p / 'name') in ('pwmfan', 'pwm-fan')}}
        samples.append(sample)
        if progress is not None:
            progress(sample)
        if now - start >= seconds:
            break
        time.sleep(min(interval, seconds - (now - start)))
    last = counters()
    result = delta(first, last, time.monotonic() - start, os.sysconf('SC_CLK_TCK'))
    result.update(samples=samples, first=first, last=last,
                  temperatures={key: {'median_mC': statistics.median(x['thermal_mC'][key] for x in samples),
                               'peak_mC': max(x['thermal_mC'][key] for x in samples),
                               'final_mC': samples[-1]['thermal_mC'][key]} for key in samples[0]['thermal_mC']})
    for item in (first, last):
        del item['processes']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=120)
    parser.add_argument('--inventory', action='store_true')
    args = parser.parse_args()
    if not 10 <= args.seconds <= 600:
        parser.error('seconds must be between 10 and 600')
    print(json.dumps(inventory() if args.inventory else window(args.seconds)))


if __name__ == '__main__':
    main()
