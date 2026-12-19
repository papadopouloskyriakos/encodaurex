"""Opt-in v2 packets, PCM reacquisition and interleaved erasure correction."""

from __future__ import annotations

import hashlib
import math
import struct
import wave
import zlib
from dataclasses import dataclass
from pathlib import Path

from .modem import (BLOCK_SIZE, CHECKSUM, MAX_PAYLOAD, PCM_SYMBOLS, SAMPLE_RATE,
                    ModemError, Stats, _input, _modulate, _open_pcm, _output)
from .pcm import StereoBuffer
from .timing import Recovery

SYNC = bytes.fromhex("e25ca719f0348bd6")
HEADER = struct.Struct(">BBBB8sIHI")
MANIFEST = struct.Struct(">Q32sB")
VERSION = 2
START, DATA, PARITY, END = range(4)
GROUP_SIZE = 4
SHARD_SIZE = BLOCK_SIZE + CHECKSUM.size
GUARD_FRAMES = 576
TRAIN_SYMBOLS = 64
MAX_PACKETS = 2 * (MAX_PAYLOAD // BLOCK_SIZE) + 16


@dataclass(frozen=True)
class Packet:
    kind: int
    group: int
    slot: int
    sequence: int
    stream: bytes
    body: bytes
    start: float
    end: float


@dataclass(frozen=True)
class Result(Stats):
    repaired_blocks: int
    missing_packets: tuple
    rejected_candidates: int
    arrivals: tuple
    first_packet_seconds: float
    end_record_seconds: float


def schedule(total: int, fec: bool):
    yield START, 0, 0
    yield START, 0, 0
    blocks = (total + BLOCK_SIZE - 1) // BLOCK_SIZE
    groups = (blocks + GROUP_SIZE - 1) // GROUP_SIZE
    for pair in range(0, groups, 2):
        for slot in range(GROUP_SIZE + int(fec)):
            for group in range(pair, min(pair + 2, groups)):
                if slot == GROUP_SIZE:
                    yield PARITY, group, slot
                elif group * GROUP_SIZE + slot < blocks:
                    yield DATA, group, slot
    yield END, 0, 0


def _seal(index: int, block: bytes) -> bytes:
    checksum = zlib.crc32(struct.pack(">IH", index, len(block)) + block)
    return block.ljust(BLOCK_SIZE, b"\0") + CHECKSUM.pack(checksum)


def _unseal(index: int, sealed: bytes, total: int) -> bytes:
    size = min(BLOCK_SIZE, total - index * BLOCK_SIZE)
    if len(sealed) != SHARD_SIZE or size <= 0 or any(sealed[size:BLOCK_SIZE]):
        raise ModemError("invalid reconstructed block or padding")
    block = sealed[:size]
    expected = CHECKSUM.unpack(sealed[-4:])[0]
    if zlib.crc32(struct.pack(">IH", index, size) + block) != expected:
        raise ModemError("reconstructed block CRC mismatch")
    return block


def _xor(shards) -> bytes:
    result = bytearray(SHARD_SIZE)
    for shard in shards:
        if len(shard) != SHARD_SIZE:
            raise ModemError("invalid parity shard length")
        for index, value in enumerate(shard):
            result[index] ^= value
    return bytes(result)


def _write(writer, descriptor, sequence: int, stream: bytes, body: bytes) -> None:
    kind, group, slot = descriptor
    packets = []
    for channel in (0, 1):
        header = HEADER.pack(VERSION, channel, kind, slot, stream, group, len(body), sequence)
        half = body[channel::2]
        if channel and len(body) % 2:
            half += b"\0"
        packets.append(SYNC + header + CHECKSUM.pack(zlib.crc32(header))
                       + half + CHECKSUM.pack(zlib.crc32(header + half)))
    writer.writeframesraw(b"\0" * (GUARD_FRAMES * 4))
    writer.writeframesraw(PCM_SYMBOLS[0][0] * TRAIN_SYMBOLS)
    writer.writeframesraw(_modulate(*packets))


def encode_file(source: Path, destination: Path, fec: bool = True) -> Stats:
    with _input(source) as incoming:
        total = incoming.seek(0, 2)
        if total > MAX_PAYLOAD:
            raise ModemError("payload exceeds the 16 MiB limit")
        incoming.seek(0)
        digest = hashlib.sha256()
        for block in iter(lambda: incoming.read(65536), b""):
            digest.update(block)
        incoming.seek(0)
        manifest = MANIFEST.pack(total, digest.digest(), int(fec))
        stream = digest.digest()[:8]
        pair_number = -1
        shards = {}
        second_digest = hashlib.sha256()
        with _output(destination) as out, wave.open(out, "wb") as writer:
            writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            for sequence, descriptor in enumerate(schedule(total, fec)):
                kind, group, slot = descriptor
                if kind in (START, END):
                    if kind == END and (incoming.read(1) or second_digest.digest() != digest.digest()):
                        raise ModemError("input changed while encoding")
                    body = manifest
                else:
                    if group // 2 != pair_number:
                        pair_number = group // 2
                        shards = {}
                        for index in range(pair_number * 8, min(pair_number * 8 + 8,
                                                               math.ceil(total / BLOCK_SIZE))):
                            size = min(BLOCK_SIZE, total - index * BLOCK_SIZE)
                            block = incoming.read(size)
                            if len(block) != size:
                                raise ModemError("input changed while encoding")
                            second_digest.update(block)
                            shards[index] = _seal(index, block)
                    if kind == DATA:
                        body = shards[group * GROUP_SIZE + slot]
                    else:
                        body = _xor(value for index, value in shards.items()
                                    if index // GROUP_SIZE == group)
                _write(writer, descriptor, sequence, stream, body)
            writer.writeframesraw(b"\0" * (GUARD_FRAMES * 4))
            return Stats(total, writer.getnframes())


class Scanner:
    """Find quiet-to-carrier transitions and independently validate each packet."""

    def __init__(self, reader):
        self.pcm = StereoBuffer(reader)
        self.cursor = 0
        self.rejected = 0
        self.clock = None

    def _onset(self):
        quiet = 0
        while self.cursor + 40 < self.pcm.frames:
            start = self.cursor
            energy = [0.0, 0.0]
            for index in range(start, start + 20):
                for channel, value in enumerate(self.pcm.at(index)):
                    energy[channel] += value * value
            self.cursor += 20
            if max(energy) <= 20 * 512**2:
                quiet += 20
                continue
            if quiet >= 160:
                clock = Recovery.__new__(Recovery)
                clock.pcm = self.pcm
                clock.period = 20.0
                for index in range(max(0, start - 20), start + 20):
                    if min(map(abs, self.pcm.at(index))) > 512 and clock._sustained_carrier(index):
                        clock.position = float(index)
                        self.clock = clock
                        return clock
            quiet = 0
        return None

    def packets(self):
        count = 0
        while True:
            clock = self._onset()
            if clock is None:
                return
            beginning = clock.position
            try:
                for _ in range(TRAIN_SYMBOLS):
                    clock.symbol()
                packet = clock.packet()
                prefixes = packet.read(len(SYNC) + HEADER.size + 4)
                headers = []
                for channel, prefix in enumerate(prefixes):
                    raw = prefix[len(SYNC):-4]
                    if prefix[:len(SYNC)] != SYNC or zlib.crc32(raw) != CHECKSUM.unpack(prefix[-4:])[0]:
                        raise ModemError("v2 sync or header CRC mismatch")
                    version, identity, kind, slot, stream, group, size, sequence = HEADER.unpack(raw)
                    if version != VERSION or identity != channel:
                        raise ModemError("v2 version or channel mismatch")
                    if kind not in (START, DATA, PARITY, END) or slot > 4 or sequence >= MAX_PACKETS:
                        raise ModemError("invalid v2 packet header")
                    if size != (MANIFEST.size if kind in (START, END) else SHARD_SIZE):
                        raise ModemError("invalid v2 body length")
                    headers.append((kind, slot, stream, group, size, sequence))
                if headers[0] != headers[1]:
                    raise ModemError("v2 channel headers disagree")
                kind, slot, stream, group, size, sequence = headers[0]
                halves = []
                for prefix, checked in zip(prefixes, packet.read((size + 1) // 2 + 4)):
                    body = checked[:-4]
                    if zlib.crc32(prefix[len(SYNC):-4] + body) != CHECKSUM.unpack(checked[-4:])[0]:
                        raise ModemError("v2 packet CRC mismatch")
                    halves.append(body)
                if size % 2 and halves[1][-1] != 0:
                    raise ModemError("v2 padding mismatch")
                body = bytearray(size)
                body[::2] = halves[0]
                body[1::2] = halves[1][:size // 2]
                result = Packet(kind, group, slot, sequence, stream, bytes(body),
                                beginning / SAMPLE_RATE, clock.position / SAMPLE_RATE)
            except ModemError:
                self.rejected += 1
                self.cursor = max(self.cursor, math.ceil(clock.position))
                continue
            self.cursor = math.ceil(clock.position)
            count += 1
            if count > MAX_PACKETS:
                raise ModemError("too many v2 packets")
            yield result


def scan_file(source: Path) -> dict:
    with _input(source) as incoming, _open_pcm(incoming) as reader:
        scanner = Scanner(reader)
        events = [{"sequence": p.sequence, "kind": p.kind, "group": p.group,
                   "slot": p.slot, "start": p.start, "end": p.end}
                  for p in scanner.packets()]
        return {"packets": events, "rejected_candidates": scanner.rejected,
                "audio_frames": reader.getnframes(), "complete_payload_verified": False}


def _finish(clock) -> None:
    if clock.pcm.frames < clock.position - 2:
        raise ModemError("truncated final v2 symbol")
    if clock.pcm.frames > clock.position + SAMPLE_RATE // 4:
        raise ModemError("v2 trailing PCM exceeds 250 ms")
    start = max(0, math.ceil(clock.position) + 1)
    for offset in range(start, clock.pcm.frames, 20):
        values = [value for index in range(offset, min(offset + 20, clock.pcm.frames))
                  for value in clock.pcm.at(index)]
        if sum(value * value for value in values) > len(values) * 512**2:
            raise ModemError("unexpected signal after v2 end")


def decode_file(source: Path, destination: Path) -> Result:
    with _input(source) as incoming, _open_pcm(incoming) as reader, _output(destination) as out:
        scanner = Scanner(reader)
        manifest = None
        expected = []
        last_sequence = -1
        observed = set()
        pair_number = 0
        pending = {}
        arrivals = []
        digest = hashlib.sha256()
        written = repaired = 0
        total = 0
        fec = False
        first_packet = None

        def flush_pair():
            nonlocal repaired, written
            blocks = (total + BLOCK_SIZE - 1) // BLOCK_SIZE
            for group in range(pair_number * 2, min(pair_number * 2 + 2,
                                                   (blocks + GROUP_SIZE - 1) // GROUP_SIZE)):
                count = min(GROUP_SIZE, blocks - group * GROUP_SIZE)
                received = pending.get(group, {})
                missing = [slot for slot in range(count) if slot not in received]
                recovered_slot = None
                if missing:
                    if not fec or len(missing) != 1 or GROUP_SIZE not in received:
                        raise ModemError(f"unrecoverable v2 group {group}, missing data slots {missing}")
                    recovered_slot = missing[0]
                    sealed = _xor(value[0] for value in received.values())
                    when = max(value[1] for value in received.values())
                    received[recovered_slot] = sealed, when
                    repaired += 1
                if fec and GROUP_SIZE in received:
                    if _xor(received[slot][0] for slot in range(count)) != received[GROUP_SIZE][0]:
                        raise ModemError("v2 parity disagrees with data")
                for slot in range(count):
                    index = group * GROUP_SIZE + slot
                    sealed, when = received[slot]
                    block = _unseal(index, sealed, total)
                    out.write(block)
                    digest.update(block)
                    arrivals.append({"block": index, "offset": written, "bytes": len(block),
                                     "seconds": when, "reconstructed": slot == recovered_slot})
                    written += len(block)

        for packet in scanner.packets():
            if first_packet is None:
                first_packet = packet.end
            if manifest is None:
                if packet.kind != START or packet.sequence not in (0, 1):
                    raise ModemError("missing valid v2 start manifest")
                total, expected_digest, mode = MANIFEST.unpack(packet.body)
                if total > MAX_PAYLOAD or mode not in (0, 1):
                    raise ModemError("invalid v2 manifest bounds")
                if packet.stream != expected_digest[:8]:
                    raise ModemError("v2 stream identity mismatch")
                fec = bool(mode)
                manifest = packet.body
                expected = list(schedule(total, fec))
            if packet.sequence <= last_sequence or packet.sequence >= len(expected):
                raise ModemError("duplicate or out-of-order v2 packet")
            if (packet.kind, packet.group, packet.slot) != expected[packet.sequence]:
                raise ModemError("v2 packet does not match manifest schedule")
            if packet.stream != expected_digest[:8]:
                raise ModemError("mixed v2 streams")
            last_sequence = packet.sequence
            observed.add(packet.sequence)
            if packet.kind in (START, END):
                if packet.body != manifest:
                    raise ModemError("v2 manifest or end disagreement")
                if packet.kind == START:
                    continue
                flush_pair()
                if written != total or digest.digest() != expected_digest:
                    raise ModemError("v2 total length or end-to-end SHA-256 mismatch")
                _finish(scanner.clock)
                return Result(total, reader.getnframes(), repaired,
                              tuple(sorted(set(range(len(expected))) - observed)),
                              scanner.rejected, tuple(arrivals), first_packet, packet.end)
            if packet.group // 2 < pair_number:
                raise ModemError("v2 group order mismatch")
            while packet.group // 2 > pair_number:
                flush_pair()
                pending = {}
                pair_number += 1
            received = pending.setdefault(packet.group, {})
            if packet.slot in received:
                raise ModemError("duplicate v2 shard")
            received[packet.slot] = packet.body, packet.end
        raise ModemError("missing verified v2 end record")
