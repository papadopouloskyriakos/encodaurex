"""One diagnostic worker with an explicitly checked Cortex-A76 mask."""

import json
import os
import runpy
import sys
from pathlib import Path

from encodaurex.cpu import a76_candidates, current_cpu


def main():
    original = os.sched_getaffinity(0)
    guard_allowed = os.sched_getaffinity(os.getppid())
    chosen = {6, 7}
    detected = set(a76_candidates(Path('/proc/cpuinfo').read_text(), original))
    if not chosen <= original or detected != chosen or guard_allowed != set(range(8)):
        raise RuntimeError('diagnostic requires both available identified A76 cores')
    try:
        os.sched_setaffinity(0, chosen)
        if os.sched_getaffinity(0) != chosen:
            raise RuntimeError('worker affinity readback failed')
        if os.sched_getaffinity(os.getppid()) != guard_allowed:
            raise RuntimeError('guard affinity changed')
        print(json.dumps({'phase': 'DIAGNOSTIC_AFFINITY', 'allowed_cpus': sorted(chosen),
                          'guard_allowed_cpus': sorted(guard_allowed),
                          'current_cpu': current_cpu()}), file=sys.stderr, flush=True)
        runpy.run_module('encodaurex.hybrid', run_name='__main__')
    finally:
        os.sched_setaffinity(0, original)
        print(json.dumps({'phase': 'DIAGNOSTIC_AFFINITY_RESTORED',
                          'restored': os.sched_getaffinity(0) == original}), file=sys.stderr, flush=True)


if __name__ == '__main__':
    main()
