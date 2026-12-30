"""Correlate each public chirp against the same stereo window using a shared input FFT."""
from functools import lru_cache

from dsp import cc, fb, np, signal
from scipy import fft


@lru_cache(maxsize=2)
def templates(wide):
    return cc.five_receive.bank() if wide else cc.wide_headers.bank()


@lru_cache(maxsize=4)
def spectra(wide, size):
    return [(speed, len(chirp), chirp @ chirp, fft.rfft(chirp, size).conj())
            for speed, chirp in templates(wide)]


def tags(raw, wide):
    step, threshold = (2, .23) if wide else (8, .17)
    if not len(raw):
        return []
    x = signal.resample_poly(raw.astype(float)/fb.rx.SCALE, 1, step, axis=0).T.copy()
    energy = np.pad(np.cumsum(x*x, axis=1), ((0, 0), (1, 0)))
    size = fft.next_fast_len(x.shape[1], real=True)
    data = fft.rfft(x, size)
    peaks = []
    for speed, n, norm, spectrum in spectra(wide, size):
        if x.shape[1] <= n:
            continue
        # Circular correlation equals linear correlation throughout the valid interval.
        power = energy[:, n:] - energy[:, :-n]
        corr = fft.irfft(data*spectrum, size)[:, :power.shape[1]]
        ratio = np.zeros_like(corr)
        np.divide(corr*corr, power*norm, out=ratio,
                  where=power > max(1.e-15, np.max(power)*1.e-7))
        score = np.sqrt(np.mean(np.clip(ratio, 0., 1.), axis=0))
        found = signal.find_peaks(np.r_[0., score, 0.], height=threshold, distance=n)[0]-1
        peaks.extend((int(i*step), speed, float(score[i])) for i in found)
    selected = []
    for peak in sorted(peaks, key=lambda item: -item[2]):
        if all(abs(peak[0]-other[0]) > 12000 for other in selected):
            selected.append(peak)
    return sorted(selected)
