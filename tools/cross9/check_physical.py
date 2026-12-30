"""Bind a completed file readback to the recorded write, read and physical PCM evidence."""
import argparse
import hashlib
import json
from pathlib import Path
from scipy.io import wavfile


def read(file):
    return json.loads(file.read_text())


def require(value,message):
    if not value:
        raise ValueError(message)


def digest(file):
    with file.open('rb') as data:
        return hashlib.file_digest(data, 'sha256').hexdigest()


MINIMUM_TAIL_FRAMES = 300000


def terminal_tail_verified(proof, edition, expected_ids, offline_ends, frames, retained):
    """Bind live and closed-file tails independently on the ADC frame clock."""
    if (len(expected_ids) != 2 or proof.get('kind') != 'both_ends_and_tail'
            or proof.get('edition') != edition or proof.get('end_control_gids') != expected_ids):
        return False
    ends = proof.get('end_frames')
    saved = proof.get('saved_frames')
    if not isinstance(ends, list) or len(ends) != 2:
        return False
    counts = [*ends, *offline_ends, saved, retained]
    if len(offline_ends) != 2 or any(type(value) is not int for value in counts):
        return False
    first, last = ends
    return (0 < first < last and last + MINIMUM_TAIL_FRAMES <= saved <= frames
            and retained == frames - last and 0 < offline_ends[0] < offline_ends[1]
            and offline_ends[1] + MINIMUM_TAIL_FRAMES <= frames)


def certify(tape,adc,observations,grade,write_receipt,read_receipt):
    m=read(tape/'manifest.json')
    out,rec,wr=map(read,(grade,read_receipt,write_receipt))
    ed=m['edition']
    require(all(v['edition']==ed for v in (out,rec,wr)),'Mismatched tape edition')
    require(wr['master_wav_sha256']==digest(tape/'master.wav'),'Wrong master in hardware receipt')
    require(rec['full_wav_sha256']==digest(adc),'Wrong physical capture')
    fs,pcm=wavfile.read(adc,mmap=True)
    require((fs,pcm.shape,pcm.dtype.name)==(48000,(rec['physical_stereo_frames'],2),'int32'),'Unexpected physical format')
    expected=m['payload_groups']
    bounds,windows,controls={},{},{}
    group_sets=[]
    for arm in ('baseline','spectrum'):
        this_arm={}
        for file in sorted((observations/arm).glob('[0-9][0-9][0-9].json')):
            r=read(file)
            h=r['header']
            if h['edition']!=ed or h.get('outer')!='EACG0901':
                continue
            controls[h['event']]=r['control']['end']
            for w in r['windows']:
                gid,lo,hi=w['gid'],*w['window']
                require(0<=lo<=hi<=len(pcm),'PCM window beyond capture')
                if gid in this_arm:
                    raise ValueError('Duplicate PCM window')
                this_arm[gid]=(lo,hi,w['pcm_sha256'])
                if gid not in windows:
                    require(hashlib.sha256(pcm[lo:hi].tobytes()).hexdigest()==w['pcm_sha256'],'Window differs from ADC')
                    windows[gid]=this_arm[gid]
                require(windows[gid]==this_arm[gid],'Receivers used different PCM')
            for g in r['groups']:
                if g['packets']:
                    lo,hi,_=this_arm[g['gid']]
                    require(lo<=g['first']<g['end']<=hi,'Group endpoints outside physical window')
                    bounds.setdefault(g['gid'],(g['first'],g['end']))
        group_sets.append(set(this_arm))
    require(group_sets[0]==group_sets[1],'Receiver group windows disagree')
    proof=rec.get('live_terminal_proof') or {}
    terminal_events=[e for e in m['events'] if e['role']=='END']
    offline_ends = [controls[e['event']] for e in terminal_events if e['event'] in controls]
    tail = (len(pcm)-offline_ends[1])/fs if len(offline_ends)==2 else None
    transport_clean = (wr['xruns']==0 and rec['capture_xruns']==0 and wr['drained_frames']==m['frames']
                       and rec.get('playback_frames')==0)
    terminal_ok = terminal_tail_verified(proof, ed, [e['control_gid'] for e in terminal_events],
                                         offline_ends, len(pcm), rec.get('retained_tail_frames'))
    durations=dict(active_master=m['active_seconds'],whole_master=m['seconds'],entire_saved_adc=len(pcm)/fs)
    if 0 in bounds and expected-1 in bounds:
        durations['measured_first_to_last_payload']=(bounds[expected-1][1]-bounds[0][0])/fs
    results={}
    for a,g in out['arms'].items():
        n=g['unique_matched_bytes']
        results[a]=dict(physical_pass=bool(g['file_pass'] and transport_clean and terminal_ok
                                and len(windows)==expected and g['recovered_sha256']==m['source_sha256']),
                        verified_bytes=n,complete_blocks=g['complete_blocks'],direct_checked_rows=g['checked_physical_rows'],
                        kbps={k:8*n/t/1000 for k,t in durations.items()})
    return dict(edition=ed,master_sha256=wr['master_wav_sha256'],adc_sha256=rec['full_wav_sha256'],
                source_sha256=m['source_sha256'],window_count=len(windows),send_xruns=wr['xruns'],
                capture_xruns=rec['capture_xruns'],live_ends_and_tail=terminal_ok,
                seconds_after_offline_second_end=tail,denominator_seconds=durations,arms=results)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for key in ('tape','adc','observations','grade','write_receipt','read_receipt','output'):
        parser.add_argument(key,type=Path)
    a=parser.parse_args()
    result=certify(a.tape,a.adc,a.observations,a.grade,a.write_receipt,a.read_receipt)
    with a.output.open('x') as f:
        json.dump(result,f,indent=2)
        f.write('\n')
    print(json.dumps(result['arms'],indent=2))
