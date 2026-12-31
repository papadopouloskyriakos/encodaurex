"""Clock correction and mapping each estimate to the ADC coordinate system."""
from fractions import Fraction
from unittest.mock import patch
import numpy as np
from scipy import signal
import chirp_locator
import cross_receive
import five_receive
import rx
import wide_headers
ordinary_header=chirp_locator.header
ordinary_acquire=rx.acquire
ordinary_collect=cross_receive.collect
ordinary_locate=five_receive.locate

def centered(pcm, measured_speed):
    ratio = Fraction(float(measured_speed)).limit_denominator(512)
    if not .94 <= ratio <= 1.06:
        raise ValueError('Chirp clock outside tape search range')
    if ratio == 1:
        return pcm, 1.
    samples = signal.resample_poly(pcm.astype(np.float64), ratio.numerator, ratio.denominator,
                                   axis=0, window=('kaiser', 9.))
    return samples, float(ratio)

def map_frames(groups, lo, speed):
    for group in groups:
        for key in ('first', 'end'):
            group[key] = lo + round(group[key] / speed)

def header_at_chirp(tag):
    def acquire(pcm, offset, profile, **kwargs):
        samples, ratio = centered(pcm, tag[1])
        groups, stats = ordinary_acquire(samples, 0, profile, **kwargs)
        map_frames(groups, offset, ratio)
        stats['speed_fraction_p05_p50_p95'] = [
            (1 + v) * ratio - 1 for v in stats['speed_fraction_p05_p50_p95']]
        stats['chirp_clock_ratio'] = ratio
        return groups, stats
    with patch.object(rx, 'acquire', acquire):
        return ordinary_header(tag)

def locate_payloads(record, candidates):
    jobs = ordinary_locate(record, candidates)
    # Neighboring wide chirps also carry clock information when one chirp is erased.
    hardware_step = five_receive.PS[record['header']['profile']]['group_frames'] + five_receive.HALVES + 2*five_receive.WIDE_GUARD
    fallback = 1 + record['control_stats']['speed_fraction_p05_p50_p95'][1]
    updated = []
    for i, (header, lo, hi, pos, local) in enumerate(jobs):
        j = i+1 if i+1 < len(jobs) else i-1
        rate = fallback
        if len(jobs) > 1:
            interval = (jobs[j][3]-pos)/(j-i)
            if interval > 0 and .95 <= hardware_step/interval <= 1.05:
                rate = hardware_step/interval
        if local is not None:
            rate = local[1]
        updated.append((dict(header, centering_speed=rate), lo, hi, pos, local))
    return updated
