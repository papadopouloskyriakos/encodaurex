"""Independently framed S16 recordings for the KX-10. Each edition carries one file."""

from collections import defaultdict
import hashlib
import math
import struct
import tempfile
from functools import lru_cache

import numpy as np
from scipy import ndimage, signal
from scipy.interpolate import CubicSpline
from scipy.io import wavfile

from wire import FS, GROUP, clock, p, packets, pulse

from phase import shared_phase_estimates
from equalizers import symbol_equalizer, tracked_equalizer

# Wire IDs also select the public training sequence. Keep existing recordings readable.
MODES = {
    "s16": (1, 10, 4500),
    "s16-8": (10, 8, 5250),
    "s16-7": (6, 7, 6000),
    "s16-6": (11, 6, 6600),
    "s16-6-low": (12, 6, 6200),
    "s16-5": (13, 5, 7500),
}
HEADER = struct.Struct(">8sIHI32s")
BEGIN, END = b"EAKXBEG1", b"EAKXEND1"
H = p.EXP[np.outer(np.arange(16), np.arange(207, -1, -1)) % 255]
CHECK = p.solve(H[:, 192:], H[:, :192])
# Fast tape-speed deviations rotate both QAM tracks. Retry narrower clock filters
# when old programme or data leaking into the 1.2 kHz pilot disturbs its phase.
CLOCK_WIDTHS = (165, 95, 65, 130, 210)


