"""EACG0901 systematic nine-group erasure repair."""
from functools import lru_cache
import struct
import numpy as np
import physical as p
CONTROL_EXTENSION=b'EACG0901'
DATA_TAG=0x59
DEPTH=9
ROW_HEADER=struct.Struct('>BIHB')

def head(edition, gid, row):
    return ROW_HEADER.pack(DATA_TAG, edition, gid, row)

def source_slots(depth):
    return [i for i in range(depth * p.N) if i % p.N < p.K]

def generator(depth):
    if not 1 <= depth <= DEPTH:
        raise ValueError('Invalid RS block depth')
    n, k = depth * p.N, depth * p.K
    v = p.EXP[np.outer(np.arange(n), np.arange(k)) % 255]
    systematic = p.solve(v[:k].T, v.T).T
    data = iter(range(k))
    parity = iter(range(k, n))
    return systematic[[next(data) if i % p.N < p.K else next(parity) for i in range(n)]]

def inspect_packet(packet, edition, group, row):
    if (len(packet) != 384 or not 0 <= row < p.N or packet[:8] != head(edition, group, row)
            or p.crc(packet[:-4]) != packet[-4:]):
        raise ValueError('Wrong packet identity or CRC')
    if row < p.K and p.crc(packet[:-8]) != packet[-8:-4]:
        raise ValueError('Bad source CRC')
    return packet[8:-4]

def decode_block(received, edition, first, depth):
    """Return only independently checked source rows, keyed by absolute source row."""
    words = {}
    for slot, packet in received.items():
        if not 0 <= slot < depth * p.N:
            raise ValueError('Slot outside outer block')
        g, r = divmod(slot, p.N)
        words[slot] = inspect_packet(packet, edition, first+g, r)
    slots = source_slots(depth)
    source_words = {s: words[s] for s in slots if s in words}
    if len(words) >= len(slots):
        chosen = sorted(words)
        matrix = generator(depth)
        data = np.frombuffer(b''.join(words[s] for s in chosen), np.uint8).reshape(len(chosen), p.SIZE+4)
        raw = p.solve(matrix[chosen[:len(slots)]], data[:len(slots)])
        if not np.array_equal(p.dot(matrix[chosen], raw), data):
            raise ValueError('Outer parity inconsistent')
        source_words = {s: w.tobytes() for s, w in zip(slots, raw, strict=True)}
    output = {}
    for slot, word in source_words.items():
        g, r = divmod(slot, p.N)
        payload = word[:-4]
        if p.crc(head(edition, first+g, r) + payload) != word[-4:]:
            raise ValueError('Reconstructed source CRC mismatch')
        output[(first+g)*p.K+r] = payload
    return output
