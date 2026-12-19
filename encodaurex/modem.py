"""Stereo DQPSK framing with bounded packets and checked file output."""

from __future__ import annotations

import array
import io
import math
import os
import struct
import sys
import tempfile
import wave
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

SAMPLE_RATE = 48_000
SYMBOL_RATE = 2_400
SAMPLES_PER_SYMBOL = SAMPLE_RATE // SYMBOL_RATE
CARRIER_HZ = 4_800
AMPLITUDE = 8_192
MIN_AMPLITUDE = 64
BLOCK_SIZE = 1_024
MAX_PAYLOAD = 16 * 1024 * 1024
SYNC = bytes.fromhex("d391c5a76e28b04f")
VERSION = 1
DATA = 0
END = 1
HEADER = struct.Struct(">BBBIH")
CHECKSUM = struct.Struct(">I")
END_RECORD = struct.Struct(">QI")
PHASE_STEP = (0, 1, 3, 2)
COS = tuple(math.cos(2 * math.pi * CARRIER_HZ * i / SAMPLE_RATE)
            for i in range(SAMPLES_PER_SYMBOL))
SIN = tuple(math.sin(2 * math.pi * CARRIER_HZ * i / SAMPLE_RATE)
            for i in range(SAMPLES_PER_SYMBOL))
WAVES = tuple(tuple(round(AMPLITUDE * math.cos(
    2 * math.pi * CARRIER_HZ * i / SAMPLE_RATE + phase * math.pi / 2))
    for i in range(SAMPLES_PER_SYMBOL)) for phase in range(4))
PCM_SYMBOLS = tuple(tuple(struct.pack(
    "<40h", *(value for pair in zip(left, right) for value in pair))
    for right in WAVES) for left in WAVES)


class ModemError(ValueError):
    """The input cannot be represented or verified by this protocol."""


@dataclass(frozen=True)
class Stats:
    payload_bytes: int
    audio_frames: int

    @property
    def duration(self) -> float:
        return self.audio_frames / SAMPLE_RATE

    @property
    def payload_kbit_s(self) -> float:
        return self.payload_bytes * 8 / self.duration / 1000


@contextmanager
def _output(destination: Path) -> Iterator[BinaryIO]:
    """Publish a complete file atomically, without replacing an existing path."""
    if os.path.lexists(destination):
        raise FileExistsError(f"output already exists: {destination}")
    with tempfile.NamedTemporaryFile(
        dir=destination.parent, prefix=f".{destination.name}.", delete=False
    ) as target:
        temporary = Path(target.name)
        try:
            yield target
            target.flush()
            os.fsync(target.fileno())
            os.link(temporary, destination)
        finally:
            temporary.unlink()


def _input(source: Path) -> BinaryIO:
    if not source.is_file():
        raise ModemError("input must be a regular file")
    return source.open("rb")


def _packet(channel: int, sequence: int, kind: int, length: int, body: bytes) -> bytes:
    header = HEADER.pack(VERSION, channel, kind, sequence, length)
    return SYNC + header + body + CHECKSUM.pack(zlib.crc32(header + body))


def _modulate(left: bytes, right: bytes) -> bytes:
    phases = [0, 0]
    pcm = bytearray(PCM_SYMBOLS[0][0])
    for pair in zip(left, right):
        for shift in (6, 4, 2, 0):
            for channel in (0, 1):
                phases[channel] = (phases[channel] + PHASE_STEP[
                    (pair[channel] >> shift) & 3]) % 4
            pcm.extend(PCM_SYMBOLS[phases[0]][phases[1]])
    return bytes(pcm)


def _write_packet(writer: wave.Wave_write, sequence: int, kind: int,
                  length: int, bodies: tuple[bytes, bytes]) -> None:
    packets = tuple(_packet(channel, sequence, kind, length, bodies[channel])
                    for channel in (0, 1))
    writer.writeframesraw(_modulate(*packets))


