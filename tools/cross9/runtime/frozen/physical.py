"""S16 receive primitives for the published 48 kHz stereo format."""

from functools import lru_cache
import struct
import zlib

import numpy as np
from scipy import signal
from scipy.interpolate import CubicSpline

FS = 48000
N = 20
K = 17
SIZE = 368
LOWPASS = signal.firwin(601, 135, fs=FS, window=("kaiser", 8))


def field_tables():
    """Polynomial basis over GF(256), primitive polynomial x^8+x^4+x^3+x^2+1."""
    powers = [1]
    for _ in range(254):
        product = powers[-1] << 1
        powers.append(product ^ 0x11D if product & 0x100 else product)
    exp = np.array(powers, dtype=np.uint8)
    # The first row and column remain zero, including the unused inverse of zero.
    table = np.zeros((256, 256), dtype=np.uint8)
    exponent = np.arange(255)
    table[np.ix_(exp, exp)] = exp[(exponent[:, None] + exponent) % 255]
    inv = np.zeros(256, dtype=np.uint8)
    inv[exp] = exp[-exponent % 255]
    return exp, table, inv


EXP, MULTIPLY, INVERSE = field_tables()


def dot(matrix, vectors):
    result = np.zeros((len(matrix), vectors.shape[1]), dtype=np.uint8)
    for column, vector in zip(matrix.T, vectors, strict=True):
        result ^= MULTIPLY[column[:, None], vector]
    return result


def solve(matrix, vectors):
    augmented = np.column_stack((matrix, vectors))
    for column in range(len(matrix)):
        candidates = np.nonzero(augmented[column:, column])[0]
        if candidates.size == 0:
            raise ValueError("Singular outer code matrix")
        pivot = column + int(candidates[0])
        augmented[[column, pivot]] = augmented[[pivot, column]]
        normalized = MULTIPLY[INVERSE[augmented[column, column]], augmented[column]]
        factors = augmented[:, column].copy()
        factors[column] = 0
        augmented ^= MULTIPLY[factors[:, None], normalized]
        augmented[column] = normalized
    return augmented[:, len(matrix):]


def crc(body):
    return struct.pack(">I", zlib.crc32(body))


@lru_cache(maxsize=1)
def control_generator():
    vandermonde = EXP[np.multiply.outer(np.arange(N), np.arange(K)) % 255]
    return solve(vandermonde[:K].T, vandermonde.T).T


def recover(mode, edition, gid, rows):
    protected = rows
    if len(rows) >= K:
        subset = sorted(rows)[:K]
        received = np.stack([np.frombuffer(rows[index], np.uint8) for index in subset])
        matrix = control_generator()
        source = solve(matrix[subset], received)
        check = dot(matrix, source)
        if any(check[index].tobytes() != word for index, word in rows.items()):
            raise ValueError("Inconsistent control parity")
        protected = {index: word.tobytes() for index, word in enumerate(source)}

    data = {}
    for index, word in protected.items():
        if index < K:
            envelope = struct.pack(">BIHB", 0x10 | mode, edition, gid, index)
            if crc(envelope + word[:-4]) != word[-4:]:
                raise ValueError("Invalid control source CRC")
            data[index] = word[:-4]
    return data


def symbols(wire, bits):
    labels = np.unpackbits(wire).reshape(-1, 2, bits).astype(float)
    sign = 1 - 2 * labels
    if bits == 2:
        return (sign[..., 0] + 1j * sign[..., 1]) / np.sqrt(2)
    if bits != 4:
        raise ValueError("Only QPSK and 16-QAM are used")
    i = sign[..., 0] * (1 + 2 * labels[..., 1])
    q = sign[..., 2] * (1 + 2 * labels[..., 3])
    return (i + 1j * q) / np.sqrt(10)


def decisions(points, bits):
    axes = []
    for component in (points.real, points.imag):
        axes.append(component < 0)
        if bits == 4:
            axes.append(np.abs(component) > 2 / np.sqrt(10))
    return np.packbits(np.stack(axes, axis=-1))


def rms(values):
    return np.sqrt(np.mean(abs(values) ** 2))


