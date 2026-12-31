"""Assemble checked physical observations before comparing against the sealed source."""
import argparse
import hashlib
import json
from pathlib import Path

from cross_outer import CONTROL_EXTENSION, DEPTH, decode_block, inspect_packet
from plan import write
from radio import descriptor, p

N = p.K * p.SIZE


def load(path):
    return json.loads(path.read_text())


def checked_events(directory, manifest):
    found = {}
    controls = {}
    for path in sorted(directory.glob('[0-9][0-9][0-9].json')):
        record = load(path)
        h = record['header']
        event_id = h['event']
        if h['edition'] != manifest['edition'] or h.get('outer') != CONTROL_EXTENSION.decode():
            continue
        if event_id in found or not 0 <= event_id < len(manifest['events']):
            raise ValueError('Duplicate or unexpected protected allocation')
        planned = manifest['events'][event_id]
        if any(h[k] != planned[k] for k in ('event','role','slot_zero_based','visit','first_gid','groups','profile')):
            raise ValueError('Allocation differs from manifest')
        control = record['control']
        if (control['edition'],control['gid']) != (h['edition'],60000 + event_id):
            raise ValueError('Invalid protected control identity')
        prefix = b'EAWIDE01' + descriptor(h['edition'], h, h['source_sha256'])[8:] + CONTROL_EXTENSION
        rows = [bytes.fromhex(control['sources'][str(i)]) for i in range(p.K)]
        if not all(len(row) == p.SIZE and row.startswith(prefix) for row in rows):
            raise ValueError('Inconsistent protected control descriptor')
        if h['source_sha256'] != manifest['source_sha256']:
            raise ValueError('Protected source digest differs from manifest')
        controls[event_id] = b''.join(rows)
        groups = {}
        for g in record['groups']:
            gid = g['gid']
            if g['edition'] != h['edition'] or not h['first_gid'] <= gid < h['first_gid'] + h['groups'] or gid in groups:
                raise ValueError('Unexpected or duplicate physical group')
            rows = {int(i):bytes.fromhex(x) for i,x in g['packets'].items()}
            if sorted(rows) != sorted(g['checked']):
                raise ValueError('Checked row set differs from packet set')
            for i,packet in rows.items():
                inspect_packet(packet, h['edition'], gid, i)
            groups[gid] = rows
        found[event_id] = groups
    return found, controls


def assemble(manifest, events):
    output, blocks = {}, []
    checked_count = 0
    for e in manifest['events']:
        groups = events.get(e['event'], {})
        boundary = e['first_gid'] + e['groups']
        for first in range(e['first_gid'], boundary, DEPTH):
            depth = min(DEPTH, boundary-first)
            received = {(gid-first)*p.N+i: word for gid in range(first, first+depth)
                        for i,word in groups.get(gid,{}).items()}
            checked_count += len(received)
            rows = decode_block(received, manifest['edition'], first, depth)
            output.update(rows)
            blocks.append(dict(first_gid=first, physical_groups=depth, checked=len(received),
                               source_rows_recovered=len(rows), exact_size=len(rows)==p.K*depth))
    return output, blocks, checked_count


def readback(tape, obs, out, payload_out=None):
    m = load(tape/'manifest.json')
    base, controls = checked_events(obs/'baseline',m)
    retry, second_controls = checked_events(obs/'spectrum',m)
    if controls != second_controls:
        raise ValueError('Receivers saw different control bodies')
    # Qualify each baseline and retry against the same physical windows.
    for event_id in controls:
        name = f'{event_id:03}.json'
        snapshots = []
        for arm in ('baseline','spectrum'):
            record = load(obs/arm/name)
            snapshots.append([(w['gid'],w['window'],w['pcm_sha256']) for w in record['windows']])
        if snapshots[0] != snapshots[1]:
            raise ValueError('Mismatched PCM supports for retry')
    pooled = {}
    for event_id in controls:
        pooled[event_id] = {}
        for gid in sorted(base[event_id].keys() | retry[event_id].keys()):
            rows = dict(base[event_id].get(gid,{}))
            for i,word in retry[event_id].get(gid,{}).items():
                if i in rows and rows[i] != word:
                    raise ValueError('Checked row conflict across receivers')
                rows[i] = word
            pooled[event_id][gid] = rows
    assembled = {arm:assemble(m, observed) for arm,observed in [('baseline',base),('with_retry',pooled)]}
    # Reference bytes are opened only after the two receivers and outer repair have finished.
    source = (tape/'source.bin').read_bytes()
    sealed_controls = (tape/'control-source.bin').read_bytes()
    if len(source) != m['unique_bytes'] or hashlib.sha256(source).hexdigest() != m['source_sha256']:
        raise ValueError('Bad sealed source')
    exact_controls = sorted(eid for eid,body in controls.items() if body == sealed_controls[eid*N:(eid+1)*N])
    arms = {}
    for name,(rows,blocks,checked) in assembled.items():
        ordered = b''.join(b for i,b in sorted(rows.items()))
        wrong = [i for i,b in rows.items() if b != source[i*p.SIZE:(i+1)*p.SIZE]]
        exact = len(ordered) - len(wrong)*p.SIZE
        full = ordered == source and sorted(rows) == list(range(len(source)//p.SIZE))
        ends = [e['event'] in exact_controls for e in m['events'] if e['role']=='END']
        arms[name] = dict(checked_physical_rows=checked,unique_matched_bytes=exact,
                          recovered_sha256=hashlib.sha256(ordered).hexdigest(),
                          wrong_indices=wrong, full_source_match=full,
                          complete_blocks=sum(b['exact_size'] for b in blocks), blocks=blocks,
                          terminal_markers=ends,
                          file_pass=bool(full and len(exact_controls)==len(m['events']) and ends==[True,True]))
        if name == 'with_retry' and payload_out is not None and arms[name]['file_pass']:
            with payload_out.open('xb') as recovered:
                recovered.write(ordered)
    result = dict(edition=m['edition'],source_sha256=m['source_sha256'],matched_control_ids=exact_controls,
                  scope='File readback. Physical tape requires separate hardware write/read and tail evidence.',
                  arms=arms)
    write(out,result)
    print({k:(v['checked_physical_rows'],v['complete_blocks'],v['unique_matched_bytes'],v['file_pass'])
           for k,v in arms.items()},flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for arg in ('tape','observations','out'):
        parser.add_argument(arg,type=Path)
    parser.add_argument('--payload-out', type=Path,
                        help='Save the ordered tape-derived application bytes if the complete file and controls pass')
    a=parser.parse_args()
    readback(a.tape,a.observations,a.out,a.payload_out)
