"""A bounded affine clock and diagonal in-band correction from two public chirps."""
import numpy as np
from scipy import fft, signal
from scipy.interpolate import CubicSpline

FS = 48000
HALF = 3840
NARROW = (1100, 3000)
WIDE = (1100, 9500)
SPEED_STEP = .00025
SEARCH_RADIUS = 384
SPECTRAL_LIMIT_DB = 4
MIN_LOCAL_CORR = .72


def reference(band):
    t = np.arange(HALF) / FS
    win = signal.windows.tukey(HALF, .12)
    return np.concatenate([win * signal.chirp(t, f, HALF / FS, g)
                           for f, g in (band, band[::-1])])


def vertex(values, i):
    if not 0 < i < len(values)-1:
        return float(i)
    a, b, c = values[i-1:i+2]
    return i + float(np.clip(.5*(a-c)/min(-1.e-15,a-2*b+c), -.5, .5))


def pilot_removed(x):
    # Applied only to estimate the wide probe, which carries its own timing tone.
    sos = signal.butter(4, [900,1060], btype="bandstop", fs=FS, output="sos")
    return signal.sosfiltfilt(sos, x, axis=0)


def estimate(pcm, frame, coarse_speed, band, scale):
    ref = reference(band)
    t = np.arange(len(ref))
    left = max(0, frame-SEARCH_RADIUS)
    right = min(len(pcm), frame+int(len(ref)/.95)+SEARCH_RADIUS)
    raw = pcm[left:right].astype(float)/scale
    if len(raw) < len(ref)/1.04:
        return dict(usable=False, reason="incomplete chirp")
    if band == WIDE:
        raw = pilot_removed(raw)
    analytic = signal.hilbert(raw, axis=0)
    ideal = signal.hilbert(ref)
    template = CubicSpline(t, ideal)
    energy = np.vstack((np.zeros(2), np.cumsum(abs(analytic)**2,axis=0)))

    def match(speed):
        n = int((len(ref)-1)/speed)+1
        tick = np.arange(n)*speed
        chirp = template(tick)
        corr = signal.fftconvolve(analytic, chirp[::-1,None].conj(), mode="valid",axes=0)
        scores = abs(corr)/np.sqrt(np.maximum(1.e-25, (energy[n:]-energy[:-n])*np.vdot(chirp,chirp).real))
        peaks = np.argmax(scores,axis=0)
        return (float(np.mean(scores[peaks,[0,1]])), float(speed),
                [left+vertex(scores[:,k],i) for k,i in enumerate(peaks)],
                scores[peaks,[0,1]].tolist())

    low, high = max(.96,coarse_speed-.008), min(1.04,coarse_speed+.008)
    initial = max((match(v) for v in np.arange(low, high+.000001, SPEED_STEP)),key=lambda a:a[0])
    tested = np.clip(initial[1]+np.arange(-10,11)*SPEED_STEP/10,.96,1.04)
    _, speed, starts, peaks = max((match(v) for v in tested),key=lambda a:a[0])
    center = np.mean(starts)
    delay = np.array(starts)-center
    freqs = (np.arange(1350,2751,200) if band==NARROW else np.arange(1600,9001,400))
    gains, weights, db_pairs = [], [], []
    for freq in freqs:
        db, coherence = [], []
        frac = (freq-band[0])/(band[1]-band[0])
        for mid in (HALF*frac, HALF*(2-frac)):
            bins = np.arange(round(mid)-146,round(mid)+147)
            original = ideal[bins]
            lane_db, lane_corr = [], []
            for k in (0,1):
                loc = starts[k]-left+bins/speed
                measured = np.interp(loc,np.arange(len(analytic)),analytic[:,k])
                cross = abs(np.vdot(original,measured))
                norm = max(np.vdot(original,original).real,1.e-25)
                lane_db.append(20*np.log10(max(cross/norm,1.e-15)))
                lane_corr.append(cross/np.sqrt(norm*max(np.vdot(measured,measured).real,1.e-25)))
            db.append(lane_db)
            coherence.append(lane_corr)
        gains.append(np.mean(db,axis=0))
        weights.append((np.min(coherence,axis=0)>=MIN_LOCAL_CORR)&(np.ptp(db,axis=0)<=3))
        db_pairs.append(dict(up_down_gain_db_relative_to_unit_peak=db,up_down_normalized_correlation=coherence))
    gains, weights = np.array(gains),np.array(weights)
    anchor = np.median(gains[weights]) if weights.any() else 0.
    eq = np.where(weights,np.clip(anchor-gains,-SPECTRAL_LIMIT_DB,SPECTRAL_LIMIT_DB),0.)
    valid = min(peaks)>=.38 and max(abs(delay))<=8
    return dict(usable=bool(valid), speed=speed, origin_adc_frame=float(center),
                receive_start_adc_frame_lr=starts, delay_from_center_adc_frames_lr=delay.tolist(),
                normalized_match_lr=peaks, measure_hz=freqs.tolist(), band_hz=list(band),
                subbands=db_pairs, reliable_lr=weights.tolist(), eq_db_lr=eq.tolist(),
                common_reference_gain_db_relative_to_unit_peak=float(anchor))


def correct(raw, scale, lo, fit):
    """Return float PCM in original count units and its affine physical frame coordinates."""
    if not fit["usable"]:
        return raw, float(lo), 1.
    speed,center = fit["speed"],fit["origin_adc_frame"]
    first = center + np.ceil((lo-center)*speed)/speed
    n = int(np.floor((lo+len(raw)-1-first)*speed))+1
    positions = first-lo + np.arange(n)/speed
    # Band-limited oversampling before fractional interpolation avoids base-rate roll-off.
    up = signal.resample_poly(raw.astype(float)/scale, 4, 1, axis=0, window=("kaiser",9))
    ix = np.clip(np.floor(4*positions).astype(int),1,len(up)-3)
    u = (4*positions-ix)[:,None]
    y = up[ix]+.5*u*(up[ix+1]-up[ix-1]+u*(2*up[ix-1]-5*up[ix]+4*up[ix+1]-up[ix+2]+u*(3*(up[ix]-up[ix+1])+up[ix+2]-up[ix-1])))
    pad = 1536
    nfft = fft.next_fast_len(len(y)+2*pad)
    f = fft.rfftfreq(nfft,1/FS)
    knots = np.r_[fit["band_hz"][0], fit["measure_hz"], fit["band_hz"][1]]
    for k in (0,1):
        db = np.r_[0.,np.asarray(fit["eq_db_lr"])[:,k],0.]
        weights = np.r_[0.,np.asarray(fit["reliable_lr"])[:,k],0.]
        delay = fit["delay_from_center_adc_frames_lr"][k]*speed
        phase = 2j*np.pi*f*delay/FS*np.interp(f,knots,weights)
        response = 10**(np.interp(f,knots,db)/20.)*np.exp(phase)
        data = fft.rfft(np.pad(y[:,k],(pad,pad)),nfft)
        y[:,k] = fft.irfft(data*response,nfft)[pad:pad+len(y)]
    return y*scale, float(first),speed
