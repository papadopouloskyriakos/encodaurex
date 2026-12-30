"""Narrow protected-control chirp acquisition."""
from functools import lru_cache
import numpy as np
from scipy import signal
import rx
from plan import FS
from radio import tag

def bank():
    reference = signal.resample_poly(tag(), 1, 8)
    return [(float(speed), signal.resample(reference, round(len(reference)/speed)))
            for speed in np.linspace(.96, 1.04, 33)]

def fine_tags(raw):
    x = signal.resample_poly(raw.astype(float) / rx.SCALE, 1, 8, axis=0)
    energy = np.vstack([np.zeros(2), np.cumsum(x*x, axis=0)])
    candidates = []
    for speed, chirp in bank():
        n = len(chirp)
        if n >= len(x):
            continue
        corr = signal.oaconvolve(x, chirp[::-1, None], mode="valid", axes=0)
        power = np.maximum(0., energy[n:] - energy[:-n])
        ratio = np.zeros_like(corr)
        np.divide(corr*corr, power*(chirp @ chirp), out=ratio,
                  where=power > max(1.e-15, np.max(power)*1.e-7))
        score = np.sqrt(np.mean(np.clip(ratio,0.,1.), axis=1))
        peaks, _ = signal.find_peaks(np.r_[0.,score,0.], height=.17, distance=n)
        candidates.extend((int(i*8), speed, float(score[i])) for i in peaks-1)
    distinct = []
    for candidate in sorted(candidates, key=lambda row:row[2], reverse=True):
        if all(abs(candidate[0] - row[0]) > FS//4 for row in distinct):
            distinct.append(candidate)
    return sorted(distinct)
