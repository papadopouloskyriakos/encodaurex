"""Disposable-file frequency lease and cap enforcement regressions."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.frequency_lease import CapLease, policy_profile
from tools.guard_npu import parse_args
from tools.npu_telemetry import check_cpu_cap, optional_current_frequency


def policy(root):
    values = {'affected_cpus': '6 7', 'related_cpus': '6 7', 'scaling_driver': 'cpufreq-dt',
              'scaling_governor': 'ondemand', 'scaling_min_freq': '416000',
              'scaling_max_freq': '2002000', 'cpuinfo_max_freq': '2002000',
              'scaling_available_frequencies': '416000 780000 1014000 1196000 2002000'}
    for name, value in values.items():
        (root / name).write_text(value + '\n')
    return values


class FrequencyTests(unittest.TestCase):
    def test_optional_hardware_frequency_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'cpuinfo_cur_freq'
            self.assertEqual(optional_current_frequency(path), {'cpuinfo_cur_freq_access': 'not exposed'})
            path.write_text('1014000\n')
            self.assertEqual(optional_current_frequency(path), {'cpuinfo_cur_freq': '1014000'})
            with patch.object(Path, 'read_text', side_effect=PermissionError):
                self.assertIn('cpuinfo_cur_freq_access', optional_current_frequency(path))
            with patch.object(Path, 'read_text', side_effect=OSError('I/O failure')):
                with self.assertRaises(OSError):
                    optional_current_frequency(path)

    def test_isolated_helper_import(self):
        result = subprocess.run([sys.executable, '-I', '-B', 'tools/frequency_lease.py', '--help'],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--cap-khz', result.stdout)

    def test_exact_policy_and_uncapped_original_required(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            values = policy(root)
            self.assertEqual(policy_profile(1014000, root), (root / 'scaling_max_freq', 2002000, 416000))
            for name, invalid in (('affected_cpus', '0 1'), ('related_cpus', '6'),
                                  ('scaling_driver', 'other'), ('scaling_governor', 'performance'),
                                  ('scaling_max_freq', '416000'), ('cpuinfo_max_freq', '2100000')):
                (root / name).write_text(invalid)
                with self.assertRaises(RuntimeError):
                    policy_profile(1014000, root)
                (root / name).write_text(values[name])
            for cap in (416000, 1000000, 2002000, 2100000):
                with self.assertRaises(RuntimeError):
                    policy_profile(cap, root)

    def test_cap_allows_thermal_lowering_but_not_policy_changes(self):
        def sample():
            p = {'affected_cpus': '6 7', 'scaling_governor': 'ondemand',
                 'scaling_min_freq': '416000', 'scaling_max_freq': '1014000',
                 'scaling_cur_freq': '1014000'}
            return {'policies': {'policy6': p, 'policy0': dict(p, affected_cpus='0 1 2 3 4 5')}}
        baseline = sample()
        current = sample()
        current['policies']['policy6'].update(scaling_max_freq='780000', scaling_cur_freq='416000')
        check_cpu_cap(current, baseline, 1014000)
        for field, value in (('scaling_max_freq', '1196000'), ('scaling_cur_freq', '1196000'),
                             ('cpuinfo_cur_freq', '1196000'), ('scaling_min_freq', '780000'),
                             ('scaling_governor', 'performance'), ('affected_cpus', '0 1')):
            current = sample()
            current['policies']['policy6'][field] = value
            with self.assertRaises(RuntimeError):
                check_cpu_cap(current, baseline, 1014000)
        current = sample()
        current['policies']['policy0']['scaling_governor'] = 'performance'
        with self.assertRaises(RuntimeError):
            check_cpu_cap(current, baseline, 1014000)

    def test_screen_is_explicit_and_bounded(self):
        options = ['--profile', 'a733-benchmark80', '--require-dram-demand', '--max-a76-khz', '1014000',
                   '--screen-seconds', '90', '--timeout', '120', '--lease-deadline', '9999']
        command = ['--output', 'unused', '--', 'unused']
        self.assertEqual(parse_args(options + command).screen_seconds, 90)
        for extra in (['--screen-seconds', '59'], ['--screen-seconds', '91'],
                      ['--sustained-seconds', '600'], ['--max-a76-khz', '2002000'], ['--timeout', '121']):
            with self.assertRaises(SystemExit):
                parse_args(options + extra + command)
        with self.assertRaises(SystemExit):
            parse_args(['--screen-seconds', '90'] + command)

    @unittest.skipUnless(hasattr(os, 'fork'), 'Linux guardian')
    def test_both_values_restore_on_close_and_apply_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dram, cap = root / 'dram', root / 'cap'
            dram.write_text('performance\n')
            cap.write_text('2002000\n')
            lease = CapLease(dram, cap, 2002000, 416000, 1014000, 5)
            try:
                lease.arm()
                self.assertEqual(dram.read_text().strip(), 'sunxi_actmon')
                self.assertEqual(cap.read_text().strip(), '1014000')
            finally:
                lease.close()
            self.assertEqual(dram.read_text().strip(), 'performance')
            self.assertEqual(cap.read_text().strip(), '2002000')
            lease = CapLease(dram, cap, 2002000, 416000, 780000, 5)
            with patch('tools.thermal_lease.Lease.apply', side_effect=RuntimeError('apply failed')):
                with self.assertRaises(RuntimeError):
                    lease.arm()
            self.assertEqual(dram.read_text().strip(), 'performance')
            self.assertEqual(cap.read_text().strip(), '2002000')

    def test_restoration_attempts_dram_after_cap_write_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dram, cap = root / 'dram', root / 'cap'
            dram.write_text('performance\n')
            cap.write_text('2002000\n')
            lease = CapLease(dram, cap, 2002000, 416000, 780000, 5)
            lease.apply()
            cap.unlink()
            cap.mkdir()
            with self.assertRaises(RuntimeError):
                lease.restore()
            self.assertEqual(dram.read_text().strip(), 'performance')

    def test_asynchronous_cap_readback_and_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dram, cap = root / 'dram', root / 'cap'
            dram.write_text('performance\n')
            cap.write_text('2002000\n')
            lease = CapLease(dram, cap, 2002000, 416000, 780000, 5)
            original = Path.read_text
            reads = iter(['2002000', '2002000', '780000', '780000'])
            def delayed(path, *args, **kwargs):
                return next(reads) if path == cap else original(path, *args, **kwargs)
            with patch.object(Path, 'read_text', delayed), patch('tools.frequency_lease.time.sleep'):
                result = lease.apply()
            self.assertEqual(result['cap_readbacks_khz'], [2002000,780000,780000])
            lease.restore()
            with patch.object(Path, 'read_text', return_value='2002000'), \
                    patch('tools.frequency_lease.time.monotonic', side_effect=[0,3]):
                with self.assertRaises(RuntimeError):
                    lease.apply()
            lease.restore()

    @unittest.skipUnless(hasattr(os, 'fork'), 'Linux guardian')
    def test_both_values_restore_after_kill_and_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for mode in ('kill', 'timeout'):
                dram, cap = root / 'dram', root / 'cap'
                dram.write_text('performance\n')
                cap.write_text('2002000\n')
                code = ('import sys,time\nfrom tools.frequency_lease import CapLease\n'
                        'lease=CapLease(sys.argv[1],sys.argv[2],2002000,416000,780000,float(sys.argv[3]))\n'
                        'lease.arm()\ntime.sleep(10)\n')
                process = subprocess.Popen([sys.executable, '-B', '-c', code, str(dram), str(cap),
                                            '5' if mode == 'kill' else '.2'],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    self.assertTrue(json.loads(process.stdout.readline())['armed'])
                    self.assertEqual(json.loads(process.stdout.readline())['cap_effective_khz'], 780000)
                    if mode == 'kill':
                        process.kill()
                    output, error = process.communicate(timeout=5)
                    self.assertTrue(json.loads(output)['rollback'])
                    self.assertEqual(error, '')
                    self.assertEqual(dram.read_text().strip(), 'performance')
                    self.assertEqual(cap.read_text().strip(), '2002000')
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=3)
                    process.stdout.close()
                    process.stderr.close()


if __name__ == '__main__':
    unittest.main()
