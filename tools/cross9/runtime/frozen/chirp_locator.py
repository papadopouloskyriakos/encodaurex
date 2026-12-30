"""Common blind protected headers and payload supports. Reads one PCM file only."""
import argparse
import json
import multiprocessing as mp
from pathlib import Path
import numpy as np
from scipy.io import wavfile
import rx
from wide_headers import fine_tags
from plan import FS, GUARD, PREFIX, write
from radio import HEADER, parse

PCM = None


def open_pcm(path):
    global PCM
    rate, PCM = wavfile.read(path, mmap=True)
    if rate != FS or PCM.dtype != np.int32 or PCM.ndim != 2 or PCM.shape[1] != 2:
        raise ValueError("48 kHz stereo S32_LE WAV required")
    rx.SCALE = float(2**(PCM.dtype.itemsize*8-1))
    return PCM


def chunk(bounds):
    first,last,end = bounds
    left=max(0,first-FS//4)
    raw=PCM[left:min(last+FS//4,end)]
    return [(left+i,s,r) for i,s,r in fine_tags(raw) if first<=left+i<last]


def header(tag):
    frame,speed,rho=tag
    lo=max(0,frame+round((PREFIX-.055*FS)/speed))
    hi=min(len(PCM),frame+round(2.46*FS/speed))
    if hi-lo<FS//2:
        return
    groups,stats=rx.acquire(PCM[lo:hi],lo,0,control=True)
    valid=[]
    for g in groups:
        if len(g["sources"])!=17:
            continue
        prefixes={bytes.fromhex(v)[:HEADER.size] for v in g["sources"].values()}
        if len(prefixes)!=1:
            continue
        try:
            prefix=prefixes.pop()
            wide=prefix[:8]==b"EAWIDE01"
            h=parse(b"EASURV02"+prefix[8:] if wide else prefix)
            h["format"]="wide-v1" if wide else "survey-v2"
            if wide:
                from cross_outer import CONTROL_EXTENSION
                if all(bytes.fromhex(v)[HEADER.size:HEADER.size+len(CONTROL_EXTENSION)] == CONTROL_EXTENSION
                       for v in g['sources'].values()):
                    h["outer"] = CONTROL_EXTENSION.decode()
        except ValueError:
            continue
        if g["edition"]==h["edition"] and g["gid"]==60000+h["event"]:
            valid.append(dict(header=h, control=g, tag_frame=frame,tag_speed=speed,tag_rho=rho,
                              control_stats=stats))
    if len(valid)>1:
        raise ValueError("ambiguous control")
    return valid[0] if valid else None


def locate(wav,out,seconds,workers):
    pcm=open_pcm(wav)
    stop=min(len(pcm),round(FS*seconds)) if seconds else len(pcm)
    with mp.get_context("fork").Pool(workers) as pool:
        blocks=[(i,min(i+3*FS,stop),stop) for i in range(0,stop,3*FS)]
        tags=[z for block in pool.map(chunk,blocks) for z in block]
        kept=[]
        for z in sorted(tags,key=lambda a:-a[2]):
            if all(abs(z[0]-v[0])>FS//4 for v in kept):
                kept.append(z)
        found=[rec for rec in pool.map(header, sorted(kept)) if rec]
    ids=[(r["header"]["edition"],r["header"]["event"]) for r in found]
    if len(set(ids))!=len(ids):
        raise ValueError("duplicate protected header at distinct positions")
    for i,r in enumerate(found):
        r["next_frame"]=found[i+1]["tag_frame"] if i+1<len(found) else stop
    write(out,dict(search_end_frame=stop,frames=len(pcm),chirp_candidates=len(kept),records=found))


