"""Compare bounded Cross9 retries on a copy of a weak block from a sealed ADC."""
import argparse
import hashlib
import json
import time
from pathlib import Path

import stream
from cross_outer import decode_block
from dsp import np
from scipy.io import wavfile


class Passage:
    """Overlay one transformed interval, preserving both channels and original frame coordinates."""
    def __init__(self, pcm, lo, samples):
        self.pcm, self.lo, self.samples = pcm, lo, samples

    def window(self, lo, hi):
        raw = self.pcm[lo:hi]
        start, stop = max(lo, self.lo), min(hi, self.lo + len(self.samples))
        if start < stop:
            raw = raw.copy()
            raw[start-lo:stop-lo] = self.samples[start-self.lo:stop-self.lo]
        return raw


def impair(pcm, windows, case):
    middle = len(windows)//2
    lo = windows[middle]['probe_frame']
    hi = windows[middle+1]['probe_frame']
    if case.startswith('drift'):
        lo, hi = windows[0]['probe_frame'], windows[-1]['window'][1]
        speed = float(case.removeprefix('drift')) / 100
        x = np.arange(hi-lo, dtype=float)
        length = len(x)-1
        # Zero displacement and unit speed at both joins. Peak local rate changes by abs(speed).
        warped = x + speed*length/(2*np.pi)*(1-np.cos(2*np.pi*x/length))
        samples = np.column_stack([np.interp(warped, x, pcm[lo:hi,lane]) for lane in (0,1)])
        samples = np.rint(samples).astype(pcm.dtype)
    elif case.startswith('drop'):
        length = int(case.removeprefix('drop')) * 48
        lo = (lo+hi-length)//2
        samples = np.zeros((length, 2), dtype=pcm.dtype)
    elif case in ('left-loss', 'right-loss'):
        samples = pcm[lo:hi].copy()
        samples[:, int(case == 'right-loss')] = 0
    else:
        assert case == 'clean'
        samples = pcm[lo:lo]
    return Passage(pcm, lo, samples)


class BlockFound(Exception):
    pass


class SelectBlock:
    def __init__(self, first):
        self.first = first
        self.jobs = []

    def block(self, pool, jobs, first):
        if first == self.first:
            self.jobs = list(jobs)
            raise BlockFound
        for _ in jobs:
            pass


def collect(jobs, method, observed, candidate=False):
    for i, job in enumerate(jobs):
        rows = observed[i]
        if len(rows) == 20:
            continue
        if candidate:
            header, raw, pos, lo, hi, speed, strength, spacing = job
            power = np.mean((raw[lo:hi].astype(float)/2**31)**2, axis=0)
            if min(power) < max(power)*.02:
                strong = int(np.argmax(power))
                raw = np.repeat(raw[:,strong:strong+1], 2, axis=1)
            else:
                # Interpolate the received chirp and adjacent-probe rate estimates.
                spacing = (speed + spacing) / 2
            job = header, raw, pos, lo, hi, speed, strength, spacing
        found, _ = stream.demod(job, method, rows)
        if any(found.get(k, v) != v for k, v in rows.items()):
            raise ValueError('conflicting checked rows')
        rows.update(found)


def compare(jobs, edition, first):
    observed = [{} for _ in jobs]
    required = 17 * len(jobs)
    results = []
    start, cpu = time.monotonic(), time.process_time()
    for label, method in [('pooled','pooled'), ('legacy-chirp','legacy-chirp'),
                          ('baseline','legacy-spacing'), ('candidate','pooled')]:
        if sum(map(len, observed)) < required:
            collect(jobs, method, observed, candidate=label=='candidate')
        packets = {20*g+i: data for g, rows in enumerate(observed) for i, data in rows.items()}
        decoded = decode_block(packets, edition, first, len(jobs))
        results.append((dict(method=label, checked=len(packets), spare=len(packets)-required,
                             wall_s=time.monotonic()-start, cpu_s=time.process_time()-cpu), decoded))
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('wav', 'cold', 'source', 'out'):
        p.add_argument(name, type=Path)
    p.add_argument('--first-group', type=int, required=True)
    args = p.parse_args()
    args.out.mkdir(mode=0o700)
    seal = json.loads((args.cold/'candidate-seal.json').read_text())
    with args.wav.open('rb') as fp:
        assert hashlib.file_digest(fp, 'sha256').hexdigest() == seal['adc_sha256']
    rate, pcm = wavfile.read(args.wav, mmap=True)
    assert rate == stream.FS and pcm.dtype == np.dtype('<i4') and pcm.shape[1] == 2
    headers = json.loads((args.cold/'headers.json').read_text())
    first = args.first_group
    record = next(r for r in headers['records'] if
                  r['header']['first_gid'] <= first < r['header']['first_gid']+r['header']['groups'])
    header = record['header']
    name = 'baseline/%03d.json' % header['event']
    raw = (args.cold/'observed'/name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == seal['observations'][name]
    depth = min(stream.DEPTH, header['first_gid']+header['groups']-first)
    windows = [w for w in json.loads(raw)['windows'] if first <= w['gid'] < first+depth]
    assert [w['gid'] for w in windows] == list(range(first,first+depth))
    cases = ['clean','drop10','drop30','drop100','left-loss','right-loss',
             'drift+0.5','drift-0.5','drift+1','drift-1']
    evaluations = []
    stream.fb.rx.SCALE = 2**31
    for case in cases:
        overlay = impair(pcm, windows, case)
        selected = SelectBlock(first)
        start, cpu = time.monotonic(), time.process_time()
        try:
            stream.allocation(overlay, record, selected, None)
        except BlockFound:
            pass
        assert len(selected.jobs) == depth
        locating = dict(cpu_s=time.process_time()-cpu, wall_s=time.monotonic()-start)
        trials = compare(selected.jobs, header['edition'], first)
        evaluations.append((case, [overlay.lo,overlay.lo+len(overlay.samples)], locating, trials))
        print(case, [t['checked'] for t, _ in trials], flush=True)

    # Grade only after every impairment and candidate in this read has finished.
    source = args.source.read_bytes()
    assert hashlib.sha256(source).hexdigest() == header['source_sha256']
    report = []
    for case, interval, locating, trials in evaluations:
        metrics = []
        for row, decoded in trials:
            wrong = sum(sum(a!=b for a,b in zip(data,source[i*368:(i+1)*368],strict=True))
                        for i,data in decoded.items())
            metrics.append(row | dict(correct_bytes=len(decoded)*368-wrong, wrong_bytes=wrong,
                                      missing_bytes=(17*depth-len(decoded))*368))
        report.append(dict(case=case, frames=interval, locate=locating, methods=metrics))
    receipt = dict(first_group=first, groups=depth, adc_sha256=seal['adc_sha256'], cases=report)
    (args.out/'results.json').write_text(json.dumps(receipt,indent=2)+'\n')


if __name__=='__main__':
    main()