def _encode(source: BinaryIO, target: BinaryIO) -> Stats:
    total = checksum = sequence = 0
    with wave.open(target, "wb") as writer:
        writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        while True:
            block = source.read(BLOCK_SIZE)
            if not block:
                break
            total += len(block)
            if total > MAX_PAYLOAD:
                raise ModemError("payload exceeds the 16 MiB limit")
            checksum = zlib.crc32(block, checksum)
            left = block[::2]
            right = block[1::2] + (b"\0" if len(block) % 2 else b"")
            _write_packet(writer, sequence, DATA, len(block), (left, right))
            sequence += 1
        end = END_RECORD.pack(total, checksum)
        _write_packet(writer, sequence, END, 0, (end, end))
        return Stats(total, writer.getnframes())


def _read_pcm(reader: wave.Wave_read, frames: int) -> array.array:
    pcm = reader.readframes(frames)
    if len(pcm) != frames * 4:
        raise ModemError("truncated PCM or missing end record")
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _correlate(samples: array.array, offset: int, channel: int) -> complex:
    values = samples[offset + channel:offset + 2 * SAMPLES_PER_SYMBOL:2]
    signal = complex(sum(value * weight for value, weight in zip(values, COS)),
                     -sum(value * weight for value, weight in zip(values, SIN)))
    if abs(signal) < MIN_AMPLITUDE * SAMPLES_PER_SYMBOL / 2:
        raise ModemError(f"missing or weak signal on channel {channel}")
    return signal


class _PacketReader:
    def __init__(self, reader: wave.Wave_read):
        self.reader = reader
        reference = _read_pcm(reader, SAMPLES_PER_SYMBOL)
        self.previous = [_correlate(reference, 0, channel) for channel in (0, 1)]

    def read(self, size: int) -> tuple[bytes, bytes]:
        samples = _read_pcm(self.reader, size * 4 * SAMPLES_PER_SYMBOL)
        result = [bytearray(), bytearray()]
        values = [0, 0]
        for symbol in range(size * 4):
            for channel in (0, 1):
                signal = _correlate(samples, symbol * 2 * SAMPLES_PER_SYMBOL, channel)
                delta = signal * self.previous[channel].conjugate()
                if abs(delta.real) >= abs(delta.imag):
                    phase = 0 if delta.real >= 0 else 2
                else:
                    phase = 1 if delta.imag >= 0 else 3
                values[channel] = (values[channel] << 2) | PHASE_STEP[phase]
                self.previous[channel] = signal
            if symbol % 4 == 3:
                for channel in (0, 1):
                    result[channel].append(values[channel])
                    values[channel] = 0
        return bytes(result[0]), bytes(result[1])


def _open_pcm(source: BinaryIO) -> wave.Wave_read:
    container = source.read(12)
    if len(container) != 12 or container[:4] != b"RIFF" or container[8:] != b"WAVE":
        raise ModemError("expected a RIFF WAV file")
    if source.seek(0, os.SEEK_END) != struct.unpack_from("<I", container, 4)[0] + 8:
        raise ModemError("truncated WAV or incorrect RIFF size")
    source.seek(0)
    try:
        reader = wave.open(source, "rb")
    except RuntimeError as error:
        raise ModemError("malformed or unsupported WAV") from error
    if (reader.getnchannels(), reader.getsampwidth(), reader.getframerate(),
            reader.getcomptype()) != (2, 2, SAMPLE_RATE, "NONE"):
        reader.close()
        raise ModemError("expected 48 kHz, 16-bit, stereo PCM")
    return reader


