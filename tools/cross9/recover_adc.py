"""Cold stereo S16/Cross9 receiver. No source, master, expected digest or earlier rows as inputs."""
import argparse, multiprocessing as mp, time, subprocess, json, hashlib, os, sys
from pathlib import Path
from datetime import datetime,timezone
from dsp import cc,fb,codec,np,coherent_design,soft_group,getslots
from locate_controls import clocks,timed
from cross_grade import assemble
from cross_outer import inspect_packet,DEPTH
here=Path(__file__).resolve().parent
PCM=None
def write(path,data):
    with path.open('x') as f:json.dump(data,f,separators=(',',':'),allow_nan=False);f.write('\n')
def stamp():return datetime.now(timezone.utc).isoformat()
def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def admit(rows,k,word,h):
    inspect_packet(word,h['edition'],h['first_gid'],k)
    if k in rows and rows[k]!=word:raise ValueError('Conflicting CRC-checked packets')
    rows[k]=word
def pooled(slots,rows,h,streaming=False):
    X,_=coherent_design(slots,False)
    def collect(observed, fast):
        trail=[len(observed)]
        for _ in range(5):
            soft=soft_group(slots,X,observed,streaming=fast)
            for k,word in enumerate(soft):
                if k in observed:continue
                pkt=fb.decode_word(word,k,h['edition'],h['first_gid'])
                if pkt:admit(observed,k,pkt,h)
            trail.append(len(observed))
            if len(observed)==20 or trail[-1]==trail[-2]:break
        return trail
    if not streaming:
        return collect(rows,False)
    candidates=rows.copy()
    try:
        trail=collect(candidates,True)
        if len(candidates)==20:
            rows.update(candidates)
            return trail
    except np.linalg.LinAlgError:
        pass
    # Refit difficult groups on the original seeds, then reconcile all checked rows.
    trail=collect(rows,False)
    for k,word in candidates.items():
        admit(rows,k,word,h)
    return trail
def attempt(task,streaming=False):
    job,speed,method,seed=task;h,lo,hi,pos,local=job
    start=time.process_time();raw=PCM[lo:hi]
    gid=h['first_gid'];ed=h['edition']
    details=dict(gid=gid,window=[lo,hi],pcm_sha256=hashlib.sha256(raw.tobytes()).hexdigest(),probe_detected=local is not None,probe_frame=pos,
                 spacing_speed=speed,chirp_centering_speed=h['centering_speed'])
    rows={};timings=[];trail=[];detected=None
    for key,v in seed.items():admit(rows,key,v,h)
    if len(raw)>=48000//8:
        if method=='pooled':
            slots,b=getslots(raw,h['profile'],speed);detected=len(slots)
            if slots:trail=pooled(slots,rows,h,streaming);timings.append([lo+b[0],lo+b[1]])
        else:
            ratio=h['centering_speed'] if method=='legacy-chirp' else speed
            subset,precise=cc.centered(raw,ratio)
            def collect(fit):
                gs,_=cc.ordinary_collect(subset,0,h,fit);cc.map_frames(gs,lo,precise)
                for rec in gs:
                    assert rec['gid']==gid and rec['edition']==ed
                    timings.append([rec['first'],rec['end']])
                    for k,v in rec['packets'].items():admit(rows,int(k),bytes.fromhex(v),h)
            collect({'usable':False})
            if len(rows)<20 and local:
                fit=cc.five_receive.estimate(PCM,pos,local[1],cc.five_receive.WIDE,fb.rx.SCALE)
                if fit.get('usable'):collect(cc.five_receive.neutral(fit,0))
            if len(rows)<20:
                record=fb.run((h,dict(details,chirp_centering_speed=ratio),{k:v.hex() for k,v in rows.items()}))
                trail=record['checked_iterations'];detected=record['located_slots']
                if record['first'] is not None:timings.append([record['first'],record['end']])
                for k,v in record['packets'].items():admit(rows,int(k),bytes.fromhex(v),h)
            # Retry the shared filter once with any CRC seeds just gained by the older branch.
            if len(seed)<len(rows)<20:
                slots,b=getslots(raw,h['profile'],speed)
                if slots:trail+=pooled(slots,rows,h);timings.append([lo+b[0],lo+b[1]])
    if any(not lo<=a<b<=hi for a,b in timings):raise ValueError('Invalid group timing')
    record=None
    if timings and rows:
        record=dict(gid=gid,edition=ed,first=min(x[0] for x in timings),end=max(x[1] for x in timings),
                    packets={str(k):v.hex() for k,v in sorted(rows.items())},checked=sorted(rows))
    return h['event'],details,record,dict(gid=gid,method=method,slots=detected,trail=trail,checked=len(rows),cpu_s=time.process_time()-start)
