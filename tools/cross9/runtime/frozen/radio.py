"""S16 control and Cross9 data modulation parameters."""
import struct
from functools import lru_cache
import numpy as np
from scipy import signal
import physical as p
import codec
from plan import FS
# IDs 0 and 6 in the protected header's waveform profile table.
PS = {0: dict(qam=16, row_frames=4800, group_frames=96000, center_hz=4500),
      6: dict(qam=16, row_frames=3432, group_frames=68640, center_hz=5696)}
ROLES=('START','PRIMARY','DISPLACED','ALT','END','CABLE','CONTROL','REPEAT')
HEADER=struct.Struct('>8sIBBBBBHH32s')
MAGIC=b'EASURV02'
TAG=7680

def descriptor(ed,e,source_digest):
    return HEADER.pack(MAGIC,ed,e['event'],ROLES.index(e['role']),e['slot_zero_based'],e['visit'],e['profile'],
                       e['first_gid'],e['groups'],bytes.fromhex(source_digest))

def parse(data):
    magic,ed,event,role,slot,visit,pid,first,num,h=HEADER.unpack_from(data)
    if magic!=MAGIC or role>=len(ROLES) or pid not in PS or num>80 or first+num>=60000:
        raise ValueError('invalid survey header')
    return dict(edition=ed,event=event,role=ROLES[role],slot_zero_based=slot,visit=visit,profile=pid,
                first_gid=first,groups=num,source_sha256=h.hex())

def tag():
    n=TAG//2
    t=np.arange(n)/FS
    def pulse(a,b):
        return signal.chirp(t,a,n/FS,b)*signal.windows.tukey(n,.12)
    return np.r_[pulse(1100,3000),pulse(3000,1100)]*.1*np.sqrt(2)

@lru_cache(maxsize=2)
def modems(pid):
    row = PS[pid]
    sps = int(np.ceil(row['row_frames']/480))
    carrier = row['center_hz']*row['row_frames']/(480*sps)
    return (p.Modem(sps,carrier,True), p.Modem(sps,carrier,False))
