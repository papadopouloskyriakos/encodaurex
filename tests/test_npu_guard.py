"""Offline checks for explicit benchmark limits and read-only telemetry."""

import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import guard_npu as guard
from tools.npu_telemetry import ZONE_TYPES, benchmark_limits, check_limits, worker_stat


def configuration():
    result = {}
    for kind in sorted(ZONE_TYPES):
        trips = [('critical', 50000 if kind == 'skin_zone' else 110000)]
        if kind == 'cpul_idle_zone':
            trips = [('passive', 70000), ('passive', 90000)]
        elif kind == 'cpub_idle_zone':
            trips = [('passive', 90000), ('passive', 100000)]
        elif kind in ('cpul_thermal_zone', 'cpub_thermal_zone'):
            trips.insert(0, ('passive', 60000))
        fields = {}
        for i, (name, temperature) in enumerate(trips):
            fields[f'trip_point_{i}_type'] = name
            fields[f'trip_point_{i}_temp'] = str(temperature)
        result['zone/' + kind] = {'type': kind, 'mode': 'enabled', 'policy': 'power_allocator',
                                 'trips': fields, 'cooling': {'fixture': {}}}
    return result


class NpuGuardTests(unittest.TestCase):
    def test_explicit_profile_and_numeric_boundaries(self):
        command = ['--output', 'unused', '--', 'unused']
        self.assertEqual(guard.parse_args(command).stop, 68)
        args = guard.parse_args(['--profile', 'a733-benchmark80', *command])
        self.assertEqual(args.stop, 80)
        self.assertTrue(args.telemetry)
        for extra in (['--stop', '80'], ['--profile', 'a733-benchmark80', '--stop', '80.01'],
                      ['--start', '62.1'], ['--stop', 'nan']):
            with self.assertRaises(SystemExit):
                guard.parse_args([*extra, *command])
        limits = benchmark_limits(configuration(), 80)
        values = {key: limit - .001 for key, limit in limits.items()}
        check_limits(values, limits)
        for key in limits:
            changed = dict(values, **{key: limits[key]})
            with self.assertRaisesRegex(RuntimeError, 'thermal cutoff'):
                check_limits(changed, limits)
        self.assertEqual(limits['zone/skin_zone'], 45)
        with self.assertRaises(RuntimeError):
            check_limits(dict(values, **{'zone/skin_zone': float('nan')}), limits)

    def test_protection_mismatch_and_stat_parser(self):
        original = configuration()
        for field, value in (('mode', 'disabled'), ('policy', 'user_space')):
            changed = copy.deepcopy(original)
            changed['zone/cpub_thermal_zone'][field] = value
            with self.assertRaises(RuntimeError):
                benchmark_limits(changed, 80)
        changed = copy.deepcopy(original)
        changed['zone/skin_zone']['trips']['trip_point_0_temp'] = '60000'
        with self.assertRaises(RuntimeError):
            benchmark_limits(changed, 80)
        fields = ['0'] * 40
        fields[11], fields[12], fields[19], fields[36] = '100', '50', '1234', '7'
        self.assertEqual(worker_stat('42 (not exposed) ' + ' '.join(fields)),
                         {'last_cpu': 7, 'cpu_ticks': 150, 'start_ticks': 1234})

    def test_cutoff_and_sensor_failure_reap_worker(self):
        original_popen = subprocess.Popen
        for failure in ('cutoff', 'sensor', 'signal'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                args = argparse.Namespace(output=root / 'guard', start=62, stop=80,
                                          cooldown=1, timeout=1, command=['unused'])
                launched = []
                count = 0
                def launch(unused, **kwargs):
                    p = original_popen([sys.executable, '-c', 'import time; time.sleep(20)'], **kwargs)
                    launched.append(p)
                    return p
                def sensors():
                    nonlocal count
                    count += 1
                    if count == 5:
                        if failure == 'sensor':
                            raise OSError('sensor lost')
                        if failure == 'signal':
                            os.kill(os.getpid(), 15)
                        return {f'zone{i}': 80 for i in range(8)}
                    return {f'zone{i}': 60 for i in range(8)}
                with patch.object(guard, 'sensors', side_effect=sensors), \
                        patch.object(guard.time, 'sleep'), \
                        patch.object(guard, 'clocks', return_value={}), \
                        patch.object(guard, 'irq', return_value=0), \
                        patch.object(guard.subprocess, 'Popen', side_effect=launch):
                    self.assertEqual(guard.guarded(args), 1)
                self.assertIsNotNone(launched[0].poll())
                report = json.loads((args.output / 'result.json').read_text())
                self.assertEqual(report['state'], 'STOPPED')

    def test_changed_lease_identity_reaps_worker(self):
        original_popen = subprocess.Popen
        with tempfile.TemporaryDirectory() as temporary:
            args = argparse.Namespace(output=Path(temporary) / 'guard', start=62, stop=80,
                                      cooldown=1, timeout=1, command=['unused'],
                                      lease_pid=os.getpid(), lease_deadline=guard.time.monotonic() + 100)
            launched = []
            identities = iter(['first'] * 4 + ['replacement'])
            def launch(unused, **kwargs):
                process = original_popen([sys.executable, '-c', 'import time;time.sleep(20)'], **kwargs)
                launched.append(process)
                return process
            with patch.object(guard, 'sensors', return_value={f'zone{i}': 60 for i in range(8)}), \
                    patch.object(guard.time, 'sleep'), patch.object(guard, 'clocks', return_value={}), \
                    patch.object(guard, 'irq', return_value=0), \
                    patch.object(guard, 'lease_identity', side_effect=lambda pid: next(identities)), \
                    patch.object(guard.subprocess, 'Popen', side_effect=launch):
                self.assertEqual(guard.guarded(args), 1)
            self.assertIsNotNone(launched[0].poll())
            report = json.loads((args.output / 'result.json').read_text())
            self.assertIn('lease lifetime lost', report['reason'])
            self.assertEqual(report['lease_checks'], 3)


if __name__ == '__main__':
    unittest.main()
