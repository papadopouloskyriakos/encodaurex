"""S16 likelihoods and bounded equalization retries."""
from copy import copy
import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter
from scipy.special import logsumexp
import physical as p
ORIGINAL=p.Modem.equalize
LEVELS=np.array([-3.,-1.,1.,3.])/np.sqrt(10)

def refine(est):
    # Use neighbouring hard decisions only. Keep the target symbol out of its own local fit.
    w=np.hanning(27)
    w[len(w)//2]=0
    result=est.copy()
    for _ in range(2):
        ideal=p.symbols(p.decisions(result,4),4)
        for lane in (0,1):
            q=ideal[:,lane]
            cross=np.convolve(est[:,lane]*q.conj(),w,'same')
            power=np.convolve(abs(q)**2,w,'same')
            g=cross/np.maximum(power,1e-14)
            gain=np.clip(abs(g),.8,1.25)*np.exp(1j*np.clip(np.angle(g),-.30,.30))
            result[:,lane]=est[:,lane]/gain
    return result

def llr(estimate, variance):
    result = []
    # Equal priors on the four one-dimensional levels, marginalize the other bit.
    for v in (estimate.real, estimate.imag):
        likelihood = -(v[...,None]-LEVELS)**2 / (2*variance[None,None,:,None])
        for ones in (LEVELS < 0, abs(LEVELS) > 2/np.sqrt(10)):
            result.append(logsumexp(likelihood[...,~ones],axis=-1) -
                          logsumexp(likelihood[...,ones],axis=-1))
    return np.stack(result,axis=-1)

def symbol_equalizer(modem,z):
    joined=copy(modem)
    joined.data=np.arange(len(modem.fixed))
    initial,residual=ORIGINAL(joined,z)
    data=modem.data
    pilot=modem.pilots
    known=np.r_[modem.train[2:-2],pilot]
    observed=initial.copy()
    # Local amplitude anchor from three public pilots. Retain the frozen phase estimator.
    for lane in range(2):
        gain=abs(initial[pilot,lane]/modem.fixed[pilot,lane])
        gain=np.clip(median_filter(gain,size=3,mode='nearest'),.125,8.)
        at=np.r_[data,pilot]
        observed[at,lane]/=np.interp(at,pilot,gain)
    # Five symbol-spaced taps from each received lane, regularized toward passthrough.
    lag=2
    padded=np.pad(observed,((lag,lag),(0,0)))
    design=np.concatenate([padded[i:i+len(observed)] for i in range(2*lag+1)],axis=1)
    prior=np.zeros((design.shape[1],2))
    prior[2*lag:2*lag+2]=np.eye(2)
    predicted=observed.copy()
    use=np.r_[known,data]
    for _ in range(3):
        current=refine(predicted[data])
        nearest=p.symbols(p.decisions(current,4),4)
        target=np.vstack((modem.fixed[known],nearest))
        for lane in range(2):
            d=abs(current[:,lane]-nearest[:,lane])
            weights=np.r_[np.full(len(known),2.),np.clip((.36-d)/.18,0.,1.)]
            w=weights[:,None]
            m=np.vstack((design[use]*w,2.*np.eye(len(prior))))
            rhs=np.r_[target[:,lane]*weights,2.*prior[:,lane]]
            coeff=np.linalg.lstsq(m,rhs,rcond=None)[0]
            predicted[:,lane]=design@coeff
    return predicted[data],residual

def tracked_equalizer(modem, received):
    data = modem.data
    fixed = modem.fixed
    training = modem.train[2:-2]
    pilots = modem.pilots
    known = np.r_[training, pilots]
    rows = np.arange(len(fixed))
    lag = np.arange(-7, 8) * .5
    loc = (rows[:,None] + lag) * modem.sps
    features = np.concatenate([np.interp(loc, np.arange(len(received)), received[:,lane])
                               for lane in range(2)],axis=1)
    features /= max(1e-12,p.rms(features[training]))
    outputs = []
    residual = []
    for lane in range(2):
        sl = slice(lane*len(lag),(lane+1)*len(lag))
        a = features[:,sl]
        ridge = .2 * np.eye(len(lag))
        coef = np.linalg.lstsq(np.vstack((a[training],ridge)),np.r_[fixed[training,lane],np.zeros(len(lag))],rcond=None)[0]
        base = np.zeros(features.shape[1],complex)
        base[sl] = coef
        pred = features @ base
        residual.append(float(p.rms(pred[training]-fixed[training,lane])))
        obs = pred[pilots] * fixed[pilots,lane].conj()
        phase = np.interp(rows,np.r_[training[-1],pilots],np.unwrap(np.angle(np.r_[1.,obs])))
        gain = np.ones(len(rows))
        for i in range(5):
            pts = pred * np.exp(-1j * phase) / gain
            decision = (2*np.rint((pts.real*np.sqrt(10)+3)/2).clip(0,3)-3
                        +1j*(2*np.rint((pts.imag*np.sqrt(10)+3)/2).clip(0,3)-3)) / np.sqrt(10)
            err = abs(pts-decision)
            wt = np.zeros(len(rows))
            wt[data] = np.clip(1-(err[data]/.39)**2,0,.95)
            decision[known] = fixed[known,lane]
            wt[known] = 2.5
            cross = pred * np.exp(-1j*phase) * decision.conj()
            energy = gaussian_filter1d(wt*abs(decision)**2,9)
            smoothed = gaussian_filter1d(wt*cross,9)/np.maximum(energy,1e-12)
            phase += np.angle(smoothed)
            gain = np.clip(abs(smoothed),.4,1.7)
            w = np.sqrt(wt)
            mat = features * w[:,None]
            target = w * gain * np.exp(1j*phase) * decision
            ridge = .65 if i==0 else .45
            coef = np.linalg.solve(mat.conj().T @ mat + ridge**2*np.eye(mat.shape[1]),
                                    mat.conj().T @ target + ridge**2*base)
            pred = features @ coef
        outputs.append((pred*np.exp(-1j*phase)/gain)[data])
    return np.column_stack(outputs),residual
