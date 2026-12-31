"""Receive-side BG1 rate matching, layered belief propagation and packet checks."""
import struct,time
import numpy as np
import physical as p

Z=144
INFO=3072
E=3328
FILL=slice(INFO,22*Z)
LIMIT=24
MODE=1
# 3GPP TS 38.212 table 5.3.2-2, iLS=4. Only these BG1 rows and columns
# are touched by this puncturing and rate matcher.
GRAPH=np.array([
[211,198,188,186,-1,219,4,-1,-1,29,144,116,216,115,-1,233,144,-1,95,216,73,261,1,0,-1,-1],
[179,-1,162,223,256,160,-1,76,202,117,-1,109,15,-1,72,152,158,147,-1,156,-1,119,0,0,0,-1],
[258,167,220,-1,133,243,202,218,63,0,3,-1,-1,74,229,0,-1,216,269,200,234,-1,-1,-1,0,0],
[187,145,-1,166,108,-1,82,132,197,-1,41,162,57,36,115,-1,242,165,0,-1,113,108,1,-1,-1,0]])
LAYERS=[]
for layer in GRAPH[:4,:26]:
    c=np.flatnonzero(layer>=0)
    LAYERS.append(c[:,None]*Z+(np.arange(Z)[None,:]+layer[c,None])%Z)
# RV0 skips the first 2Z bits, plus all trailing systematic filler bits.
# The 16-QAM rate matcher permutes four consecutive reliability classes.
TX=np.r_[np.arange(2*Z,INFO),np.arange(22*Z,22*Z+544)].reshape(4,E//4).T.ravel()
assert len(TX)==E and len(set(TX))==E


def encode(rows):
    """Recreate only the transmitted BG1 symbols for verified row feedback."""
    bits = np.unpackbits(np.array([np.frombuffer(row, np.uint8) for row in rows]), axis=1)
    core = np.zeros((len(rows),26*Z), np.uint8)
    core[:,:INFO]=bits
    # The XOR of the four parity equations cancels all terms except p0.
    # The other three parity columns then follow from equations 0, 1 and 2.
    sums = [np.bitwise_xor.reduce(core[:,ix[ix[:,0]<22*Z]],axis=1) for ix in LAYERS]
    p0 = np.bitwise_xor.reduce(sums,axis=0)
    p1 = sums[0] ^ np.roll(p0,-1,axis=1)
    p2 = sums[1] ^ p0 ^ p1
    p3 = sums[2] ^ p2
    core[:,22*Z:] = np.concatenate([p0,p1,p2,p3],axis=1)
    return core[:,TX]

def layout(rows):
    return rows.reshape(20,416,8).transpose(1,0,2).reshape(20,416,2,4)

def undo_layout(slots):
    return slots.reshape(416,20,8).transpose(1,0,2).reshape(20,E)

def phi(x):
    return np.log1p(2/np.expm1(np.clip(x,1e-12,50)))

def parse(body,row):
    tag,ed,g,number=struct.unpack('>BIHB',body[:8])
    if tag not in (0x11,0x59) or number!=row or p.crc(body[:-4])!=body[-4:]:
        return None
    if number<p.K and p.crc(body[:-8])!=body[-8:-4]:
        return None
    return ed,g

def word_decode(received,row):
    llr=np.zeros(26*Z)
    llr[TX]=np.clip(received,-24.,24.)
    llr[FILL]=64
    messages=[np.zeros(idx.shape) for idx in LAYERS]
    for iteration in range(1,LIMIT+1):
        for layer,idx in enumerate(LAYERS):
            incoming=llr[idx]-messages[layer]
            signs=np.where(incoming<0,-1.,1.)
            reliability=phi(abs(incoming))
            others=np.maximum(reliability.sum(axis=0)-reliability,0.)
            outgoing=signs.prod(axis=0)*signs*np.minimum(phi(others),24)
            llr[idx]=incoming+outgoing
            llr[FILL]=64
            messages[layer]=outgoing
        hard=llr<0
        if any(np.any(np.logical_xor.reduce(hard[idx],axis=0)) for idx in LAYERS):
            continue
        body=np.packbits(hard[:INFO]).tobytes()
        identity=parse(body,row)
        if identity is None:
            return dict(row=row,iterations=iteration,status='crc_or_identity')
        return dict(row=row,edition=identity[0],group=identity[1],body=body.hex(),
                    hard_differences=int(np.count_nonzero((received<0)!=hard[TX])),
                    iterations=iteration,status='checked')
    return dict(row=row,iterations=LIMIT,status='parity_failed')

def decode(slots,interleaved=True):
    if slots.shape!=(20,416,2,4) or not np.all(np.isfinite(slots)):
        raise ValueError('finite complete group of soft observations required')
    start=time.perf_counter()
    soft_rows=undo_layout(slots) if interleaved else slots.reshape(20,E)
    words=[word_decode(x,i) for i,x in enumerate(soft_rows)]
    ids={(w['edition'],w['group']) for w in words if w['status']=='checked'}
    if len(ids)>1:
        return dict(status='conflicting_group_identity',words=words,sources={},elapsed=time.perf_counter()-start)
    if not ids:
        return dict(status='no_checked_rows',words=words,sources={},elapsed=time.perf_counter()-start)
    ed,g=ids.pop()
    direct={w['row']:bytes.fromhex(w['body'])[8:-4] for w in words if w['status']=='checked'}
    tags={bytes.fromhex(w['body'])[0] for w in words if w['status']=='checked'}
    if tags == {0x59}:
        return dict(status='accepted',edition=ed,group=g,words=words,
                    sources={i:d[:-4].hex() for i,d in direct.items() if i<p.K},
                    cross_packets={str(w['row']):w['body'] for w in words if w['status']=='checked'},
                    direct=sum(i<p.K for i in direct),repaired=0,elapsed=time.perf_counter()-start)
    if tags != {0x11}:
        return dict(status='conflicting_format',words=words,sources={},elapsed=time.perf_counter()-start)
    try:
        recovered=p.recover(MODE,ed,g,direct)
    except ValueError:
        return dict(status='outer_conflict',words=words,sources={},elapsed=time.perf_counter()-start)
    return dict(status='accepted',edition=ed,group=g,words=words,
                sources={i:d.hex() for i,d in recovered.items()},direct=sum(i<p.K for i in direct),
                repaired=sum(i not in direct for i in recovered),elapsed=time.perf_counter()-start)
