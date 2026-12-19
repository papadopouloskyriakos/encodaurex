"""Explicit bounded DRAM and A76 maximum lease with independent restoration."""

import argparse
import json
import os
import select
import signal
import sys
import time
from pathlib import Path

try:
    from tools.thermal_lease import Lease, profile
except ModuleNotFoundError:
    import importlib.util
    spec = importlib.util.spec_from_file_location('thermal_lease', Path(__file__).with_name('thermal_lease.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    Lease, profile = module.Lease, module.profile


def policy_profile(cap, root=Path('/sys/devices/system/cpu/cpufreq/policy6')):
    values = {name: (root / name).read_text().strip() for name in
              ('affected_cpus', 'related_cpus', 'scaling_driver', 'scaling_governor',
               'scaling_min_freq', 'scaling_max_freq', 'cpuinfo_max_freq', 'scaling_available_frequencies')}
    if (values['affected_cpus'] != '6 7' or values['related_cpus'] != '6 7'
            or values['scaling_driver'] != 'cpufreq-dt' or values['scaling_governor'] != 'ondemand'):
        raise RuntimeError('unexpected A76 policy')
    original = int(values['scaling_max_freq'])
    available = set(map(int, values['scaling_available_frequencies'].split()))
    minimum = int(values['scaling_min_freq'])
    if original != int(values['cpuinfo_max_freq']) or original != max(available):
        raise RuntimeError('uncapped cool policy readback required')
    if type(cap) is not int or cap not in available or not minimum < cap < original:
        raise RuntimeError('cap must be a supported lower operating point')
    return root / 'scaling_max_freq', original, minimum


class CapLease(Lease):
    def __init__(self, path, cap_path, original, minimum, cap, seconds):
        super().__init__(path, 'sunxi_actmon', seconds)
        self.cap_path, self.original_cap, self.minimum, self.cap = Path(cap_path), original, minimum, cap

    def apply(self):
        if int(self.cap_path.read_text()) != self.original_cap:
            raise RuntimeError('original maximum changed before lease')
        self.cap_path.write_text(str(self.cap) + '\n')
        begin = time.monotonic()
        readings = []
        stable = 0
        while stable < 2:
            actual = int(self.cap_path.read_text())
            readings.append(actual)
            stable = stable + 1 if self.minimum <= actual <= self.cap else 0
            if time.monotonic() - begin > 2:
                raise RuntimeError('A76 cap did not settle within two seconds')
            if stable < 2:
                time.sleep(.05)
        result = super().apply()
        return dict(result, cap_requested_khz=self.cap, cap_effective_khz=actual,
                    original_requested_max_khz=self.original_cap,
                    cap_settle_seconds=time.monotonic() - begin, cap_readbacks_khz=readings)

    def restore(self):
        errors = []
        try:
            self.cap_path.write_text(str(self.original_cap) + '\n')
        except OSError as error:
            errors.append(error)
        try:
            self.path.write_text(self.original + '\n')
        except OSError as error:
            errors.append(error)
        if errors:
            raise RuntimeError('one or more restoration writes failed') from errors[0]
        self.check_restored()
        return {'original': self.original, 'readback': self.path.read_text().strip(),
                'requested_max_restored_khz': self.original_cap,
                'effective_max_readback_khz': int(self.cap_path.read_text())}

    def check_restored(self):
        super().check_restored()
        actual = int(self.cap_path.read_text())
        if not self.minimum <= actual <= self.original_cap:
            raise RuntimeError('invalid restored effective maximum')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cap-khz', type=int, required=True)
    parser.add_argument('--seconds', type=int, default=1800)
    parser.add_argument('--profile', choices=('bounded', 'playback30'), default='bounded')
    args = parser.parse_args(argv)
    if args.profile == 'playback30':
        if args.seconds != 2700 or args.cap_khz != 1014000:
            parser.error('playback30 requires exactly 2700 seconds and 1014000 kHz')
    elif not 30 <= args.seconds <= 1800:
        parser.error('lease must last 30 to 1800 seconds')
    return args


def main():
    args = parse_args()
    dram = profile()
    cap_path, original, minimum = policy_profile(args.cap_khz)
    lease = CapLease(dram, cap_path, original, minimum, args.cap_khz, args.seconds)
    def interrupted(signum, frame):
        raise InterruptedError('frequency lease interrupted')
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupted)
    try:
        lease.arm()
        print(json.dumps({'deadline_monotonic': time.monotonic() + args.seconds,
                          'owner_pid': os.getpid()}), flush=True)
        ready, _, _ = select.select([sys.stdin], [], [], args.seconds)
        if ready:
            sys.stdin.readline()
    finally:
        lease.close()


if __name__ == '__main__':
    main()
