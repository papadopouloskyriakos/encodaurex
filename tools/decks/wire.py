"""Transmit checked stereo QAM groups using the public Cross9 pulse and field tables."""

import struct
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy import signal

CROSS9 = Path(__file__).resolve().parents[1] / "cross9"
sys.path.insert(0, str(CROSS9 / "runtime/frozen"))
import codec
import cross_outer
import physical as p
import radio

GROUP = p.K * p.SIZE
FS = p.FS


def packets(data, edition, first, depth, tag):
    if len(data) != depth * GROUP:
        raise ValueError("Wrong number of transport bytes in block")
    heads = [
        struct.pack(">BIHB", tag, edition, first + g, row)
        for g in range(depth)
        for row in range(p.N)
    ]
    sources = []
    for index, slot in enumerate(cross_outer.source_slots(depth)):
        row = data[index * p.SIZE : (index + 1) * p.SIZE]
        sources.append(row + p.crc(heads[slot] + row))
    source = np.frombuffer(b"".join(sources), np.uint8).reshape(-1, p.SIZE + 4)
    words = p.dot(matrix(depth), source)
    bodies = [h + w.tobytes() for h, w in zip(heads, words, strict=True)]
    return [b + p.crc(b) for b in bodies]


matrix = lru_cache(maxsize=cross_outer.DEPTH)(cross_outer.generator)


def pulse(modem, wire):
    points = modem.fixed.copy()
    points[modem.data] = p.symbols(wire, 4)
    up = np.zeros((modem.ns, 2), complex)
    up[:: modem.sps] = points
    shaped = signal.fftconvolve(up, modem.taps[:, None], mode="same", axes=0)
    oscillator = np.exp(2j * np.pi * modem.fc * np.arange(modem.ns) / FS)
    return (shaped * oscillator[:, None]).real * np.sqrt(2 * modem.sps)


def clock(frames, hz, start=0):
    return np.cos(2 * np.pi * hz * (start + np.arange(frames)) / FS)[:, None]


def cross9_group(pid, bodies):
    first, normal = radio.modems(pid)
    frames = radio.PS[pid]["row_frames"]
    interleaved = codec.layout(codec.encode(bodies))
    slots = []
    for i, bits in enumerate(interleaved):
        wave = pulse(first if i == 0 else normal, np.packbits(bits))
        if len(wave) != frames:
            wave = signal.resample(wave, frames, axis=0)
        slots.append(wave + np.sqrt(0.2) * clock(frames, 1000, i * frames))
    result = np.vstack(slots)
    return result * (0.1 / p.rms(result))
