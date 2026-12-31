#!/usr/bin/env python3
"""Receive ordered Cross9 music rows from an advancing 48 kHz stereo S32 WAV."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import struct
import sys
import time

import recover_adc as r1
from cross_outer import DEPTH, decode_block, generator, inspect_packet, source_slots
from dsp import cc, fb, np
import physical
from probe_search import tags

FS = 48000
WIRE = cc.five_receive
HEADER_FRAMES = 44
PROBE = WIRE.HALVES
GROUP = 20 * 3432
STEP = GROUP + PROBE + 2 * WIRE.WIDE_GUARD
ROWS = 17
parity_matrix = lru_cache(maxsize=DEPTH)(generator)


def checked_block(packets, edition, first, depth):
    """Use the received source directly when every systematic slot is present."""
    if not 1 <= depth <= DEPTH:
        raise ValueError('Invalid RS block depth')
    sources = source_slots(depth)
    if any(slot not in packets for slot in sources):
        return decode_block(packets, edition, first, depth)

    words = {}
    parity = []
    for slot, packet in packets.items():
        if not 0 <= slot < depth * physical.N:
            raise ValueError('Slot outside outer block')
        group, row = divmod(slot, physical.N)
        words[slot] = inspect_packet(packet, edition, first + group, row)
        if row >= physical.K:
            parity.append(slot)
    if parity:
        source = np.frombuffer(b''.join(words[i] for i in sources), dtype=np.uint8)
        source = source.reshape(len(sources), physical.SIZE + 4)
        expected = physical.dot(parity_matrix(depth)[parity], source)
        if expected.tobytes() != b''.join(words[i] for i in parity):
            raise ValueError('Outer parity inconsistent')
    return {first * physical.K + i: words[slot][:-4] for i, slot in enumerate(sources)}


class Capture:
    """Random access to bounded past windows; a future read waits for the ADC clock."""
    def __init__(self, args):
        self.file = args.wav.open('rb')
        self.paced = args.paced
        self.closed_flag = args.closed_flag
        header = self.file.read(HEADER_FRAMES)
        if (len(header) != HEADER_FRAMES or header[:4] != b'RIFF'
                or header[8:16] != b'WAVEfmt ' or header[36:40] != b'data'
                or struct.unpack_from('<IHHIIHH', header, 16) != (16, 1, 2, FS, 8*FS, 8, 32)):
            raise ValueError('expected canonical PCM WAV header, stereo 48 kHz S32_LE')
        self.data_bytes = int.from_bytes(header[40:44], 'little')
        if self.closed_flag is None and self.data_bytes != os.fstat(self.file.fileno()).st_size-HEADER_FRAMES:
            raise ValueError('closed WAV lengths disagree')
        self.first = args.start_frame
        self.limit = args.stop_frame
        self.t0 = time.monotonic()
        self.through = self.first
        self.max_lag = 0.
        self.max_lag_limit = args.max_lag
        self.idle = args.input_timeout
        self.eof = False

    def saved(self):
        return (os.fstat(self.file.fileno()).st_size-HEADER_FRAMES)//8

    def window(self, lo, hi):
        if not 0 <= lo <= hi or hi-lo > 4*FS:
            raise ValueError('invalid receive window')
        if self.limit is not None:
            hi = min(hi, self.limit)
        last = self.saved()
        deadline = time.monotonic()+self.idle
        while self.closed_flag is not None and last < hi and not self.closed_flag.exists():
            time.sleep(.025)
            current = self.saved()
            if current < last:
                raise ValueError('capture truncated while receiving')
            if current != last:
                deadline = time.monotonic()+self.idle
            if time.monotonic() > deadline:
                raise TimeoutError('growing input stopped')
            last = current
        hi = min(hi, last)
        if self.paced:
            delay = self.t0 + (hi-self.first)/FS-time.monotonic()
            if delay > 0:
                time.sleep(delay)
        self.through = max(self.through, hi)
        if self.closed_flag or self.paced:
            produced = last if self.closed_flag else min(last, self.first+(time.monotonic()-self.t0)*FS)
            lag = max(0., (produced-self.through)/FS)
            self.max_lag = max(self.max_lag, lag)
            if lag > self.max_lag_limit:
                raise TimeoutError(f'receiver fell {lag:.2f} s behind input')
        self.eof = ((self.limit is not None and hi >= self.limit)
                    or (hi == last and (not self.closed_flag or self.closed_flag.exists())))
        self.file.seek(HEADER_FRAMES+8*lo)
        count = max(0, hi-lo)
        data = self.file.read(8*count)
        if len(data) != 8*count:
            raise IOError('short PCM read')
        return np.frombuffer(data, dtype='<i4').reshape((-1, 2))


def controls(cap, cursor, edition):
    # Each tile owns tag starts in its half-open interval, with enough right context.
    while True:
        stop = cursor+FS
        left = max(0, cursor-512)
        # The protected tag bank decimates by eight on the original ADC grid.
        left -= left % 8
        raw = cap.window(left, stop+FS//5)
        tile_end = left+len(raw)
        for local, speed, score in tags(raw, wide=False):
            pos = left+local
            if not cursor <= pos < stop:
                continue
            raw_control = cap.window(pos, pos+round(2.47*FS/speed))
            cc.chirp_locator.PCM = raw_control
            record = cc.header_at_chirp((0, speed, score))
            if record and record['header']['edition'] == edition and record['header'].get('outer') == 'EACG0901':
                record['tag_frame'] = pos
                record['control']['end'] += pos
                return record
        if tile_end <= stop and cap.eof:
            return None
        cursor = stop


def find_probe(cap, predicted, speed, origin):
    for radius in (8000, round(.32*STEP)):
        lo = max(0, round(predicted)-radius)
        # Keep the factor-two probe filter on one sample phase for this allocation.
        lo = max(0, lo - (lo-origin) % 2)
        raw = cap.window(lo, round(predicted)+radius+round(PROBE/.94))
        hits = [(p+lo, s, q) for p, s, q in tags(raw, wide=True)
                if abs(p+lo-predicted) <= radius]
        if hits:
            return max(hits, key=lambda h:h[2])
    return round(predicted), speed, None


def demod(args, method, seed):
    h, raw, pos, lo, hi, probe_speed, strength, spacing = args
    r1.PCM = fb.pcm = raw
    fb.rx.SCALE = 2**31
    local = None if strength is None else (pos, probe_speed, strength)
    _, _, rec, metrics = r1.attempt(((h,lo,hi,pos,local),spacing,method,seed), streaming=True)
    return ({int(i): bytes.fromhex(word) for i,word in rec['packets'].items()} if rec else {}), metrics['cpu_s']


class Releases:
    def __init__(self, out, cap, edition, log):
        self.out, self.cap, self.edition, self.log = out, cap, edition, log
        self.digest = hashlib.sha256()
        self.next_gid = 0
        self.complete = True
        self.count = self.total_checked = self.blocks = 0
        self.worker_cpu = 0.
        self.pending_block = None

    def event(self, **obj):
        obj.update(edition=self.edition, adc_ready_frame=self.cap.through,
                   wall_s=round(time.monotonic()-self.cap.t0, 6))
        line = json.dumps(obj, allow_nan=False, separators=(',', ':'))
        self.log.write(line+'\n')
        self.log.flush()
        print(line, flush=True)

    def group(self, gid, rows, checked, policy):
        if gid != self.next_gid or len(rows) not in (0, ROWS):
            raise ValueError('non-contiguous stream release')
        self.next_gid += 1
        payload = dict(first_gid=gid, groups=1, first_row=gid*ROWS, source_rows=ROWS,
                       complete=bool(rows), checked=checked, policy=policy)
        if rows:
            data = b''.join(rows)
            if len(data) != ROWS*368 or any(int.from_bytes(row[:2], 'big') != gid*ROWS+i for i,row in enumerate(rows)):
                raise ValueError('music source-row lengths or ordered indices disagree')
            name = f'group-{gid:05d}.bin'
            with (self.out/name).open('xb') as fh:
                fh.write(data)
            self.digest.update(data)
            self.count += len(data)
            payload['file'] = name
        else:
            self.complete = False
        self.event(**payload)

    def flush(self):
        if self.pending_block is not None:
            _, finish = self.pending_block
            self.pending_block = None
            finish()

    def block(self, pool, jobs, first_gid):
        pending = []
        results = {}
        cached = []
        def accept(index):
            words, cpu = pending[index].result()
            self.worker_cpu += cpu
            results[index] = words
            while first_gid <= self.next_gid < first_gid+len(results):
                g = self.next_gid
                words = results[g-first_gid]
                if any(i not in words for i in range(ROWS)):
                    break
                data = [inspect_packet(words[i], self.edition, g, i)[:-4] for i in range(ROWS)]
                self.group(g, data, len(words), 'systematic')
        for job in jobs:
            cached.append(job)
            pending.append(pool.submit(demod, job, 'pooled', {}))
            # Start at most three groups of the next block while the previous
            # workers finish. Publication and outer repair remain in tape order.
            if self.pending_block is not None:
                prior, _ = self.pending_block
                if len(pending) < 3 and not all(f.done() for f in prior):
                    continue
                self.flush()
            while len(results)<len(pending) and pending[len(results)].done():
                accept(len(results))
        self.flush()

        def finish():
            while len(results)<len(pending):
                accept(len(results))
            self.repair(pool, cached, results, first_gid)

        self.pending_block = pending, finish

    def repair(self, pool, cached, results, first_gid):
        depth = len(cached)
        if not depth:
            return
        for method in ('legacy-chirp', 'legacy-spacing'):
            if sum(map(len, results.values())) >= ROWS*depth:
                break
            retry = [(i,pool.submit(demod,j,method,results[i]))
                     for i,j in enumerate(cached) if len(results[i])<20]
            for i,f in retry:
                words,cpu = f.result()
                if any(words.get(k) != v for k,v in results[i].items()):
                    raise ValueError('checked packet conflict')
                results[i] = words
                self.worker_cpu += cpu
        packets = {i*20+k:w for i,words in results.items() for k,w in words.items()}
        rows = checked_block(packets, self.edition, first_gid, depth)
        for gid in range(self.next_gid, first_gid+depth):
            ids = range(gid*ROWS,(gid+1)*ROWS)
            data = [rows[i] for i in ids] if all(i in rows for i in ids) else []
            self.group(gid, data, len(results[gid-first_gid]), 'block')
        self.total_checked += len(packets)
        self.blocks += 1


def allocation(cap, rec, release, pool):
    header = rec['header']
    origin = rec['control']['end']
    if not header['groups']:
        return origin
    if header['profile'] != 6:
        raise ValueError('unsupported music profile')
    speed = 1 + rec['control_stats']['speed_fraction_p05_p50_p95'][1]
    current = find_probe(cap, origin+(WIRE.GUARD+WIRE.WIDE_GUARD)/speed, speed, origin)
    prev = None
    hi = origin
    for first in range(0, header['groups'], DEPTH):
        def jobs():
            nonlocal current, prev, hi, speed
            for i in range(first, min(first+DEPTH,header['groups'])):
                pos, probe_speed, strength = current
                nxt = None
                if i+1 < header['groups']:
                    nxt = find_probe(cap, pos+STEP/speed, speed, origin)
                left = prev if prev is not None else pos
                right = nxt[0] if nxt is not None else pos
                intervals = int(prev is not None)+int(nxt is not None)
                spacing = STEP*intervals/(right-left) if right>left else speed
                ds = STEP/(right-pos) if right>pos else spacing
                ds = min(1.05, max(.95, ds))
                if not .94 <= spacing <= 1.06:
                    spacing = probe_speed
                speed = spacing
                lo = max(origin, round(pos+(PROBE+WIRE.WIDE_GUARD)/ds-.105*FS))
                hi = round(pos+(PROBE+WIRE.WIDE_GUARD+GROUP)/ds+.065*FS)
                base = max(0, pos-512)
                raw = cap.window(base, hi)
                if len(raw) != hi-base:
                    raise EOFError('input ended in a payload group')
                h = dict(header, first_gid=header['first_gid']+i,groups=1,
                         centering_speed=probe_speed if strength is not None else spacing)
                yield (h,raw,pos-base,lo-base,hi-base,probe_speed,strength,spacing)
                prev, current = pos, nxt
        release.block(pool, jobs(), header['first_gid']+first)
    return hi-FS//8


def worker_affinity(cpus, share):
    os.sched_setaffinity(0, cpus)
    if share:
        os.nice(3)


def receive(args, worker_cpus=None):
    cap = Capture(args)
    args.out.mkdir(mode=0o700)
    fb.rx.SCALE = 2**31
    with cap.file, (args.out/'events.jsonl').open('x') as log:
        release = Releases(args.out, cap, args.edition, log)
        ids, roles = [], []
        seal, last_tag = None, -1
        reason = 'input ended'
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork'),
                                 initializer=worker_affinity if worker_cpus else None,
                                 initargs=(worker_cpus, args.share_coordinator) if worker_cpus else ()) as pool:
            try:
                cursor = cap.first
                while True:
                    rec = controls(cap, cursor, args.edition)
                    if rec is None:
                        break
                    h = rec['header']
                    event = h['event']
                    if (rec['tag_frame'] <= last_tag or (ids and event <= ids[-1])
                            or h['first_gid'] < release.next_gid):
                        raise ValueError('conflicting or out-of-order control')
                    if seal is not None and h['source_sha256'] != seal:
                        raise ValueError('conflicting protected source identities')
                    ids.append(event)
                    roles.append(h['role'])
                    seal, last_tag = h['source_sha256'], rec['tag_frame']
                    release.event(control=60000+event, role=h['role'], visit=h['visit'],
                                  tag_frame=last_tag, control_end=rec['control']['end'])
                    for gid in range(release.next_gid, h['first_gid']):
                        release.group(gid, [], 0, 'missing allocation')
                    try:
                        cursor = allocation(cap, rec, release, pool)
                    finally:
                        release.flush()
                    if roles[-2:] == ['END','END']:
                        reason = 'both protected ends'
                        break
            except (EOFError, TimeoutError) as error:
                reason = str(error)
        valid = bool(release.count and ids==list(range(len(ids))) and roles[:2]==['START','START']
                     and roles[-2:]==['END','END'] and release.complete and release.digest.hexdigest()==seal)
        if not valid and reason == 'both protected ends':
            reason = ('missing source groups' if not release.complete else
                      'protected controls or ordered source digest disagree')
        release.event(end=True, controls=[60000+i for i in ids], complete=valid, reason=reason,
                      ordered_available_bytes=release.count, sha256=release.digest.hexdigest(),
                      checked_rows=release.total_checked, repair_blocks=release.blocks,
                      worker_cpu_s=round(release.worker_cpu,3), max_input_lag_s=round(cap.max_lag,3))
        return 0 if valid else 2


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('wav', type=Path)
    p.add_argument('out', type=Path, help='new directory for ordered group files and events.jsonl')
    p.add_argument('--edition', required=True, type=int)
    p.add_argument('--workers', default=4, type=int)
    p.add_argument('--coordinator-cpu', type=int, help='reserve one allowed CPU for chirp and control detection')
    p.add_argument('--share-coordinator', action='store_true',
                   help='also let lower-priority receive workers use the coordinator CPU while idle')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--paced', action='store_true', help='release archived samples on a real 48 kHz clock')
    mode.add_argument('--closed-flag', type=Path, help='follow a growing capture until the producer creates this flag')
    p.add_argument('--start-frame', type=int, default=0)
    p.add_argument('--stop-frame', type=int)
    p.add_argument('--max-lag', type=float, default=45, help='maximum backlog in seconds on a paced or growing input')
    p.add_argument('--input-timeout', type=float, default=20, help='seconds to wait for new frames of growing input')
    a = p.parse_args()
    if (not 1<=a.workers<=16 or a.start_frame<0 or not (1<=a.max_lag<=600 and 1<=a.input_timeout<=600)
            or (a.stop_frame is not None and a.stop_frame <= a.start_frame)):
        p.error('invalid capture limits')
    os.umask(0o077)
    if a.coordinator_cpu is None:
        if a.share_coordinator:
            p.error('--share-coordinator requires --coordinator-cpu')
        return receive(a)
    allowed = os.sched_getaffinity(0)
    if a.coordinator_cpu not in allowed or len(allowed) < 2:
        p.error('coordinator and workers require distinct CPUs in the current affinity mask')
    try:
        os.sched_setaffinity(0, {a.coordinator_cpu})
        return receive(a, allowed if a.share_coordinator else allowed - {a.coordinator_cpu})
    finally:
        os.sched_setaffinity(0, allowed)


if __name__=='__main__':
    sys.exit(main())
