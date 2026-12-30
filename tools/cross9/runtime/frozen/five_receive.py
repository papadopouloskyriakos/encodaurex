"""Independent wide-chirp acquisition and physical group windows."""
from functools import lru_cache
import numpy as np
from scipy import signal
import rx
from chirp_prior import HALF, WIDE, estimate, reference
from plan import FS, GUARD
from radio import PS
PCM=None
WIDE_GUARD=576
HALVES=2*HALF

def neutral(fit,lo):
    if not fit.get('usable'):
        return {'usable':False}
    return dict(fit,speed=1.,origin_adc_frame=lo,delay_from_center_adc_frames_lr=[0.,0.])

def bank():
    ref=signal.resample_poly(reference(WIDE),1,2)
    return [(float(v),signal.resample(ref,round(len(ref)/v))) for v in np.linspace(.96,1.04,81)]

def wide_tags(raw):
    x=signal.resample_poly(raw.astype(float)/rx.SCALE,1,2,axis=0)
    energy=np.vstack((np.zeros(2),np.cumsum(x*x,axis=0)))
    peaks=[]
    for speed,template in bank():
        n=len(template)
        if len(x)<=n: continue
        power=energy[n:]-energy[:-n]
        corr=signal.oaconvolve(x,template[::-1,None],mode='valid',axes=0)
        ratio=np.zeros_like(corr)
        np.divide(corr*corr,power*(template@template),out=ratio,
                  where=power>max(1.e-15,float(np.max(power))*1.e-7))
        score=np.sqrt(np.mean(np.clip(ratio,0.,1.),axis=1))
        indices=signal.find_peaks(np.r_[0.,score,0.],height=.23,distance=n)[0]-1
        peaks.extend((int(i*2),speed,float(score[i])) for i in indices)
    selected=[]
    for row in sorted(peaks,key=lambda v:-v[2]):
        if all(abs(row[0]-other[0])>FS//4 for other in selected): selected.append(row)
    return sorted(selected)

def scan(tile):
    j,lo,hi,stop=tile
    # Search the entire block even when the expected clock has wandered.
    start=max(0,lo-FS//4)
    raw=PCM[start:min(stop,hi+FS//4)]
    return j,[(start+n,s,r) for n,s,r in wide_tags(raw) if lo<=start+n<hi]

def locate(rec,candidates):
    h=rec['header']
    speed=1+rec['control_stats']['speed_fraction_p05_p50_p95'][1]
    gf=PS[h['profile']]['group_frames']
    assert gf%48==0
    step=gf+HALVES+2*WIDE_GUARD
    origin=rec['control']['end']
    first=origin+(GUARD+WIDE_GUARD)/speed
    valid=[]
    anchor,idx=first,0
    # Known public spacing is reset at every observed probe. No header-only long extrapolation.
    # Fit local spacing from successive probe positions, for locating common supports only.
    for pos,s,rho in sorted(candidates):
        i=idx+round((pos-anchor)*speed/step)
        if not 0<=i<h['groups'] or (valid and i<=valid[-1][0]):
            continue
        predicted=anchor+(i-idx)*step/speed
        if abs(pos-predicted)>.34*step:
            continue
        if valid:
            elapsed=pos-anchor
            measured=(i-idx)*step/elapsed
            if .95<=measured<=1.05:
                speed=measured
        valid.append((i,pos,s,rho))
        anchor,idx=pos,i
    points={v[0]:v[1:] for v in valid}
    # Interpolate an erased probe from its neighbours; decode the same raw window on both arms.
    # No gain estimate or chirp clock from a different group is carried over.
    xi=[-1]+[v[0] for v in valid]
    slope=1+rec['control_stats']['speed_fraction_p05_p50_p95'][1]
    xp=[first-step/slope]+[v[1] for v in valid]
    xi.append(h['groups'])
    xp.append(xp[-1]+(xi[-1]-xi[-2])*step/speed)
    jobs=[]
    for i in range(h['groups']):
        pos=round(float(np.interp(i,xi,xp)))
        local=points.get(i)
        # Compute common aperture from the locally measured inter-probe interval.
        if i+1<h['groups']:
            next_probe=float(np.interp(i+1,xi,xp))
            ds=step/(next_probe-pos)
        elif i:
            ds=step/(pos-np.interp(i-1,xi,xp))
        else:
            ds=slope
        ds=float(np.clip(ds,.95,1.05))
        lo=max(origin,round(pos+(HALVES+WIDE_GUARD)/ds-.105*FS))
        hi=min(rec['next_frame'],len(PCM),round(pos+(HALVES+WIDE_GUARD+gf)/ds+.065*FS))
        jobs.append((dict(h,first_gid=h['first_gid']+i,groups=1),min(lo,hi),hi,pos,local))
    return jobs
