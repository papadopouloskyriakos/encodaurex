"""Check a completed native release trial offline against independent hardware PCM."""

import argparse
import hashlib
import json
import math
import wave
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(root, source, reference, mode, device=None):
    def read(name):
        return json.loads((root / name).read_bytes())

    config = read('native.json')
    profile = read('profile.json')
    guard = read('guard/result.json')
    summary = read('evidence/summary.json')
    require(config['engine'] == 'native' and config['mode'] == profile['mode'] == mode
            and config['input_sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()
            and config.get('alsa_device') == device, 'wrong trial configuration')
    require(profile['state'] == guard['state'] == summary['status'] == 'COMPLETE'
            and profile['guard_returncode'] == guard['returncode'] == 0, 'unclean run')
    require(all(profile[key] is True for key in ('rollback_verified', 'dram_restored',
                'protections_unchanged', 'original_max_readback_verified'))
            and profile['cleanup_errors'] == [], 'incomplete rollback')
    require(profile['protections_before'] == guard['protections_before']
            == guard['protections_after'] == profile['protections_after'], 'protection drift')
    peak, limits = guard['peak'], guard['zone_limits_c']
    require(len(peak) == 8 and peak.keys() == limits.keys()
            and all(0 < temp < limits[key] for key, temp in peak.items()), 'thermal limits')
    require(summary['engine'] == 'native VIPLite DFP13', 'wrong worker')
    with wave.open(str(reference), 'rb') as wav:
        require((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (48000, 2, 2),
                'invalid reference format')
        samples = wav.getnframes()
        pcm = wav.readframes(samples)
    require(0 < samples <= 48000 * 1800 and len(pcm) == samples * 4, 'invalid reference length')
    sustained = mode == 'validation30'
    cycles = math.ceil(1800 * 48000 / samples) if sustained else 1
    if sustained:
        require(config['seconds'] == 1800 and not device and guard['continuous_measurement']
                and config['reference_sha256'] == hashlib.sha256(reference.read_bytes()).hexdigest()
                and guard['test_wall_seconds'] >= 1800, 'wrong sustained reference or duration')
    frames = cycles * samples
    require(summary['cycles'] == cycles and summary['frames'] == summary['playout']['samples'] == frames,
            'incomplete PCM stream')
    digest = hashlib.sha256()
    for _ in range(cycles):
        digest.update(pcm)
    require(digest.hexdigest() == summary['stream_pcm_sha256'], 'decoded PCM differs')
    require(summary['fixed_deadline_misses'] == summary['playout']['underruns']
            == summary['playout']['gap_seconds'] == 0, 'degraded playback')
    require(summary['end_monotonic'] - summary['origin_monotonic'] >= frames / 48000,
            'not a clocked sink')
    full = sum(min(48000, samples - index) > 149 * 320 for index in range(0, samples, 47520))
    per_cycle = math.ceil(samples / 47520)
    interrupts = guard['irq_after'] - guard['test_irq_before']
    require(full > 0 and summary['blocks'] == per_cycle * cycles
            and summary['npu_blocks'] == full * cycles
            and summary['cpu_tail_blocks'] == (per_cycle - full) * cycles
            and interrupts == full * cycles + 1, 'NPU activity or tail count differs')
    if device:
        require(device.startswith('hw:') and 0 < config['gain'] <= .25, 'not bounded hardware output')
        alsa = summary['alsa']
        require(alsa['device'] == device and alsa['frames'] == frames and alsa['closed'] is True
                and alsa['drained'] is True and alsa['xruns'] == alsa['suspends'] == 0, 'ALSA output failed')
    else:
        require('alsa' not in summary, 'unexpected hardware output')
    if not sustained and (not device or config.get('capture_wav', False)):
        require((root / 'evidence/playback.wav').read_bytes() == reference.read_bytes(),
                'saved WAV differs from reference')
    return dict(frames=frames, cycles=cycles, npu_interrupts=interrupts, hottest_c=max(peak.values()),
                final_equilibrium=profile['thermal_equilibrium'], output=device or 'clocked file validation',
                pcm='exact', rollback='verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'source', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('mode', choices=('playback', 'validation30'))
    parser.add_argument('--device')
    args = parser.parse_args()
    print(json.dumps(verify(args.root, args.source, args.reference, args.mode, args.device)))