@lru_cache(maxsize=len(CLOCK_WIDTHS))
def clock_filter(width):
    return signal.firwin(
        2 * (round(90000 / width) // 2) + 1, width, fs=FS, window=("kaiser", 8)
    )


MAX_GROUPS = 4096


def modem_for(mode):
    number, sps, carrier = MODES[mode]
    modem = p.Modem(sps, carrier, False)
    public = np.r_[modem.train, modem.pilots]
    rng = np.random.default_rng(20260 + number)
    modem.fixed[public] = p.symbols(
        rng.integers(0, 256, len(public) // 2, dtype=np.uint8), 2
    )
    return modem


def render(write, data, edition, mode, peak):
    count = math.ceil((len(data) + 2 * HEADER.size) / GROUP)
    if not data or count > MAX_GROUPS or not 0 < peak <= 1:
        raise ValueError("Invalid file size or peak level")
    identity = (edition, count, len(data), hashlib.sha256(data).digest())
    source = (HEADER.pack(BEGIN, *identity) + data).ljust(
        count * GROUP - HEADER.size, b"\0"
    )
    source += HEADER.pack(END, *identity)
    modem = modem_for(mode)
    active = count * p.N * modem.ns
    if active + 2 * FS > 1800 * FS:
        raise ValueError("File will not fit a 30-minute side at this setting")
    # Normalize the complete visit with one gain. Spooling bounds RAM on a full side.
    with tempfile.TemporaryFile() as spool:
        maximum = 0.0
        for g in range(count):
            body = source[g * GROUP : (g + 1) * GROUP]
            for row, packet in enumerate(
                packets(body, edition, g, 1, 0x10 | MODES[mode][0])
            ):
                words = np.frombuffer(packet, np.uint8).reshape(192, 2)
                wire = np.vstack((words, p.dot(CHECK, words))).ravel()
                start = (g * p.N + row) * modem.ns
                samples = pulse(modem, wire) + np.sqrt(0.2) * clock(
                    modem.ns, 1200, start
                )
                samples = samples.astype("<f4")
                maximum = max(maximum, float(np.max(abs(samples))))
                spool.write(samples.tobytes())
        spool.seek(0)
        write(np.zeros((FS, 1)))
        while chunk := spool.read(FS * 2 * 4):
            write(
                np.frombuffer(chunk, "<f4").reshape(-1, 2).astype(float)
                * (peak / maximum)
            )
        write(np.zeros((FS, 1)))
    return active, active + 2 * FS


def retime(x, width):
    t = np.arange(len(x))
    carrier = np.exp(2j * np.pi * 1200 * t / FS)[:, None]
    pilot = signal.fftconvolve(
        x * carrier.conj(), clock_filter(width)[:, None], mode="same", axes=0
    )
    diff = (pilot[1:] * pilot[:-1].conj()).sum(axis=1)
    delta = np.angle(diff) * FS / (2 * np.pi * 1200)
    delta[abs(diff) < abs(diff).max() * 0.0005] = 0
    ticks = np.r_[0, np.cumsum(1 + np.clip(delta, -0.04, 0.04))]
    original = np.interp(np.arange(int(ticks[-1]) + 1), ticks, t)
    return CubicSpline(t, x - 2 * (pilot * carrier).real, axis=0)(original), original


def correct(word, syndrome, erased):
    if not np.any(syndrome):
        return word
    short = syndrome
    for j in erased:
        short = short[1:] ^ p.MULTIPLY[H[1, j], short[:-1]]
    # Berlekamp–Massey on the syndromes with the known erasures removed.
    locator = np.zeros(len(short) + 1, np.uint8)
    locator[0] = 1
    previous = locator.copy()
    degree, shift, last = 0, 1, 1
    for i, value in enumerate(short):
        discrepancy = int(value)
        if degree:
            discrepancy ^= int(
                np.bitwise_xor.reduce(
                    p.MULTIPLY[
                        locator[1 : degree + 1], short[i - np.arange(1, degree + 1)]
                    ]
                )
            )
        if not discrepancy:
            shift += 1
            continue
        old = locator.copy()
        locator[shift:] ^= p.MULTIPLY[
            p.MULTIPLY[discrepancy, p.INVERSE[last]], previous[: len(locator) - shift]
        ]
        if 2 * degree <= i:
            degree, previous, last, shift = i + 1 - degree, old, discrepancy, 1
        else:
            shift += 1
    if 2 * degree > len(short):
        return None
    values = np.ones(len(word), np.uint8)
    for coefficient in locator[1 : degree + 1]:
        values = p.MULTIPLY[values, H[1]] ^ coefficient
    missing = np.flatnonzero(values == 0)
    positions = list(erased) + list(missing)
    if len(missing) != degree or not positions or len(set(positions)) != len(positions):
        return None
    errors = p.solve(H[: len(positions), positions], syndrome[: len(positions), None])
    if np.array_equal(p.dot(H[:, positions], errors).ravel(), syndrome):
        fixed = word.copy()
        fixed[positions] ^= errors.ravel()
        return fixed


def checked(iq, number):
    words = p.decisions(iq, 4).reshape(208, 2)
    syndromes = np.bitwise_xor.reduce(
        p.MULTIPLY[H[:, :, None], words[None, :, :]], axis=1
    )
    distances = np.abs(
        np.stack(
            [
                iq.real,
                abs(iq.real) - 2 / np.sqrt(10),
                iq.imag,
                abs(iq.imag) - 2 / np.sqrt(10),
            ],
            axis=-1,
        )
    )
    reliability = distances.reshape(-1, 8).min(axis=1).reshape(208, 2)
    for lane in range(2):
        least_certain = np.argsort(reliability[:, lane])
        for n in (0, 6, 10, 14, 16, 2, 4, 8, 12):
            fixed = correct(words[:, lane], syndromes[:, lane], least_certain[:n])
            if fixed is not None:
                words[:, lane] = fixed
                break
        else:
            return None
    body = words[:192].tobytes()
    tag, ed, g, row = struct.unpack_from(">BIHB", body)
    if (
        tag != 0x10 | number
        or row >= p.N
        or g >= MAX_GROUPS
        or body[-4:] != p.crc(body[:-4])
        or (row < p.K and body[-8:-4] != p.crc(body[:-8]))
    ):
        return None
    return ed, g, row, body[8:-4]


def track(iq, width):
    result = iq.copy()
    for _ in range(2):
        nearest = p.symbols(p.decisions(result, 4), 4)
        weight = 1 / (0.04 + abs(result - nearest) ** 2)
        numerator = ndimage.uniform_filter1d(
            weight * result * nearest.conj(), width, axis=0, mode="nearest"
        )
        denominator = ndimage.uniform_filter1d(
            weight * abs(nearest) ** 2, width, axis=0, mode="nearest"
        )
        gain = numerator / np.maximum(denominator, 1e-10)
        result /= np.clip(abs(gain), 0.82, 1.2) * np.exp(
            1j * np.clip(np.angle(gain), -0.26, 0.26)
        )
    return result


def estimates(modem, baseband):
    yield modem.equalize(baseband)[0]
    tracked, _ = tracked_equalizer(modem, baseband)
    yield tracked
    yield from shared_phase_estimates(modem, baseband, tracked)
    yield symbol_equalizer(modem, baseband)[0]


def decode_row(modem, baseband, number):
    for iq in estimates(modem, baseband):
        for width in (0, 29, 15, 51):
            result = checked(track(iq, width) if width else iq, number)
            if result is not None:
                return result
    return None


def window_rows(pcm, start, stop, modem, number, highpass):
    lo, hi = max(0, start - FS), min(len(pcm), stop + FS)
    if hi - lo < modem.ns:
        return []
    x = pcm[lo:hi].astype(float) / 2 ** (8 * pcm.itemsize - 1)
    x = signal.sosfiltfilt(highpass, x, axis=0)
    found = []
    for width in CLOCK_WIDTHS:
        y, offsets = retime(x, width)
        for idx, _, baseband in modem.detect(y):
            if not start <= lo + offsets[idx + modem.ns // 2] < stop:
                continue
            frame = lo + offsets[idx]
            if any(abs(frame - prev) < 0.2 * modem.ns for prev, _ in found):
                continue
            packet = decode_row(modem, baseband, number)
            if packet is not None:
                found.append((frame, packet))
    return sorted(found, key=lambda entry: entry[0])


def receive(path, edition, mode):
    rate, pcm = wavfile.read(path, mmap=True)
    if (
        rate != FS
        or pcm.ndim != 2
        or pcm.shape[1] != 2
        or pcm.dtype not in (np.int16, np.int32)
    ):
        raise ValueError("Supply stereo 48 kHz signed PCM16 or PCM32")
    modem = modem_for(mode)
    number = MODES[mode][0]
    rows = defaultdict(dict)
    frames = {}
    highpass = signal.butter(3, 550, btype="highpass", fs=FS, output="sos")
    last = -1
    for start in range(0, len(pcm), 4 * FS):
        stop = min(start + 4 * FS, len(pcm))
        for frame, (ed, g, row, data) in window_rows(
            pcm, start, stop, modem, number, highpass
        ):
            if ed != edition:
                continue
            index = g * p.N + row
            if index <= last:
                raise ValueError(
                    "Repeated or out-of-order edition. Select one continuous playback"
                )
            if last >= 0:
                expected = (index - last) * modem.ns
                elapsed = frame - frames[last]
                # A missing packet still occupies one slot on a running tape.
                # Reject fragments from different passes even if indexes increase.
                if abs(elapsed - expected) > 0.10 * expected + 0.15 * modem.ns:
                    raise ValueError("Packet timing differs from a continuous playback")
            rows[g][row] = data
            frames[index] = frame
            last = index
    recovered = {g: p.recover(number, edition, g, r) for g, r in rows.items()}
    first = recovered.get(0, {}).get(0)
    if not first:
        raise ValueError("Incomplete edition, opening declaration missing")
    magic, ed, count, size, digest = HEADER.unpack_from(first)
    if (
        magic != BEGIN
        or ed != edition
        or not 1 <= count <= MAX_GROUPS
        or not 0 < size <= count * GROUP - 2 * HEADER.size
        or set(recovered) != set(range(count))
        or any(len(r) != p.K for r in recovered.values())
    ):
        raise ValueError("Incomplete or inconsistent source groups")
    packed = b"".join(recovered[g][r] for g in range(count) for r in range(p.K))
    data = packed[HEADER.size : HEADER.size + size]
    if (
        HEADER.unpack(packed[-HEADER.size :]) != (END, ed, count, size, digest)
        or hashlib.sha256(data).digest() != digest
    ):
        raise ValueError("Closing declaration or file digest mismatch")
    order, positions = np.array(sorted(frames.items())).T
    slope, origin = np.polyfit(order, positions, 1)
    seconds = None
    if (
        0.94 * modem.ns < slope < 1.06 * modem.ns
        and max(abs(slope * order + origin - positions)) < 0.12 * FS
    ):
        seconds = count * p.N * slope / FS
    return data, dict(
        checked_rows=len(frames),
        groups=count,
        active_seconds=seconds,
        transport_source_bytes=count * GROUP,
        capture_seconds=len(pcm) / FS,
        measured_burst_kbps=8 * size / 1000 / seconds if seconds else None,
        measured_transport_burst_kbps=8 * count * GROUP / 1000 / seconds
        if seconds
        else None,
        capture_payload_kbps=8 * size * FS / 1000 / len(pcm),
    )
