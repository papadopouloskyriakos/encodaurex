"""Opt-in Linux affinity for the current one-thread decoder call only."""

import ctypes
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from .modem import ModemError


def a76_candidates(cpuinfo: str, allowed: set) -> list:
    result = []
    for block in cpuinfo.split("\n\n"):
        fields = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
        fields = {key.strip(): value.strip() for key, value in fields.items()}
        try:
            cpu = int(fields["processor"])
            implementer = int(fields["CPU implementer"], 0)
            part = int(fields["CPU part"], 0)
        except (KeyError, ValueError):
            continue
        if implementer == 0x41 and part == 0xD0B and cpu in allowed:
            result.append(cpu)
    return sorted(set(result))


def select_a76() -> int:
    if not hasattr(os, "sched_getaffinity") or not hasattr(os, "sched_setaffinity"):
        raise ModemError("A76 selection requires Linux thread affinity")
    choices = a76_candidates(Path("/proc/cpuinfo").read_text(), os.sched_getaffinity(0))
    if not choices:
        raise ModemError("no identified Cortex-A76 in the current allowed CPU set")
    return choices[0]


@contextmanager
def selected_cpu(cpu: Optional[int]):
    if cpu is None:
        yield
        return
    original = os.sched_getaffinity(0)
    if cpu not in original:
        raise ModemError("selected decoder CPU is no longer allowed")
    try:
        os.sched_setaffinity(0, {cpu})
        yield
    finally:
        os.sched_setaffinity(0, original)


def current_cpu() -> Optional[int]:
    try:
        function = ctypes.CDLL(None).sched_getcpu
        function.restype = ctypes.c_int
        result = function()
        return result if result >= 0 else None
    except (AttributeError, OSError):
        return None
