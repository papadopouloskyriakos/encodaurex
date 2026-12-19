"""Read-only A733 protection checks and sampled worker telemetry."""

import os
from pathlib import Path


ZONE_TYPES = {'cpul_thermal_zone', 'ddr_thermal_zone', 'npu_thermal_zone',
              'cpub_thermal_zone', 'gpu_thermal_zone', 'cpul_idle_zone',
              'cpub_idle_zone', 'skin_zone'}


def protections(root=Path('/sys/class/thermal')):
    result = {}
    for path in sorted(root.glob('thermal_zone*')):
        fields = {name: (path / name).read_text().strip() for name in ('type', 'mode', 'policy')}
        fields['trips'] = {p.name: p.read_text().strip() for p in sorted(path.glob('trip_point_*'))}
        fields['cooling'] = {}
        for link in sorted(path.glob('cdev[0-9]*')):
            if not link.is_symlink():
                continue
            device = link.resolve()
            fields['cooling'][link.name] = {
                'device': device.name,
                'type': (device / 'type').read_text().strip(),
                'max_state': (device / 'max_state').read_text().strip(),
                'trip': (path / (link.name + '_trip_point')).read_text().strip(),
                'weight': (path / (link.name + '_weight')).read_text().strip()}
        result[path.name + '/' + fields['type']] = fields
    return result


def benchmark_limits(config, stop):
    if len(config) != 8 or {x['type'] for x in config.values()} != ZONE_TYPES:
        raise RuntimeError('unexpected A733 thermal zones')
    limits = {}
    for key, zone in config.items():
        if zone['mode'] != 'enabled' or zone['policy'] != 'power_allocator':
            raise RuntimeError('kernel thermal protection is not the reviewed policy')
        trips = zone['trips']
        by_type = {}
        for name, kind in trips.items():
            if name.endswith('_type'):
                value = int(trips[name[:-4] + 'temp']) / 1000
                by_type.setdefault(kind, []).append(value)
        kind = zone['type']
        if kind == 'skin_zone':
            if by_type.get('critical') != [50.0]:
                raise RuntimeError('unexpected skin critical protection')
            limits[key] = min(stop, 45.0)
        elif kind.endswith('_idle_zone'):
            expected = [70.0, 90.0] if kind == 'cpul_idle_zone' else [90.0, 100.0]
            if by_type.get('passive') != expected or not zone['cooling']:
                raise RuntimeError('unexpected CPU idle protection')
            limits[key] = stop
        else:
            if by_type.get('critical') != [110.0]:
                raise RuntimeError('unexpected physical critical protection')
            if kind in ('cpul_thermal_zone', 'cpub_thermal_zone'):
                if by_type.get('passive') != [60.0] or not zone['cooling']:
                    raise RuntimeError('unexpected CPU thermal protection')
            limits[key] = stop
    return limits


def check_limits(values, limits):
    if values.keys() != limits.keys():
        raise RuntimeError('thermal sensor set changed')
    for key, value in values.items():
        if not 0 < value < 120:
            raise RuntimeError('invalid thermal sensor')
        if value >= limits[key]:
            raise RuntimeError('thermal cutoff at ' + key)


def worker_stat(text):
    fields = text[text.rindex(')') + 2:].split()
    return {'last_cpu': int(fields[36]), 'cpu_ticks': int(fields[11]) + int(fields[12]),
            'start_ticks': int(fields[19])}


def check_cpu_cap(current, baseline, cap):
    for name in ('policy0', 'policy6'):
        now, before = current['policies'][name], baseline['policies'][name]
        for field in ('affected_cpus', 'scaling_governor', 'scaling_min_freq'):
            if now[field] != before[field]:
                raise RuntimeError('CPU policy invariant changed')
    big = current['policies']['policy6']
    if big['affected_cpus'] != '6 7':
        raise RuntimeError('wrong capped CPU set')
    minimum = int(big['scaling_min_freq'])
    if not minimum <= int(big['scaling_max_freq']) <= cap:
        raise RuntimeError('A76 maximum cap lost')
    if not minimum <= int(big['scaling_cur_freq']) <= cap:
        raise RuntimeError('A76 frequency exceeds cap')
    if 'cpuinfo_cur_freq' in big and not minimum <= int(big['cpuinfo_cur_freq']) <= cap:
        raise RuntimeError('A76 hardware frequency exceeds cap')


def optional_current_frequency(path):
    try:
        return {'cpuinfo_cur_freq': path.read_text().strip()}
    except FileNotFoundError:
        return {'cpuinfo_cur_freq_access': 'not exposed'}
    except PermissionError:
        return {'cpuinfo_cur_freq_access': 'not readable by unprivileged monitor'}


def telemetry(pid=None):
    result = {'policies': {}, 'devices': {}, 'tick_hz': os.sysconf('SC_CLK_TCK')}
    for path in sorted(Path('/sys/devices/system/cpu/cpufreq').glob('policy*')):
        result['policies'][path.name] = {
            name: (path / name).read_text().strip() for name in
            ('affected_cpus', 'scaling_governor', 'scaling_cur_freq', 'scaling_min_freq',
             'scaling_max_freq', 'stats/time_in_state')}
        result['policies'][path.name].update(optional_current_frequency(path / 'cpuinfo_cur_freq'))
    if set(result['policies']) != {'policy0', 'policy6'}:
        raise RuntimeError('expected both CPU frequency policies')
    for path in sorted(Path('/sys/class/devfreq').glob('*')):
        result['devices'][path.name] = {
            name: (path / name).read_text().strip() for name in ('governor', 'cur_freq', 'trans_stat')}
    if 'a020000.dmcfreq' not in result['devices']:
        raise RuntimeError('DRAM telemetry unavailable')
    result['cooling'] = {
        p.name: {'type': (p / 'type').read_text().strip(),
                 'state': int((p / 'cur_state').read_text())}
        for p in sorted(Path('/sys/class/thermal').glob('cooling_device*'))}
    if pid is not None:
        try:
            result['worker'] = worker_stat(Path('/proc', str(pid), 'stat').read_text())
        except FileNotFoundError:
            result['worker_exited'] = True
    return result
