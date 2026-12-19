"""Bounded thermal bins and progress checks for an explicit sustained trial."""

import collections
import json
import math
import statistics
from pathlib import Path


PHYSICAL = {'cpul_thermal_zone', 'cpub_thermal_zone', 'ddr_thermal_zone',
            'gpu_thermal_zone', 'npu_thermal_zone'}


def fit(rows, key):
    xs = [x['end_seconds'] / 60 for x in rows]
    ys = [x['median_c'][key] for x in rows]
    center = statistics.mean(xs)
    slope = sum((x - center) * y for x, y in zip(xs, ys)) / sum((x - center) ** 2 for x in xs)
    change = statistics.mean(ys[-2:]) - statistics.mean(ys[:2])
    return {'slope_c_per_minute': slope, 'early_late_c': change}


class Equilibrium:
    def __init__(self):
        self.index = 0
        self.current = []
        self.history = collections.deque(maxlen=10)
        self.consecutive = 0
        self.last = None

    def add(self, elapsed, values):
        if not math.isfinite(elapsed) or elapsed < 0:
            raise RuntimeError('invalid equilibrium clock')
        selected = {k.split('/')[-1]: v for k, v in values.items() if k.split('/')[-1] in PHYSICAL}
        if set(selected) != PHYSICAL or not all(math.isfinite(v) for v in values.values()):
            raise RuntimeError('incomplete equilibrium sensors')
        selected['hottest'] = max(values.values())
        if self.last is not None and (elapsed < self.last or elapsed - self.last > 3):
            raise RuntimeError('thermal monitor sampling gap')
        self.last = elapsed
        index = int(elapsed // 30)
        report = None
        if index != self.index:
            if index != self.index + 1 or len(self.current) < 10:
                raise RuntimeError('incomplete thermal bin')
            row = {'end_seconds': index * 30,
                   'median_c': {k: statistics.median(x[k] for x in self.current) for k in selected},
                   'peak_c': {k: max(x[k] for x in self.current) for k in selected},
                   'samples': len(self.current)}
            self.history.append(row)
            statistics_by_zone = {k: fit(self.history, k) for k in selected} if len(self.history) == 10 else {}
            stable = bool(statistics_by_zone) and all(
                abs(x['slope_c_per_minute']) <= .10 and abs(x['early_late_c']) <= .5
                for x in statistics_by_zone.values())
            self.consecutive = self.consecutive + 1 if stable else 0
            report = dict(row, trends=statistics_by_zone, stable=stable,
                          consecutive=self.consecutive,
                          equilibrium=index * 30 >= 600 and self.consecutive >= 3)
            self.index = index
            self.current = []
        self.current.append(selected)
        return report


class Progress:
    def __init__(self, start, timeout=15):
        self.updated = start
        self.start = start
        self.timeout = timeout
        self.sequence = -1
        self.value = None

    def read(self, path: Path, now):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = None
        if raw is not None:
            if len(raw) > 16384:
                raise RuntimeError('oversized worker progress')
            try:
                value = json.loads(raw)
                stamp, sequence = value['monotonic'], value['sequence']
                if (not math.isfinite(stamp) or stamp > now + .1 or type(sequence) is not int
                        or sequence < self.sequence):
                    raise ValueError('invalid progress fields')
            except (ValueError, KeyError, TypeError) as error:
                raise RuntimeError('invalid worker progress') from error
            if stamp >= self.start and sequence > self.sequence:
                self.updated, self.sequence, self.value = stamp, sequence, value
        if now - self.updated >= self.timeout:
            raise RuntimeError('worker progress watchdog expired')
        return self.value
