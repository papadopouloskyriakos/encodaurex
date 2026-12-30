"""Fallback clock and equalizer trials on one physical window."""
from unittest.mock import patch
import rx
from chirp_prior import correct
from cross_outer import inspect_packet
import physical as p
from equalizers import symbol_equalizer as legacy_equalize, tracked_equalizer

def collect(raw, origin, header, fit):
    samples, first, speed = correct(raw, rx.SCALE, origin, fit)
    edition, gid = header['edition'], header['first_gid']
    packets, timing = {}, []
    trials = []

    def receive(clock, model):
        groups, stats = rx.observed(samples, 0, header['profile'], clock)
        for group in groups:
            if (group['edition'], group['gid']) != (edition, gid):
                continue
            additions = group.get('cross_packets', {})
            if not additions:
                continue
            timing.append((group['first'], group['end']))
            for row, value in additions.items():
                row = int(row)
                inspect_packet(bytes.fromhex(value), edition, gid, row)
                if row in packets and packets[row] != value:
                    raise ValueError('Conflicting checked packets')
                packets[row] = value
        trials.append({'clock':clock, 'model':model, 'detections':stats['detections'],
                       'retained_rows':len(packets)})
    for clock in ('robust_slope', 'pilot_phase', 'common_crystal'):
        receive(clock, 'stock')
        if len(packets) == p.N:
            break
    if len(packets) < p.N:
        models = [('historical_symbol_eq', legacy_equalize, rx.dense_refine), ('pilot_decision_tracked_eq', tracked_equalizer, tracked_equalizer)]
        for label, eq1, eq2 in models:
            with patch.object(p.Modem, 'equalize', eq1), patch.object(rx, 'stereo_eq', eq2):
                receive('pilot_phase', label)
            if len(packets) == p.N:
                break
    if not packets:
        return [], trials
    group = dict(edition=edition, gid=gid, checked=sorted(packets),
                 packets={str(i):packets[i] for i in sorted(packets)},
                 first=round(first + min(a for a,b in timing)/speed),
                 end=round(first + max(b for a,b in timing)/speed))
    return [group], trials