def matched_filter(sps):
    """Unit-energy square-root raised cosine, rolloff 1/4, twelve symbols."""
    t = np.arange(-6 * sps, 6 * sps + 1) / sps
    taps = np.zeros_like(t)
    regular = (t != 0) & (abs(t) != 1)
    u = t[regular]
    taps[regular] = (np.sin(.75*np.pi*u) + u*np.cos(1.25*np.pi*u)) / (
        np.pi*u*(1-u*u)
    )
    taps[t == 0] = .75 + 1/np.pi
    taps[abs(t) == 1] = .25/np.sqrt(2)*(
        (1 + 2/np.pi)*np.sin(np.pi) + (1 - 2/np.pi)*np.cos(np.pi)
    )
    return taps / np.linalg.norm(taps)


class Modem:
    """Receive one S16 stereo wire slot with its public training overlay."""

    def __init__(self, sps, carrier_hz, first):
        self.bits = 4
        self.sps = sps
        self.fc = carrier_hz
        self.ns = 480*sps
        self.train = np.arange(6, 42)
        slots = np.arange(42, 474).reshape(16, 27)
        self.pilots = slots[:, -1]
        self.data = slots[:, :-1].reshape(-1)
        self.taps = matched_filter(sps)
        public = np.concatenate((self.train, self.pilots))
        random_bytes = np.random.default_rng(20261).integers(
            0, 256, size=len(public)//2, dtype=np.uint8)
        self.fixed = np.zeros((480, 2), dtype=complex)
        self.fixed[public] = symbols(random_bytes, 2)
        if first:
            self.fixed[self.train[1::2]] *= -1

    def detect(self, samples):
        # Correlate both matched-filter outputs against sparse training sequences.
        phase = (-2j*np.pi*self.fc/FS) * np.arange(len(samples))
        baseband = signal.fftconvolve(samples * np.exp(phase)[:, None],
                                      self.taps[:, None], mode="same", axes=0)
        template = np.zeros(((len(self.train)-1)*self.sps+1, 2), dtype=complex)
        template[::self.sps] = self.fixed[self.train]
        reverse = template[::-1].conj()
        corr = signal.fftconvolve(baseband, reverse, mode="valid", axes=0)
        energy = signal.fftconvolve(abs(baseband)**2, abs(reverse)**2, mode="valid", axes=0)
        floor = energy.max()*1e-7 + 1e-14
        score = np.mean(abs(corr)**2 / (len(self.train)*np.maximum(energy, floor)), axis=1)
        peaks = signal.find_peaks(score, height=.28, distance=.65*self.ns)[0]
        for peak in peaks:
            start = int(peak - self.train[0]*self.sps)
            if 0 <= start <= len(baseband)-self.ns:
                yield start, float(score[peak]), baseband[start:start+self.ns]

    def equalize(self, baseband):
        # Training fits nine half-symbol taps, followed by pilot phase interpolation.
        taps = np.arange(-4, 5)*.5
        pos = (np.arange(len(self.fixed))[:, None] + taps)*self.sps
        output = np.empty((len(self.data), 2), dtype=complex)
        error = []
        training = self.train[2:-2]
        for lane, values in enumerate(baseband.T):
            features = np.interp(pos, np.arange(len(values)), values)
            features /= max(rms(features[training]), 1e-10)
            observations = np.vstack((features[training], .2*np.eye(9)))
            target = self.fixed[training, lane]
            coef = np.linalg.lstsq(observations, np.r_[target, np.zeros(9)], rcond=None)[0]
            estimate = np.einsum("ij,j->i", features, coef)
            phasors = estimate[self.pilots] * self.fixed[self.pilots, lane].conj()
            phase = np.interp(self.data, np.r_[self.train[-1], self.pilots],
                              np.unwrap(np.angle(np.r_[1, phasors])))
            output[:, lane] = estimate[self.data] * np.exp(-1j*phase)
            error.append(round(float(rms(estimate[training]-target)), 5))
        return output, error


def retime(samples, clock=True):
    time = np.arange(len(samples))
    oscillator = np.exp(2j*np.pi*1000*time/FS)[:, None]
    pilot = signal.fftconvolve(samples*oscillator.conj(), LOWPASS[:, None], mode="same", axes=0)
    phase_step = (pilot[1:] * pilot[:-1].conj()).sum(axis=1)
    delta = np.angle(phase_step)*FS/(2*np.pi*1000)
    delta[abs(phase_step) < abs(phase_step).max()*.0005] = 0
    delta = np.clip(delta, -.04, .04)
    clean = samples - 2*(pilot*oscillator).real
    if not clock:
        return clean, time, delta
    ticks = np.r_[0, np.cumsum(1+delta)]
    original = np.interp(np.arange(int(ticks[-1])+1), ticks, time)
    return CubicSpline(time, clean, axis=0)(original), original, delta
