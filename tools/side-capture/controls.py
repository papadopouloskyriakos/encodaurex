"""Observe edition controls on the growing independent stereo PCM mirror."""
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import sys
import time

for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[variable] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cross9" / "runtime" / "frozen"))
import numpy as np
import clock_rx as receiver
from plan import FS

N = 17 * 368
from radio import HEADER

TAIL = 300000
FIELDS = ("event", "role", "slot_zero_based", "visit", "profile", "first_gid", "groups")


def kit(directory, edition):
    manifest = json.loads((directory / "manifest.json").read_bytes())
    seal = json.loads((directory / "master-receipt.json").read_bytes())
    body = (directory / "control-source.bin").read_bytes()
    events = manifest["events"]
    if (manifest["edition"] != edition or seal["edition"] != edition or
        hashlib.sha256(body).hexdigest() != seal["control_source_sha256"] or
        len(body) != len(events) * N or [e["event"] for e in events] != list(range(len(events))) or
        [(e["control_gid"], e["visit"]) for e in events if e["role"] == "END"] != [(60017, 0), (60018, 1)]):
        raise ValueError("invalid Cross9 control inventory for this edition")
    for i in range(0, len(body), 368):
        if body[i:i+8] != b"EAWIDE01" or body[i+HEADER.size:i+HEADER.size+8] != b"EACG0901":
            raise ValueError("wrong control format")
    return manifest, [hashlib.sha256(body[i:i+N]).hexdigest() for i in range(0, len(body), N)]


def observe(raw, directory, edition, log, closed):
    manifest, digests = kit(directory, edition)
    events = manifest["events"]
    receiver.rx.SCALE = float(1 << 31)
    with raw.open("rb") as source, log.open("x") as out:
        header = source.read(44)
        if (len(header) != 44 or header[:4] != b"RIFF" or header[8:16] != b"WAVEfmt " or
            header[36:40] != b"data" or struct.unpack_from("<IHHIIHH", header, 16) != (16, 1, 2, FS, FS*8, 8, 32)):
            raise ValueError("expected stereo S32_LE PCM at 48 kHz")
        def emit(kind, **fields):
            event = dict(kind=kind, edition=edition, unix_ns=time.time_ns(), **fields)
            print(json.dumps(event, allow_nan=False), file=out, flush=True)
            os.fsync(out.fileno())
            print(json.dumps(event, allow_nan=False), flush=True)
        seen, ambiguous = {}, set()
        cursor = 0
        step, padding, lookahead = 3*FS, FS//4, math.ceil(2.55*FS/.96)
        emit("ready")
        while True:
            saved = (os.fstat(source.fileno()).st_size - 44) // 8
            complete = closed.is_file()
            stop = min(cursor + step, saved if complete else saved-lookahead)
            if stop > cursor and (stop == cursor + step or complete):
                start = max(0, cursor-padding)
                source.seek(44+8*start)
                samples = np.frombuffer(source.read(8*(min(stop+lookahead, saved)-start)), dtype="<i4").reshape(-1, 2)
                receiver.chirp_locator.PCM = samples
                for tag in receiver.wide_headers.fine_tags(samples[:stop-start+padding]):
                    local, speed, _ = tag
                    pos = start+local
                    if not cursor <= pos < stop:
                        continue
                    hit = receiver.header_at_chirp(tag)
                    if not hit:
                        continue
                    header, group = hit["header"], hit["control"]
                    index = header["event"]
                    if not 0 <= index < len(events):
                        continue
                    event = events[index]
                    rows = group["sources"]
                    if (header["edition"] != edition or header.get("outer") != "EACG0901" or
                        group["gid"] != event["control_gid"] or header["source_sha256"] != manifest["source_sha256"] or
                        any(header[k] != event[k] for k in FIELDS) or set(rows) != {str(i) for i in range(17)}):
                        continue
                    digest = hashlib.sha256(b"".join(bytes.fromhex(rows[str(i)]) for i in range(17))).hexdigest()
                    if digest != digests[index]:
                        continue
                    if index in seen:
                        if abs(pos-seen[index]["tag_frame"]) > padding:
                            ambiguous.add(index)
                            emit("duplicate_control", event=index, tag_frame=pos)
                        continue
                    record = dict(event=index, role=event["role"], gid=group["gid"], tag_frame=pos,
                                  control_end=start+group["end"], speed=speed, control_sha256=digest)
                    seen[index] = record
                    emit("control", **record)
                cursor = stop
            if 17 in seen and 18 in seen and ambiguous.isdisjoint((17, 18)):
                a, b = seen[17], seen[18]
                distance = b["tag_frame"] - a["tag_frame"]
                nominal = events[18]["tag_frame"] - events[17]["tag_frame"]
                need = b["control_end"] + TAIL
                if (a["control_end"] < b["tag_frame"] and .957 <= nominal/distance <= 1.043
                        and need <= saved):
                    os.fsync(source.fileno())
                    proof = dict(end_control_gids=[a["gid"], b["gid"]], end_frames=[a["control_end"], b["control_end"]],
                                 archived_through_this_frame=need, saved_frames=saved)
                    emit("both_ends_and_tail", **proof)
                    return proof
            if complete and stop <= cursor and cursor >= saved:
                emit("closed_without_verified_tail", saved_frames=saved)
                return None
            if stop < cursor+step and not complete:
                time.sleep(.1)
