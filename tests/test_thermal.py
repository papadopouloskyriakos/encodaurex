"""Offline telemetry arithmetic and rollback tests using disposable files."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.thermal_lease import Lease, profile
from tools.thermal_probe import delta


class ThermalTests(unittest.TestCase):
    def test_profile_requires_exact_reviewed_interface(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            model = root / 'model'
            model.write_bytes(b'Radxa Cubie A7Z\0')
            device = root / 'device'
            (device / 'of_node').mkdir(parents=True)
            driver = root / 'sunxi-dmcfreq'
            driver.mkdir()
            (device / 'driver').symlink_to(driver)
            compatible = device / 'of_node/compatible'
            compatible.write_bytes(b'allwinner,sun60iw2-dmc\0')
            governors = root / 'available_governors'
            governors.write_text('performance sunxi_actmon\n')
            governor = root / 'governor'
            governor.write_text('performance\n')
            paths = {'/sys/firmware/devicetree/base/model': model,
                     '/sys/class/devfreq/a020000.dmcfreq': root}
            with patch('tools.thermal_lease.Path', side_effect=paths.__getitem__), \
                    patch('tools.thermal_lease.os.geteuid', return_value=0):
                self.assertEqual(profile(), governor)
                for path, invalid in ((model, b'Another board\0'),
                                      (compatible, b'allwinner,another-dmc\0'),
                                      (governors, b'performance\n'),
                                      (governor, b'sunxi_actmon\n')):
                    original = path.read_bytes()
                    path.write_bytes(invalid)
                    with self.assertRaises(RuntimeError):
                        profile()
                    self.assertEqual(path.read_bytes(), invalid)
                    path.write_bytes(original)
            with patch('tools.thermal_lease.os.geteuid', return_value=1000):
                with self.assertRaises(RuntimeError):
                    profile()

    def test_idle_delta_and_process_reuse(self):
        def point(cpu, ticks, switches):
            return {'cpu': {'cpu0': cpu}, 'processes': {
                1: {'name': 'worker', 'state': 'S', 'start': 10, 'ticks': ticks, 'switches': switches}},
                'irq': {'vipcore_0': ticks}, 'idle': {'cpu0': {'state0': {
                    'name': 'WFI', 'time': str(ticks * 1000), 'usage': str(ticks)}}}}
        first = point([100, 0, 100, 800, 0, 0, 0, 0], 10, 5)
        last = point([110, 0, 110, 970, 10, 0, 0, 0], 12, 9)
        result = delta(first, last, 2, 100)
        self.assertEqual(result['cpu']['cpu0'], {'busy_percent': 10, 'iowait_percent': 5})
        self.assertEqual(result['top_cpu'][0]['cpu_seconds'], .02)
        self.assertEqual(result['top_switches'][0]['context_switches'], 4)
        self.assertEqual(result['npu_irq_delta'], 2)
        self.assertEqual(result['idle_residency']['cpu0']['state0']['time_us'], 2000)
        last['processes'][1]['start'] = 99
        self.assertEqual(delta(first, last, 2, 100)['top_cpu'], [])

    @unittest.skipUnless(hasattr(os, 'fork'), 'Linux rollback guardian')
    def test_guardian_normal_close_and_readback(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'governor'
            path.write_text('performance\n')
            lease = Lease(path, 'sunxi_actmon', 5)
            try:
                lease.arm()
                self.assertEqual(path.read_text().strip(), 'sunxi_actmon')
            finally:
                lease.close()
            self.assertEqual(path.read_text().strip(), 'performance')

    @unittest.skipUnless(hasattr(os, 'fork'), 'Linux rollback guardian')
    def test_guardian_restores_after_owner_kill_or_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'governor'
            for mode in ('killed', 'timeout'):
                path.write_text('performance\n')
                code = ('import sys,time\nfrom tools.thermal_lease import Lease\n'
                        'lease=Lease(sys.argv[1],"sunxi_actmon",float(sys.argv[2]))\n'
                        'lease.arm()\ntime.sleep(10)\n')
                process = subprocess.Popen([sys.executable, '-B', '-c', code, str(path),
                                            '5' if mode == 'killed' else '.2'],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    self.assertTrue(json.loads(process.stdout.readline())['armed'])
                    self.assertEqual(json.loads(process.stdout.readline())['applied'], 'sunxi_actmon')
                    if mode == 'killed':
                        process.kill()
                    process.wait(timeout=3)
                    deadline = time.monotonic() + 3
                    while path.read_text().strip() != 'performance' and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertEqual(path.read_text().strip(), 'performance')
                    out, err = process.communicate(timeout=3)
                    self.assertTrue(json.loads(out)['rollback'])
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=3)
                    process.stdout.close()
                    process.stderr.close()


if __name__ == '__main__':
    unittest.main()
