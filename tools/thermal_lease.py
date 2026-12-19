"""Bounded A733 DRAM governor trial with an independent rollback guardian."""

import argparse
import json
import os
import select
import signal
import sys
import time
from pathlib import Path


class Lease:
    def __init__(self, path, value, seconds):
        self.path = Path(path)
        self.original = self.path.read_text().strip()
        self.value = value
        self.seconds = seconds
        self.owner = os.getpid()
        self.control = None
        self.child = None

    def apply(self):
        self.path.write_text(self.value + '\n')
        actual = self.path.read_text().strip()
        if actual != self.value:
            raise RuntimeError('governor readback mismatch')
        return {'applied': self.value, 'readback': actual}

    def restore(self):
        self.path.write_text(self.original + '\n')
        self.check_restored()
        return {'original': self.original, 'readback': self.path.read_text().strip()}

    def check_restored(self):
        if self.path.read_text().strip() != self.original:
            raise RuntimeError('final governor differs from original')

    def arm(self):
        receive, send = os.pipe()
        acknowledged, ack = os.pipe()
        child = os.fork()
        if child == 0:
            os.close(send)
            os.close(acknowledged)
            os.setsid()
            for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, signal.SIG_IGN)
            os.write(ack, b'1')
            os.close(ack)
            reason = 'owner closed lease'
            error = None
            restored = {}
            try:
                ready, _, _ = select.select([receive], [], [], self.seconds)
                if ready:
                    os.read(receive, 1)
                else:
                    reason = 'lease timeout'
                    try:
                        os.kill(self.owner, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            finally:
                try:
                    restored = self.restore()
                except Exception as failure:
                    error = type(failure).__name__
                try:
                    print(json.dumps({'rollback': error is None, 'reason': reason,
                                      **restored,
                                      'error': error}), flush=True)
                except (OSError, ValueError):
                    pass
                os.close(receive)
            os._exit(0 if error is None else 1)
        os.close(receive)
        os.close(ack)
        self.control, self.child = send, child
        try:
            ready, _, _ = select.select([acknowledged], [], [], 5)
            if not ready or os.read(acknowledged, 1) != b'1':
                raise RuntimeError('rollback guardian not armed')
            print(json.dumps({'armed': True, 'seconds': self.seconds, 'original': self.original}), flush=True)
            print(json.dumps(self.apply()), flush=True)
        except BaseException:
            self.close()
            raise
        finally:
            os.close(acknowledged)

    def close(self):
        if self.control is not None:
            os.close(self.control)
            self.control = None
        if self.child is not None:
            _, status = os.waitpid(self.child, 0)
            self.child = None
            if status != 0:
                raise RuntimeError('rollback guardian failed')
        self.check_restored()


def profile():
    if os.geteuid() != 0:
        raise RuntimeError('this opt-in governor trial requires authorized sudo')
    if Path('/sys/firmware/devicetree/base/model').read_bytes().rstrip(b'\0') != b'Radxa Cubie A7Z':
        raise RuntimeError('wrong board')
    root = Path('/sys/class/devfreq/a020000.dmcfreq')
    if (root / 'device/driver').resolve().name != 'sunxi-dmcfreq':
        raise RuntimeError('wrong DRAM driver')
    compatible = (root / 'device/of_node/compatible').read_bytes().split(b'\0')
    if b'allwinner,sun60iw2-dmc' not in compatible:
        raise RuntimeError('wrong DRAM interface')
    if 'sunxi_actmon' not in (root / 'available_governors').read_text().split():
        raise RuntimeError('vendor demand governor unavailable')
    if (root / 'governor').read_text().strip() != 'performance':
        raise RuntimeError('expected reviewed performance baseline')
    return root / 'governor'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=900)
    args = parser.parse_args()
    if not 30 <= args.seconds <= 1800:
        parser.error('lease must last 30 to 1800 seconds')
    lease = Lease(profile(), 'sunxi_actmon', args.seconds)
    def interrupted(signum, frame):
        raise InterruptedError('lease interrupted')
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupted)
    try:
        lease.arm()
        ready, _, _ = select.select([sys.stdin], [], [], args.seconds)
        if ready:
            sys.stdin.readline()
    finally:
        lease.close()


if __name__ == '__main__':
    main()
