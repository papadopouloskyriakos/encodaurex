"""Read the EA48-L3-X5 layout and its dependencies on checked S16 groups."""
from bisect import bisect_right
from hashlib import sha256
from itertools import accumulate
from struct import Struct, unpack
import math

RATE = 48000
STRIDE = 47520
ROW = 368
WIDTH = 16 * ROW
HEADER = Struct(">BBII4s4s")
DIRECTORY = Struct(">8sIH")


def token_edges(frames):
    if frames <= 0:
        raise ValueError("Empty programme")
    return list(accumulate(((min(RATE, frames-i)+319)//320
                            for i in range(0, frames, STRIDE)), initial=0))


def group_ranges(rows, stripes):
    if not 0 < rows <= 80 * stripes:
        raise ValueError("Layout exceeds stripe capacity")
    for s in range(stripes):
        first, last = s*rows//stripes, (s+1)*rows//stripes
        for j in range(5):
            yield 2+6*s+j, range(first+j*(last-first)//5, first+(j+1)*(last-first)//5)


def parity(group_data, edition, stripe):
    if len(group_data) != 5 or any(len(b) != WIDTH for b in group_data):
        raise ValueError("Invalid stripe")
    value = 0
    for part in group_data:
        value ^= int.from_bytes(part, "little")
    directory = DIRECTORY.pack(b"EAMXPAR1", edition, stripe)
    directory += b"".join(sha256(b).digest() for b in group_data)
    return value.to_bytes(WIDTH, "little") + directory.ljust(ROW, bytes(1))


def read_rows(get_group, edition, stripes):
    """One erasure can be repaired with four checked neighbours and checked parity."""
    rows = []
    groups = []
    missing = {}
    body_sha = sha256()
    for s in range(stripes):
        start = 2+6*s
        parts = [get_group(g) for g in range(start, start+6)]
        erased = [j for j, part in enumerate(parts[:5]) if part is None]
        if len(erased) > 1 or parts[5] is None:
            raise ValueError(f"Incomplete evidence for stripe {s}")
        for part in parts:
            if part is not None and len(part) != 17*ROW:
                raise ValueError("Invalid checked group length")
        if erased:
            pos, = erased
            value = int.from_bytes(parts[5][:WIDTH], "little")
            for part in parts[:5]:
                if part is not None:
                    value ^= int.from_bytes(part[:WIDTH], "little")
            parts[pos] = value.to_bytes(WIDTH, "little")+bytes(ROW)
            missing[start+pos] = tuple(start+j for j in range(6) if j != pos)
        if parity([p[:WIDTH] for p in parts[:5]], edition, s) != parts[5]:
            raise ValueError(f"Parity or directory mismatch {s}")
        for j, part in enumerate(parts):
            body_sha.update(part)
            if j == 5:
                continue
            if any(part[WIDTH:]):
                raise ValueError("Invalid group padding")
            padded = False
            for offset in range(0, WIDTH, ROW):
                row = part[offset:offset+ROW]
                if not any(row):
                    padded = True
                elif padded:
                    raise ValueError("Nonterminal row padding")
                else:
                    rows.append(row)
                    groups.append(start+j)
    return rows, groups, missing, body_sha.hexdigest()


def segment_requirements(rows, frames):
    edges = token_edges(frames)
    segments = [set() for _ in edges[1:]]
    scales = [None]*len(segments)
    if len(rows) != 3*((edges[-1]+69)//70):
        raise ValueError("Missing layer rows")
    for index, row in enumerate(rows):
        tag, count, ordinal, step, a, b = HEADER.unpack_from(row)
        if (len(row) != ROW or ordinal != index or tag != 0x90+index%3
                or step != index//3*70 or count != min(70, edges[-1]-step)
                or any(row[HEADER.size+5*count:])):
            raise ValueError("Invalid absolute layer ordinal, length, order or padding")
        first = bisect_right(edges, step)-1
        last = bisect_right(edges, step+count-1)-1
        if last > first+1 or (first == last and any(b)):
            raise ValueError("Invalid scale framing")
        for seg, scale in ([(first, a)] if first == last else [(first,a), (last,b)]):
            x, = unpack(">f", scale)
            if not (x > 0 and math.isfinite(x)) or scales[seg] not in (None, scale):
                raise ValueError("Conflicting or missing scale")
            scales[seg] = scale
            segments[seg].add(index)
    if any(not x for x in segments) or not all(scales):
        raise ValueError("Incomplete dependency map")
    return segments, scales


def group_dependencies(row_dependencies, row_group):
    return [tuple(sorted({row_group[i] for i in seg})) for seg in row_dependencies]


def release(deps, clock, repair):
    """Return independent and ordered times with the deciding group for each."""
    independent = []
    ordered = []
    prefix = None
    for seg in deps:
        group_ids = {g for key in seg for g in repair.get(key, (key,))}
        at = max((clock[g], g) for g in group_ids)
        prefix = at if prefix is None else max(at, prefix)
        independent.append(at)
        ordered.append(prefix)
    return independent, ordered