def _decode(source: BinaryIO, target: BinaryIO, recover: bool = False) -> Stats:
    total = checksum = sequence = 0
    short_block = False
    with _open_pcm(source) as reader:
        frames = reader.getnframes()
        if not frames or (not recover and frames % SAMPLES_PER_SYMBOL):
            raise ModemError("PCM must contain whole, aligned symbols")
        clock = None
        if recover:
            from .timing import Recovery
            clock = Recovery(reader)
        while True:
            packet = clock.packet() if clock else _PacketReader(reader)
            prefixes = packet.read(len(SYNC) + HEADER.size)
            headers = []
            for channel, prefix in enumerate(prefixes):
                if prefix[:len(SYNC)] != SYNC:
                    raise ModemError("synchronization preamble mismatch")
                header = HEADER.unpack(prefix[len(SYNC):])
                version, identity, kind, number, length = header
                if version != VERSION:
                    raise ModemError("unsupported protocol version")
                if identity != channel:
                    raise ModemError("channel identity mismatch: swapped or duplicated channels")
                if number != sequence:
                    raise ModemError("packet sequence mismatch")
                if kind not in (DATA, END):
                    raise ModemError("unknown packet kind")
                if (kind == DATA and not 1 <= length <= BLOCK_SIZE) or (kind == END and length):
                    raise ModemError("invalid packet length")
                headers.append((kind, number, length))
            if headers[0] != headers[1]:
                raise ModemError("channel headers disagree")
            kind, number, length = headers[0]
            if kind == DATA and (short_block or total + length > MAX_PAYLOAD):
                raise ModemError("invalid block order or payload exceeds the 16 MiB limit")
            body_size = (length + 1) // 2 if kind == DATA else END_RECORD.size
            bodies = []
            for prefix, checked in zip(prefixes, packet.read(body_size + CHECKSUM.size)):
                body = checked[:-CHECKSUM.size]
                expected = CHECKSUM.unpack(checked[-CHECKSUM.size:])[0]
                if zlib.crc32(prefix[len(SYNC):] + body) != expected:
                    raise ModemError("packet CRC-32 mismatch")
                bodies.append(body)
            if kind == END:
                end = END_RECORD.pack(total, checksum)
                if bodies != [end, end]:
                    raise ModemError("end record length or payload CRC-32 mismatch")
                if clock:
                    clock.finish()
                elif reader.tell() != frames or reader.readframes(1):
                    raise ModemError("unexpected PCM after end record")
                return Stats(total, frames)
            if length % 2 and bodies[1][-1] != 0:
                raise ModemError("nonzero right-channel padding")
            block = bytearray(length)
            block[::2] = bodies[0]
            block[1::2] = bodies[1][:length // 2]
            target.write(block)
            total += length
            checksum = zlib.crc32(block, checksum)
            sequence += 1
            short_block = length < BLOCK_SIZE


def encode_file(source: Path, destination: Path) -> Stats:
    with _input(source) as payload:
        if os.fstat(payload.fileno()).st_size > MAX_PAYLOAD:
            raise ModemError("payload exceeds the 16 MiB limit")
        with _output(destination) as target:
            return _encode(payload, target)


def decode_file(source: Path, destination: Path, recover: bool = False) -> Stats:
    with _input(source) as pcm, _output(destination) as target:
        try:
            return _decode(pcm, target, recover)
        except (wave.Error, EOFError, struct.error) as error:
            raise ModemError("malformed or unsupported WAV") from error


def demo_file(destination: Path) -> Stats:
    payload = bytes((i * 73 + (i // 251) * 19 + 90) % 256 for i in range(4097))
    with _output(destination) as pcm:
        _encode(io.BytesIO(payload), pcm)
        pcm.flush()
        pcm.seek(0)
        with tempfile.TemporaryFile() as recovered:
            stats = _decode(pcm, recovered)
            recovered.seek(0)
            if recovered.read() != payload:
                raise ModemError("demo recovered bytes do not match the source")
        return stats


def calibrate_file(destination: Path) -> int:
    """Write one second each of left, right, and both; never play audio."""
    with _output(destination) as target, wave.open(target, "wb") as writer:
        writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for enabled in ((True, False), (False, True), (True, True)):
            for start in range(0, SAMPLE_RATE, 480):
                samples = []
                for i in range(start, start + 480):
                    ramp = min(i, SAMPLE_RATE - 1 - i, 480) / 480
                    for active, frequency in zip(enabled, (1000, 1500)):
                        samples.append(round(AMPLITUDE * ramp * math.sin(
                            2 * math.pi * frequency * i / SAMPLE_RATE)) if active else 0)
                writer.writeframesraw(struct.pack("<960h", *samples))
        return writer.getnframes()
