"""Pooled stereo equalization for the qualified Cross9 receiver."""
import os
import sys
from pathlib import Path
if not __debug__:
    raise RuntimeError("The frozen receiver requires Python assertions")
for name in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):
    os.environ[name]='1'
sys.path.insert(0,str(Path(__file__).resolve().parent/'runtime/frozen'))
import feedback as fb
import numpy as np
from scipy import signal
from scipy.linalg import solve
from scipy.linalg.blas import cherk
from scipy.ndimage import gaussian_filter1d
cc, p, codec = fb.cc, fb.p, fb.codec

def getslots(raw,pid,speed):
    first,m=fb.modems(pid)
    x,ratio=cc.centered(raw,speed)
    y,tt,dv=p.retime(x.astype(float)/fb.rx.SCALE,True)
    scale=m.ns/fb.PS[pid]['row_frames']
    y=signal.resample(y,round(len(y)*scale),axis=0)
    firsts=list(first.detect(y));normal=list(m.detect(y))
    if not firsts:return {},None
    a,rho,z=max(firsts,key=lambda r:r[1])
    rows={0:(first,z,rho,a)}
    for b,r,z in normal:
        i=round((b-a)/m.ns)
        if 0<i<20 and abs(b-a-i*m.ns)<.13*m.ns:rows[i]=(m,z,r,b)
    def frame(i):return int(round(tt[np.clip(round(i/scale),0,len(tt)-1)]/ratio))
    return rows,(frame(a),frame(a+20*m.ns))

def nearest(x):
    def axis(a): return np.sign(a)*(1.+2*(np.abs(a)>2/np.sqrt(10)))/np.sqrt(10)
    return axis(x.real)+1j*axis(x.imag)

def coherent_design(slots,nonlinear):
    matrices=[]; shifts=[]
    for i in sorted(slots):
        m,z,_,_=slots[i]
        # Locate the fractional maximum of the sum of both public training correlations.
        tr=m.train[2:-2]
        def score(offset):
            values=np.array([np.interp(tr*m.sps+offset,np.arange(len(z)),z[:,l]) for l in (0,1)]).T
            return np.mean(abs(np.mean(values*m.fixed[tr].conj(),axis=0))**2/np.mean(abs(values)**2,axis=0))
        v=np.array([score(off) for off in (-1.,0.,1.)])
        offset=float(np.clip(.5*(v[0]-v[2])/min(-1e-8,v[0]+v[2]-2*v[1]),-1.5,1.5))
        shifts.append(offset)
        X=[]
        for lane in (0,1):
            k=(np.arange(len(m.fixed))[:,None]+np.arange(-9,10)*.5)*m.sps+offset
            a=np.interp(k,np.arange(len(z)),z[:,lane]);h=np.mean(a[tr,9]*m.fixed[tr,lane].conj())
            a/=h if abs(h)>1e-12 else 1
            X.append(a)
            if nonlinear:
                # Complex baseband memory-polynomial features with the zero-amplitude and
                # linear terms supplied separately. No clean waveform or source needed.
                v=a[:,5:14]; X.append(v*(abs(v)**2-1.))
        matrices.append(np.concatenate(X,axis=1))
    return np.array(matrices),shifts

def streaming_fit(design):
    matrix = np.asarray(design, dtype=np.complex64)
    adjoint = matrix.conj().T
    diagonal = np.diag_indices(matrix.shape[1])

    def fit(target, weight):
        weighted = matrix * np.sqrt(weight, dtype=np.float32).reshape(-1, 1)
        # HERK on the Fortran-contiguous transpose gives the conjugate of A* W A.
        gram = cherk(1., weighted.T).conj()
        gram[diagonal] += .5
        rhs = adjoint @ np.asarray((weight * target).ravel(), dtype=np.complex64)
        return solve(gram, rhs, assume_a='pos', check_finite=False)
    return matrix, fit


def streaming_llr(values):
    levels = np.array([-3., -1., 1., 3.]) / np.sqrt(10.)
    variance = np.clip(np.mean(abs(values-nearest(values))**2, axis=1)*.55, .009, .065)
    bits = []
    for axis in (values.real, values.imag):
        likelihood = -(axis[..., None]-levels)**2 / (2*variance[:, None, :, None])
        a, b, c, d = np.moveaxis(likelihood, -1, 0)
        bits.extend((np.logaddexp(c,d)-np.logaddexp(a,b),
                     np.logaddexp(b,c)-np.logaddexp(a,d)))
    return np.stack(bits, axis=-1)


def soft_group(slots,X,packets,itercount=6,streaming=False):
    ids=sorted(slots); mods=[slots[i][0] for i in ids]
    tr=mods[0].train[2:-2];pi=mods[0].pilots;dt=mods[0].data
    T=np.stack([m.fixed for m in mods]); S,N,K=X.shape
    known=np.zeros((S,N),bool);known[:,tr]=True;known[:,pi]=True
    if packets:
        sym,mask=fb.symbols_from_checked(packets);T[:,dt]=sym[ids]; known[:,dt]=mask[ids]
    dmask=np.zeros((S,N),bool);dmask[:,dt]=True
    phase=np.zeros((S,N,2));gain=np.ones_like(phase)
    A=X.reshape(-1,K)
    pred=T.copy(); ridge=.5
    def fit(t,w):
        rhs=A.conj().T@(w.ravel()*t.ravel())
        gram=A.conj().T@(w.reshape(-1,1)*A)
        return np.linalg.solve(gram+ridge*np.eye(K),rhs)
    if streaming:
        A, fit = streaming_fit(A)
        X = A.reshape(S, N, K)
    for lane in (0,1):
        target=T[:,:,lane]
        wt=known.astype(float);wt[:,pi]*=.8
        coef=fit(target,wt)
        for step in range(itercount):
            pr=X@coef
            oldphase=phase[:,:,lane]; oldgain=gain[:,:,lane]
            u=pr*np.exp(-1j*oldphase)/oldgain
            dec=nearest(u)
            weight=np.clip(1-(abs(u-dec)/.41)**2,.03,1.)*(.48 if step==0 else 1.)*dmask
            dec[known]=target[known];weight[known]=2.
            rot=np.exp(-1j*oldphase); spread=12 if step<2 else 8
            c=gaussian_filter1d(weight*pr*rot*dec.conj(),spread,axis=1)
            power=gaussian_filter1d(weight*abs(dec)**2,spread,axis=1)
            ratio=c/np.maximum(1e-10,power);oldphase+=np.angle(ratio);oldgain[:]=np.clip(abs(ratio),.4,2.)
            coef=fit(dec*oldgain*np.exp(1j*oldphase),weight)
        pred[:,:,lane]=(X@coef)*np.exp(-1j*oldphase)/oldgain
    soft=np.zeros((20,416,2,4))
    if streaming:
        soft[ids]=streaming_llr(pred[:,dt])
        return codec.undo_layout(soft)
    for n,i in enumerate(ids):
        y=pred[n,dt];var=np.clip(np.mean(abs(y-nearest(y))**2,axis=0)*.55,.009,.065)
        soft[i]=fb.llr(y[None],var)[0]
    return codec.undo_layout(soft)
