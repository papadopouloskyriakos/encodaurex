"""Same-window retries seeded exclusively by independently checked packets."""
import hashlib
import numpy as np
from scipy import signal
from scipy.ndimage import gaussian_filter1d
import clock_rx as cc
import rx
from radio import modems, p, codec, PS
from equalizers import llr
from cross_outer import head,inspect_packet
pcm=None

def align(raw,speed,pid):
    first,m=modems(pid)
    x,ratio=cc.centered(raw,speed)
    y,tt,_=p.retime(x.astype(float)/rx.SCALE,True)
    scale=m.ns/PS[pid]['row_frames']
    y=signal.resample(y,round(len(y)*scale),axis=0)
    start=list(first.detect(y))
    normal=list(m.detect(y))
    if not start:return [],None
    a,rho,firstz=max(start,key=lambda r:r[1]); slots={0:(first,firstz)}
    for b,quality,z in normal:
        i=round((b-a)/m.ns)
        if 0<i<20 and abs(b-a-i*m.ns)<.13*m.ns: slots[i]=(m,z)
    def frame(i):return int(round(tt[np.clip(round(i/scale),0,len(tt)-1)]/ratio))
    return slots,(frame(a),frame(a+20*m.ns))

def symbols_from_checked(packets):
    # Only verified on-air rows seed this fit. Unknown placeholders are always masked.
    filler=bytes(384)
    words=[packets.get(i,filler) for i in range(20)]
    bits=codec.layout(codec.encode(words))
    sym=p.symbols(np.packbits(bits),4).reshape(20,416,2)
    ok=np.isin(np.arange(8320)%20,list(packets)).reshape(20,416)
    return sym,ok

def features(mod,z):
    t=np.arange(len(mod.fixed))
    k=(t[:,None]+np.arange(-8,9)*.5)*mod.sps
    X=np.concatenate([np.interp(k,np.arange(len(z)),z[:,l]) for l in range(2)],axis=1)
    X/=max(1.e-10,p.rms(X[mod.train]))
    return X

def equalizer(mod,X,data_known,data_mask):
    total=len(mod.fixed)
    use=np.r_[mod.train[2:-2],mod.pilots,mod.data[data_mask]]
    target=mod.fixed.copy()
    target[mod.data[data_mask]]=data_known[data_mask]
    # Do not train on the blank guard or the unobserved edges of the training sequence.
    fit_data=np.zeros(total,bool);fit_data[mod.data]=True
    frozen=np.zeros(total,bool);frozen[use]=True
    unknown=fit_data & ~frozen
    Y=np.empty((len(mod.data),2),complex)
    variances=[]
    for lane in (0,1):
        A=X
        train=mod.train[2:-2]
        cols=A.shape[1];half=cols//2
        lane_slice=slice(lane*half,(lane+1)*half)
        initial=A[train,lane_slice]
        prior=np.zeros(cols,complex)
        prior[lane_slice]=np.linalg.solve(initial.conj().T@initial+.08*np.eye(half),initial.conj().T@target[train,lane])
        pred=A@prior
        knots=np.r_[train[-1],mod.pilots]
        phase=np.interp(np.arange(total),knots,np.unwrap(np.angle(np.r_[1.,pred[mod.pilots]*target[mod.pilots,lane].conj()])))
        gain=np.ones(total)
        for step in range(7):
            u=pred*np.exp(-1j*phase)/gain
            dec=p.symbols(p.decisions(np.column_stack([u,u]),4),4)[:,0]
            err=abs(dec-u)
            dec[frozen]=target[frozen,lane]
            w=np.zeros(total);w[unknown]=np.clip(1-(err[unknown]/.40)**2,0,.9)*(.35 if step<2 else .9)
            w[frozen]=3.
            k=8 if step>=2 else 12
            cross=gaussian_filter1d(w*pred*np.exp(-1j*phase)*dec.conj(),k)
            energy=gaussian_filter1d(w*abs(dec)**2,k)
            corr=cross/np.maximum(energy,1e-12)
            phase+=np.angle(corr)
            gain=np.clip(abs(corr),.24,2.8)
            weight=np.sqrt(w)
            mat=weight[:,None]*A
            ideal=weight*gain*np.exp(1j*phase)*dec
            ridge=.48
            coef=np.linalg.solve(mat.conj().T@mat+ridge**2*np.eye(cols),mat.conj().T@ideal+ridge**2*prior)
            pred=A@coef
        y=pred*np.exp(-1j*phase)/gain
        Y[:,lane]=y[mod.data]
        variances.append(float(np.clip(np.mean(abs(y[use]-target[use,lane])**2)*.6,.008,.13)))
    return Y,np.array(variances)

def decode_word(soft,row,ed,gid):
    known=head(ed,gid,row)
    # The packet envelope is public; the index bytes are deliberately left unknown.
    fixed=(1.-2.*np.unpackbits(np.frombuffer(known,dtype=np.uint8)).astype(float))*64
    L=np.zeros(26*codec.Z);L[codec.TX]=np.clip(soft,-24.,24.);L[codec.FILL]=64;L[:len(fixed)]=fixed
    messages=[np.zeros(idx.shape) for idx in codec.LAYERS]
    for it in range(40):
        for k,ix in enumerate(codec.LAYERS):
            old=L[ix]-messages[k]
            sig=np.where(old<0,-1.,1.);rel=codec.phi(abs(old))
            msg=sig.prod(axis=0)*sig*np.minimum(codec.phi(np.maximum(rel.sum(axis=0)-rel,0.)),24.)
            L[ix]=old+msg;L[codec.FILL]=64;L[:len(fixed)]=fixed;messages[k]=msg
        b=L<0
        if any(np.logical_xor.reduce(b[ix],axis=0).any() for ix in codec.LAYERS):continue
        packet=np.packbits(b[:codec.INFO]).tobytes()
        try: inspect_packet(packet,ed,gid,row)
        except ValueError:return None
        return packet
    return None

def run(job):
    h,w,old=job
    gid=w['gid']; ed=h['edition']
    lo,hi=w['window'];raw=pcm[lo:hi]
    assert hashlib.sha256(raw.tobytes()).hexdigest()==w['pcm_sha256']
    packets={i:bytes.fromhex(v) for i,v in old.items()}
    for i,word in packets.items():inspect_packet(word,ed,gid,i)
    slots,bounds=align(raw,w['chirp_centering_speed'],h['profile'])
    trail=[len(packets)]
    if slots:
        design={i:(m,features(m,z)) for i,(m,z) in slots.items()}
        for rnd in range(4):
            refs,mask=symbols_from_checked(packets)
            soft=np.zeros((20,416,2,4),np.float32)
            for i,(m,X) in design.items():
                y,var=equalizer(m,X,refs[i],mask[i])
                soft[i]=llr(y[None],var)[0]
            words=codec.undo_layout(soft)
            for i,s in enumerate(words):
                if i not in packets:
                    packet=decode_word(s,i,ed,gid)
                    if packet: packets[i]=packet
            trail.append(len(packets))
            if trail[-1]==20 or trail[-1]==trail[-2]:break
    return dict(gid=gid,edition=ed,event=h['event'],checked=sorted(packets),packets={str(i):v.hex() for i,v in sorted(packets.items())},first=lo+bounds[0] if bounds else None,end=lo+bounds[1] if bounds else None,checked_iterations=trail,located_slots=len(slots),pcm_sha256=w['pcm_sha256'])
