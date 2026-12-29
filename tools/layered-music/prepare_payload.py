"""Prepare the experimental three-layer source and receiver contract for a new S16 music edition."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import numpy as np
from music_delivery import (RATE, STRIDE, ROW, WIDTH, HEADER, group_ranges, parity,
                            read_rows, segment_requirements, token_edges)


def encode_rows(tokens, scales, frames):
    edges = token_edges(frames)
    if (tokens.shape != (edges[-1],12) or len(scales) != len(edges)-1
            or tokens.dtype.kind not in 'iu' or tokens.min() < 0 or tokens.max() > 1023):
        raise ValueError("Invalid twelve-book input")
    shifts = np.array([0,10,20,30],dtype='uint64')
    words = np.bitwise_or.reduce(tokens.reshape(-1,4).astype('uint64') << shifts,axis=1)
    packed = words.astype('<u8').view('uint8').reshape(-1,8)[:,:5].copy().reshape(-1,3,5)
    sb = [struct.pack('>f',s) for s in scales]
    rows = []
    for start in range(0,len(packed),70):
        count = min(70,len(packed)-start)
        first, last = np.searchsorted(edges,[start,start+count-1],side='right')-1
        for layer in range(3):
            header = HEADER.pack(0x90+layer,count,len(rows),start,sb[first],sb[last] if first!=last else bytes(4))
            rows.append((header+packed[start:start+count,layer].tobytes()).ljust(ROW,bytes(1)))
    return rows


def serialize(rows, stripes, edition):
    ranges = iter(group_ranges(len(rows),stripes))
    blocks = []
    for s in range(stripes):
        parts = [b''.join(rows[i] for i in next(ranges)[1]).ljust(WIDTH,bytes(1)) for _ in range(5)]
        blocks.extend(part+bytes(ROW) for part in parts)
        blocks.append(parity(parts,edition,s))
    return blocks


def prepare(tokens_path, frames, edition, dest, tail_seconds=10):
    if not 0 < edition < 2**32 or not 0 < frames <= 1800*RATE:
        raise ValueError("Invalid edition or C60 programme length")
    if type(tail_seconds) is not int or not 10 <= tail_seconds <= 60:
        raise ValueError("Runout must be 10 to 60 whole seconds")
    if dest.exists():
        raise FileExistsError(dest)
    with np.load(tokens_path,allow_pickle=False) as z:
        rows = encode_rows(z['codes'],z['scales'],frames)
    stripes = (len(rows)+79)//80
    # Both protected END copies must fit before the selected quiet runout.
    duration = 14+2*(6*stripes+4)+tail_seconds
    if duration > 1800:
        raise ValueError("Framed master exceeds nominal side duration")
    blocks = serialize(rows,stripes,edition)
    recovered, _, _, digest = read_rows(lambda g:blocks[g-2],edition,stripes)
    if recovered!=rows:
        raise ValueError("Clean row recovery failed")
    segments,_ = segment_requirements(recovered,frames)
    audio=dict(books=12,frames=frames,profile='EA48-L3-X5-v1')
    meta=dict(edition=edition,version=1,data_groups=len(blocks),source_bytes=len(blocks)*17*ROW,
              source_sha256=digest,audio=audio)
    # Keep the normal master's source/seal names and the checked receiver's balanced first_row formula.
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        output=Path(tmp)/'bundle';output.mkdir(mode=0o700)
        (output/'source.bin').write_bytes(b''.join(blocks))
        (output/'source-seal.json').write_text(json.dumps(meta,indent=2)+'\n')
        (output/'contract.json').write_text(json.dumps(dict(edition=edition,frames=frames,groups=len(blocks),profile=audio['profile']))+'\n')
        (output/'mix.hpp').write_text(f"""#pragma once
#include <cstddef>
#include <cstdint>
namespace mix {{
constexpr uint32_t edition={edition}u;
constexpr size_t frames={frames}, groups={len(blocks)}, stripes=groups/6, last=groups+3;
constexpr size_t segments={len(segments)}, steps={token_edges(frames)[-1]}, rows={len(rows)};
}}
""")
        receipt=dict(edition=edition,programme_frames=frames,stripes=stripes,data_groups_including_parity=len(blocks),
                     layers=3,usable_rows=len(rows),padding_row_slots=80*stripes-len(rows),planned_master_seconds=duration,
                     protected_control_groups=4,tail_seconds=tail_seconds,transport_sha256=digest)
        (output/'layout.json').write_text(json.dumps(receipt,indent=2)+'\n')
        # An exclusive directory claim prevents concurrent builders replacing a bundle.
        dest.mkdir(mode=0o700)
        try:
            for src in output.iterdir():
                os.link(src,dest/src.name)
            (dest/'complete').write_text(digest+'\n')
        except BaseException:
            for src in output.iterdir():
                (dest/src.name).unlink(missing_ok=True)
            (dest/'complete').unlink(missing_ok=True)
            dest.rmdir()
            raise
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tokens',type=Path)
    parser.add_argument('frames',type=int)
    parser.add_argument('edition',type=int)
    parser.add_argument('new_directory',type=Path)
    parser.add_argument('--tail-seconds',type=int,default=10)
    args=parser.parse_args()
    os.umask(0o077)
    print(json.dumps(prepare(args.tokens,args.frames,args.edition,args.new_directory,args.tail_seconds)))