def scan_timed(job):
    t=time.process_time();eid,hits=cc.five_receive.scan(job);return eid,hits,time.process_time()-t
def main():
    global PCM
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('wav',type=Path);ap.add_argument('out',type=Path)
    ap.add_argument('--edition',type=int,required=True);ap.add_argument('--workers',type=int,default=16)
    ap.add_argument('--continue-after-scan',action='store_true',help='Use the fresh control scan in this run directory; the WAV SHA-256 must match.')
    a=ap.parse_args();adc=a.wav.resolve();dest=a.out.resolve();ed=a.edition
    if not 1<=a.workers<=16:ap.error('1..16 workers required')
    os.umask(0o077);os.chdir(here/'runtime/frozen')
    run_start=clocks();start_utc=stamp()
    if not a.continue_after_scan:
        subprocess.run([sys.executable,here/'locate_controls.py',adc,dest,'--workers',str(a.workers)],check=True)
    info=json.loads((dest/'headers.json').read_text())
    ht=json.loads((dest/'header-timing.json').read_text())
    if ht['adc_sha256']!=sha(adc) or ht['headers_sha256']!=sha(dest/'headers.json'):raise ValueError('Header scan and ADC do not match')
    phases={'controls':ht};t=clocks()
    records=[r for r in info['records'] if r['header']['edition']==ed and r['header'].get('outer')=='EACG0901']
    if not records:
        write(dest/'status.json',dict(outcome='NO_MATCH',edition=ed,checked_controls=0));return 3
    records=sorted(records,key=lambda r:r['tag_frame']);hs=[r['header'] for r in records]
    expected=0;ids=[h['event'] for h in hs];continuous=ids==list(range(len(hs)))
    for r,h in zip(records,hs):
        if r['control']['gid']!=60000+h['event'] or r['control']['edition']!=ed:raise ValueError('Control identity mismatch')
        continuous &= h['first_gid']==expected;expected=h['first_gid']+h['groups']
        if h['groups'] and (fb.PS[h['profile']]['qam']!=16 or fb.PS[h['profile']]['row_frames']!=3432):raise ValueError('Unsupported payload profile')
    bookends=[h['role'] for h in hs[:2]]==['START','START'] and [h['role'] for h in hs[-2:]]==['END','END']
    if not continuous or not bookends:
        write(dest/'status.json',dict(outcome='INCOMPLETE_CONTROLS',event_ids=ids,edition=ed));return 3
    f=cc.five_receive;PCM=cc.chirp_locator.open_pcm(adc);fb.pcm=PCM;f.PCM=PCM
    assert len(PCM)==info['frames']==info['search_end_frame']
    tasks=[];found={i:[] for i in ids};windows={i:{} for i in ids};merged={i:{} for i in ids}
    for r in records:
        h=r['header'];eid=h['event'];num=h['groups']
        if not num:continue
        step=fb.PS[h['profile']]['group_frames']+f.HALVES+2*f.WIDE_GUARD
        begin=r['control']['end'];stop=min(len(PCM),r['next_frame'],begin+round((f.GUARD+num*step)/.95)+12000)
        tasks.extend((eid,i,min(stop,i+144000),stop) for i in range(begin,stop,144000))
    obs=dest/'observed'
    for arm in ('baseline','spectrum'):(obs/arm).mkdir(parents=True)
    def emit(arm):
        for r in records:
            eid=r['header']['event'];groups=[v for k,v in sorted(merged[eid].items()) if v]
            write(obs/arm/f'{eid:03}.json',dict(r,groups=groups,windows=[v for k,v in sorted(windows[eid].items())]))
        write(obs/arm/'capture.json',dict(edition=ed,frames=len(PCM),searched_frames=len(PCM),method='cold standalone receiver',adc_sha256=ht['adc_sha256']))
    def packets(eid,g):
        rec=merged[eid].get(g);return {int(k):bytes.fromhex(v) for k,v in rec['packets'].items()} if rec else {}
    def deficits():
        ids=set()
        for h in hs:
            for start in range(h['first_gid'],h['first_gid']+h['groups'],DEPTH):
                gs=range(start,min(start+DEPTH,h['first_gid']+h['groups']))
                counts={g:len(packets(h['event'],g)) for g in gs}
                if sum(counts.values())<17*len(gs):ids.update(g for g,k in counts.items() if k<20)
        return ids
    alljobs={}
    with mp.get_context('fork').Pool(a.workers) as pool:
        scan_cpu=0.
        for eid,peaks,cpu in pool.imap_unordered(scan_timed,tasks):
            found[eid].extend(peaks);scan_cpu+=cpu
        for r in records:
            h=r['header']
            if not h['groups']:continue
            jobs=cc.locate_payloads(r,found[h['event']]);step=fb.PS[h['profile']]['group_frames']+f.HALVES+2*f.WIDE_GUARD
            for i,job in enumerate(jobs):
                prev=jobs[max(0,i-1)];nex=jobs[min(len(jobs)-1,i+1)]
                interval=nex[3]-prev[3];speed=(nex[0]['first_gid']-prev[0]['first_gid'])*step/interval if interval>0 else job[0]['centering_speed']
                if not .94<=speed<=1.06:speed=job[0]['centering_speed']
                g=job[0]['first_gid']
                if g in alljobs:raise ValueError('Duplicate gid')
                alljobs[g]=(job,speed)
        phases['locate_windows']=dict(**timed(t),worker_cpu_s=scan_cpu);print('windows',len(alljobs),phases['locate_windows'],flush=True)
        for method in ('pooled','legacy-chirp','legacy-spacing'):
            t=clocks();gids=sorted(alljobs if method=='pooled' else deficits())
            queue=[(*alljobs[g],method,packets(alljobs[g][0][0]['event'],g)) for g in gids]
            log=[]
            for i,(eid,w,rec,measure) in enumerate(pool.imap_unordered(attempt,queue)):
                g=w['gid'];prev=windows[eid].setdefault(g,w)
                if prev!=w:raise ValueError('Window changed')
                if rec:
                    old=merged[eid].get(g)
                    if old:
                        if any(rec['packets'].get(k)!=v for k,v in old['packets'].items()): raise ValueError('Row conflict or loss')
                        rec['first']=min(rec['first'],old['first']);rec['end']=max(rec['end'],old['end'])
                    merged[eid][g]=rec
                log.append(measure)
                if (i+1)%200==0:print(method,i+1,'of',len(queue),flush=True)
            phases[method]=dict(**timed(t),groups=len(log),worker_cpu_s=sum(l['cpu_s'] for l in log),pending_groups=len(deficits()))
            write(dest/(method+'.json'),sorted(log,key=lambda z:z['gid']))
            print(method,phases[method],flush=True)
            if method=='pooled':emit('baseline')
    emit('spectrum')
    t=clocks();write(dest/'candidate-seal.json',dict(utc=stamp(),adc_sha256=ht['adc_sha256'],observations={str(x.relative_to(obs)):sha(x) for x in sorted(obs.glob('*/*.json'))}))
    plan=dict(edition=ed,events=hs)
    events={i:{g:packets(i,g) for g in merged[i]} for i in ids}
    rows,blocks,checked=assemble(plan,events);order=sorted(rows)
    fpath=dest/'blind-ordered-available.bin'
    with fpath.open('xb') as fp:
        for i in order:fp.write(rows[i])
    miss=sorted(set(range(expected*17))-set(rows));direct=sum(k<17 for x in events.values() for group in x.values() for k in group)
    for b in blocks:b['margin']=b['checked']-17*b['physical_groups']
    phases['seal_and_assemble']=timed(t)
    # Pool CPU in the acquisition and retry phases is accounted separately in worker receipts.
    out=dict(outcome='BLIND_COMPLETE' if not miss else 'PARTIAL',seal_utc=stamp(),edition=ed,controls=[60000+i for i in ids],checked_coded=checked,
        windows=len(alljobs),located_probes=sum(w['probe_detected'] for by in windows.values() for w in by.values()),direct_source=direct,outer_repaired=len(rows)-direct,
        missing_indices=miss,blocks=blocks,ordered_bytes=fpath.stat().st_size,sha256=sha(fpath),phases=phases,workers=a.workers,start_utc=start_utc,total=timed(run_start),resumed_control_scan=a.continue_after_scan)
    write(dest/'blind-assembly.json',out)
    print(out['outcome'],checked,out['ordered_bytes'],flush=True)
    return 0 if not miss else 2
if __name__=='__main__':sys.exit(main())
