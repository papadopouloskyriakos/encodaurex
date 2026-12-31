"""Clock hypotheses, protected control reception and legacy S16 retry."""
import numpy as np
from scipy import signal
from scipy.ndimage import median_filter
from plan import FS
from radio import PS, codec, p, modems
from equalizers import refine,llr
SCALE=1
VAR=np.array([.02830973017213072,.015972488210249127])

def front(wave, smooth_pilot=False):
    # The common pilot estimates the tape clock on both tracks. Smooth the
    # instantaneous speed to reject residual modulation while following wow.
    x=wave.astype(float)/SCALE
    t=np.arange(len(x))
    lo=np.exp(2j*np.pi*1000*t/FS)
    pilot=signal.oaconvolve(x*lo.conj()[:,None],p.LOWPASS[:,None],mode='same',axes=0)
    z=(pilot[1:]*pilot[:-1].conj()).sum(axis=1)
    dv=np.clip(np.angle(z)*FS/(2*np.pi*1000),-.04,.04)
    dv[abs(z)<max(1e-15,abs(z).max()*.001)]=0
    # A row/group oscillator can restart with a phase step. A local slope is
    # valid across smooth tape motion, while differentiating the step would
    # invent a burst of transport speed. Estimate slopes robustly on 2 ms bins.
    stride=96
    n=len(dv)//stride
    levels=np.mean(abs(z[:n*stride]).reshape(n,stride),axis=1)
    bin_dv=np.median(dv[:n*stride].reshape(n,stride),axis=1)
    good=levels>max(1e-15,np.percentile(levels,85)*.08)
    centers=(np.arange(n)+.5)*stride
    if smooth_pilot and good.sum()>6:
        # Estimate each track's phase change over 6 ms. A constant phase
        # difference between tracks cancels before their evidence is combined.
        lag = 288
        products = (pilot[lag:] * pilot[:-lag].conj()).sum(axis=1)
        at = lag/2 + np.arange(len(products))
        delta = np.angle(products)*FS/(lag*2*np.pi*1000)
        slopes = np.interp(centers, at, delta)
        weights = np.interp(centers, at, abs(products))
        usable = good & (weights > np.percentile(weights[good], 50)*.15)
        if usable.sum()>6:
            slopes = np.interp(centers, centers[usable], slopes[usable])
            local = median_filter(slopes, 21, mode='nearest')
            # Reject pilot restarts and isolated weak-tone excursions before
            # averaging. This operates on the common timebase, before QAM EQ.
            slopes = np.clip(slopes, local-.0015, local+.0015)
            width = min(51, n if n%2 else n-1)
            slopes = signal.savgol_filter(slopes, width, 2, mode='nearest')
            dv = np.interp(t[:-1], centers, np.clip(slopes,-.04,.04))
    elif good.sum()>6:
        b=median_filter(np.interp(centers,centers[good],bin_dv[good]),9,mode='nearest')
        # Over 52 ms the cable's common crystal is stationary even when pilot
        # phase restarts. Use the observed slope in that case.
        wide=median_filter(b,27,mode='nearest')
        spread=np.percentile(wide[good],95)-np.percentile(wide[good],5)
        if spread<.00014:
            v=float(np.median(wide[good]))
            b[:]=0. if abs(v)<.00004 else v
        else:
            b=signal.savgol_filter(b, min(13,(n//2)*2-1),2)
        dv=np.interp(t[:-1],centers,b)
    x-=2*(pilot*lo[:,None]).real
    if not np.any(dv):
        return x,t,[0.,0.,0.]
    pos=np.r_[0,np.cumsum(1+dv)]
    tt=np.interp(np.arange(int(pos[-1])+1),pos,t)
    # High-order modes occupy up to 21.5 kHz. Oversample before interpolating
    # the nonuniform tape timebase to avoid cubic rolloff at native PCM rate.
    up=signal.resample_poly(x,4,1,axis=0,window=('kaiser',9))
    u=tt*4
    ix=np.clip(u.astype(int),1,len(up)-3)
    f=(u-ix)[:,None]
    y=up[ix]+.5*f*(up[ix+1]-up[ix-1]+f*(2*up[ix-1]-5*up[ix]+4*up[ix+1]-up[ix+2]+f*(3*(up[ix]-up[ix+1])+up[ix+2]-up[ix-1])))
    return y,tt,np.percentile(dv,[5,50,95]).tolist()

def stereo_eq(m,z):
    # Both tracks enter a two-output, fractionally spaced training equalizer.
    # Pilot phase and local gain track each lane independently afterwards.
    loc=(np.arange(len(m.fixed))[:,None]+np.arange(-3,4)*.5)*m.sps
    a=np.concatenate([np.interp(loc,np.arange(len(z)),z[:,j]) for j in (0,1)],axis=1)
    known=m.train[2:-2]; a/=max(1e-12,p.rms(a[known]))
    coeff=np.linalg.lstsq(np.vstack((a[known],.10*np.eye(a.shape[1]))),np.vstack((m.fixed[known],np.zeros((a.shape[1],2)))),rcond=None)[0]
    est=a@coeff
    residual=np.sqrt(np.mean(abs(est[known]-m.fixed[known])**2,axis=0)).tolist()
    points=est[m.data].copy()
    for lane in (0,1):
        g=est[m.pilots,lane]*m.fixed[m.pilots,lane].conj()
        phase=np.interp(m.data,np.r_[known[-1],m.pilots],np.unwrap(np.angle(np.r_[1.,g])))
        gain=np.interp(m.data,m.pilots,np.clip(median_filter(abs(g),3,mode='nearest'),.70,1.4))
        points[:,lane]/=gain*np.exp(1j*phase)
    return points,residual

def dense_refine(m,z):
    # Fit two complex FIR outputs from both tracks on known symbols, then
    # refine with reliable nearest constellation decisions. CRC/RS still gate every row.
    pos=(np.arange(len(m.fixed))[:,None]+np.arange(-4,5)*.5)*m.sps
    A=np.concatenate([np.interp(pos,np.arange(len(z)),z[:,i]) for i in range(2)],axis=1)
    known=np.r_[m.train[2:-2],m.pilots]
    A/=max(1e-12,p.rms(A[known]))
    reg=.045*np.eye(A.shape[1])
    coeff=np.linalg.lstsq(np.vstack((A[known],reg)),np.vstack((m.fixed[known],np.zeros((len(reg),2)))),rcond=None)[0]
    ni=1<<((m.bits+1)//2); nq=1<<(m.bits//2); norm=np.sqrt((ni*ni+nq*nq-2)/3); ref=m.fixed.copy()
    errors=np.sqrt(np.mean(abs(A[known]@coeff-ref[known])**2,axis=0))
    for lane in (0,1):
        col=coeff[:,lane]
        for _ in range(3):
            y=A[m.data]@col
            def quant(v,n):
                return (2*np.rint((v*norm+n-1)/2).clip(0,n-1)+1-n)/norm
            nearest=quant(y.real,ni)+1j*quant(y.imag,nq)
            weights=np.clip(1.25-abs(y-nearest)*norm*.85,.15,1)
            mat=np.vstack((A[known]*2,A[m.data]*weights[:,None],reg))
            target=np.r_[ref[known,lane]*2,nearest*weights,np.zeros(len(reg))]
            col=np.linalg.lstsq(mat,target,rcond=None)[0]
        coeff[:,lane]=col
    return A[m.data]@coeff,errors.tolist()

def observed(wave,offset,pid,clock="robust_slope"):
    v=PS[pid]; first,m=modems(pid)
    if clock in ('robust_slope','smooth_pilot'):
        y,tt,speed=front(wave, smooth_pilot=(clock=='smooth_pilot'))
    else:
        # The tape-proven physical decoder follows the full pilot phase. The
        # common-crystal hypothesis is also checked, on this same observation.
        y,tt,dv=p.retime(wave.astype(float)/SCALE,clock=(clock=='pilot_phase'))
        speed=np.percentile(dv,[5,50,95]).tolist()
    ratio=m.ns/v['row_frames']
    if ratio!=1: y=signal.resample(y,round(len(y)*ratio),axis=0)
    def frame(i):return offset+int(round(tt[min(len(tt)-1,max(0,round(i/ratio)))]))
    groups=[]
    ordinary=list(m.detect(y))
    for a,rho,z0 in first.detect(y):
        aligned={0:(first,z0,rho)}
        for b,r,z in ordinary:
            i=round((b-a)/m.ns)
            if 1<=i<20 and abs(b-a-i*m.ns)<.13*m.ns:
                if i not in aligned or r>aligned[i][2]:aligned[i]=(m,z,r)
        if len(aligned)<14:continue
        best=None
        for algo in ('per_lane','stereo'):
            soft=np.zeros((20,416,2,4),np.float32); errors=[]
            for i,(mod,z,_) in aligned.items():
                points,res=mod.equalize(z) if algo=='per_lane' else stereo_eq(mod,z)
                errors.append(res)
                soft[i]=llr(refine(points)[None],VAR)[0]
            r=codec.decode(soft); words=[w for w in r['words'] if w['status']=='checked']
            obj=dict(edition=r.get('edition'),gid=r.get('group'),sources={str(i):s for i,s in r['sources'].items()},
                    first=frame(a),end=frame(a+20*m.ns),checked=[w['row'] for w in words],
                    corrections={w['row']:w['hard_differences'] for w in words},slots=sorted(aligned),
                    outer_repaired=sorted(set(map(int,r['sources']))-{w['row'] for w in words}),
                    training_rho_min=min(item[2] for item in aligned.values()),training_rms_max_lr=np.max(errors,axis=0).tolist(),eq=algo)
            if 'cross_packets' in r:
                obj['cross_packets'] = r['cross_packets']
            if best is None or len(obj['checked'])>len(best['checked']):best=obj
            if len(words)>=17 and len(r['sources'])==17:break
        groups.append(best)
    return groups,dict(detections=len(ordinary),speed_fraction_p05_p50_p95=speed)

def acquire(wave,offset,pid,expected=None,control=False):
    # The only data available for selection are training, inner checks,
    # packet/source CRCs, and outer-code consistency. Never vote with the seal.
    selected={}; trials={}; chosen_stats=None
    clocks=('robust_slope','pilot_phase','common_crystal')
    for clock in clocks:
        groups,stats=observed(wave,offset,pid,clock)
        trials[clock]=stats
        for g in groups:
            if g['edition'] is None or g['gid'] is None:continue
            key=g['edition'],g['gid']
            if control and g['gid']<60000:continue
            old=selected.get(key)
            if old is not None and any(old['sources'][i]!=v for i,v in g['sources'].items() if i in old['sources']):
                raise ValueError('conflicting checked row in independent clock hypotheses')
            # Keep one whole demodulation per group and retain the chosen timing.
            if old is None or (len(g['sources']),len(g['checked']))>(len(old['sources']),len(old['checked'])):
                selected[key]=g|{'clock':clock}
                chosen_stats=stats
        complete={k for k,g in selected.items() if len(g['sources'])==17}
        if (control and complete) or (expected is not None and expected<=complete):break
    return list(selected.values()),dict(chosen_stats or stats,clock_trials=trials)
