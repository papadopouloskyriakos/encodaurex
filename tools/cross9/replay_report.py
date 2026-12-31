"""Measure a joined stream.py/play.py file replay against the programme reference."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import wave

import numpy as np

from file_sink import clock_deadlines_met
from music import RATE, STRIDE, require


def measure_pcm(directory, reference, play):
    events = json.loads((directory/'events.json').read_text())
    holds = [event for event in events if event['event'] == 'hold']
    fence = play['omitted_by_restart_frames']
    signal_energy = error_energy = 0.
    peak = different = outside_tolerance = compared = hold_frames = 0
    digest = hashlib.sha256()
    with wave.open(str(directory/'accepted.wav')) as actual, wave.open(str(reference)) as ref:
        for wav in (actual, ref):
            require((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (2, 2, RATE),
                    'expected stereo PCM16 at 48 kHz')
        ref.setpos(fence)
        total = actual.getnframes()
        for event in holds + [None]:
            # Older receipts identify a hold by its preceding programme segment.
            stop = total if event is None else event.get('output_frame',
                min(ref.getnframes(), (event['after']+1)*STRIDE) - fence + hold_frames)
            require(actual.tell() <= stop <= total, 'hold outside accepted PCM')
            while actual.tell() < stop:
                count = min(RATE, stop-actual.tell())
                chunk = actual.readframes(count)
                source = ref.readframes(count)
                require(len(chunk) == len(source) == count*4, 'PCM exceeds reference or file')
                digest.update(chunk)
                samples = np.frombuffer(source, '<i2').astype(np.float64)
                delta = np.frombuffer(chunk, '<i2').astype(np.float64) - samples
                signal_energy += np.dot(samples, samples)
                error_energy += np.dot(delta, delta)
                peak = max(peak, int(np.max(abs(delta))))
                different += int(np.count_nonzero(delta))
                outside_tolerance += int(np.count_nonzero(abs(delta) > 4))
                compared += count
            if event is not None:
                count = event['frames']
                silence = actual.readframes(count)
                require(count > 0 and len(silence) == count*4 and not any(silence),
                        'hold length or samples disagree')
                digest.update(silence)
                hold_frames += count
        require(hold_frames == play['hold_frames'] and compared ==
                play['missing_source_frames'] + play['received_music_frames'], 'PCM frame accounting')
        require(digest.hexdigest() == play['accepted_s16le_sha256'], 'accepted PCM digest mismatch')
        return dict(output_frames=total, aligned_frames=compared, reference_frames=ref.getnframes(),
                    omitted_by_restart_frames=fence, samples_outside_four_counts=outside_tolerance,
                    within_four_counts=(not outside_tolerance) if compared else None,
                    unplayed_reference_frames=ref.getnframes()-ref.tell(), hold_frames=hold_frames,
                    differing_channel_samples=different, peak_pcm16_counts=peak,
                    exact_pcm=not different, snr_db=10*math.log10(signal_energy/error_energy)
                    if signal_energy and error_energy else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('groups', 'pcm', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--receiver-exit', required=True, type=int)
    parser.add_argument('--player-exit', required=True, type=int)
    parser.add_argument('--paced', action='store_true', help='input used a tape-speed clock')
    args = parser.parse_args()
    records = [json.loads(line) for line in (args.groups/'events.jsonl').read_text().splitlines()]
    require(records and records[-1].get('end') is True, 'receiver terminal receipt missing')
    rx = records[-1]
    play = json.loads((args.pcm/'receipt.json').read_text())
    source = next((row for row in records if row.get('file')), {})
    published = json.loads((args.pcm/'block-timing.json').read_text())
    delivery = next((row for row in published if row['first_gid'] == source.get('first_gid')), {})
    require(play['edition'] == rx['edition'] and play['source_bytes'] == rx['ordered_available_bytes']
            and play['source_sha256'] == rx['sha256'], 'producer and consumer receipts disagree')
    measurement = measure_pcm(args.pcm, args.reference, play)
    complete = (args.receiver_exit == args.player_exit == 0 and rx['complete'] is True and
                play['outcome'] == 'COMPLETE')
    whole_audio = (measurement['aligned_frames'] == measurement['reference_frames'] and
                   measurement['within_four_counts'] is True and play['missing_source_frames'] == 0)
    continuous = (complete and whole_audio and args.paced and
                  play['mode'] == 'clocked-software-sink' and
                  play['hold_frames'] == 0)
    deadlines = clock_deadlines_met(play)
    qualified = continuous and deadlines is True
    events = json.loads((args.pcm/'events.json').read_text())
    start = next((e['since_start_s'] for e in events if e['event']=='start'), None)
    report = dict(edition=rx['edition'], paced_input=args.paced, source_complete=complete,
                  clock_driver=play.get('clock_driver'), writer_window_periods=play.get('writer_window_periods'),
                  standby_cpu=play.get('standby_cpu'), standby_delay_ms=play.get('standby_delay_ms'),
                  standby_periods=play.get('standby_periods'),
                  full_pcm_within_four_counts=whole_audio,
                  gap_free_pcm=continuous if args.paced else None,
                  continuous_at_tape_speed=qualified if args.paced else None,
                  file_clock_deadlines_met=deadlines, clock_periods=play.get('clock_periods'),
                  writes_over_one_period=play.get('writes_over_one_period'),
                  max_clock_write_late_s=play.get('max_clock_write_late_s'),
                  max_file_write_s=play.get('max_file_write_s'), worst_write_frame=play.get('worst_write_frame'),
                  clock_lead_ms=play.get('clock_lead_ms'), clock_thread_cpu_s=play.get('clock_thread_cpu_s'),
                  clock_output=play.get('clock_output'), archive_bytes=play.get('archive_bytes'),
                  max_archive_write_s=play.get('max_archive_write_s'),
                  max_archive_lag_s=play.get('max_archive_lag_s'), file_sync_s=play.get('file_sync_s'), receiver_exit=args.receiver_exit,
                  player_exit=args.player_exit, reason=rx['reason'], player_reasons=play['reasons'],
                  source_bytes=play['source_bytes'], source_sha256=play['source_sha256'],
                  controls=len(play['controls']), receiver_wall_s=rx['wall_s'],
                  receiver_worker_cpu_s=rx.get('worker_cpu_s'),
                  first_source_receiver_s=source.get('wall_s'),
                  max_sampled_input_lag_s=rx['max_input_lag_s'] if args.paced else None,
                  first_source_player_s=delivery.get('available_s'), decoder_setup_s=play['decoder_setup_s'],
                  first_pcm_ready_s=play['first_pcm_ready_s'], first_play_s=play['first_play_s'],
                  first_pcm_after_observed_start_s=play['first_pcm_ready_s']-start
                  if start is not None and play['first_pcm_ready_s'] is not None else None,
                  startup_reserve_s=play['startup_reserve_s'], drained_s=play['drained_s'],
                  peak_queue_segments=play['peak_queued_segments'],
                  max_clock_wakeup_late_s=play['max_clock_wakeup_late_s'],
                  wakeups_over_one_period=play['wakeups_over_one_period'],
                  clock_period_ms=1000*play['period_frames']/RATE,
                  all_wakeups_within_one_period=(play['wakeups_over_one_period'] == 0)
                  if play['mode'] == 'clocked-software-sink' and play['first_play_s'] is not None else None,
                  decoder_inference_s=play['inference_total_s'],
                  longest_segment_inference_s=play['inference_max_s'],
                  decoded_segments=play['decoded_segments'], hold_events=play['hold_events'],
                  longest_hold_s=max((e['frames']/RATE for e in events if e['event']=='hold'), default=0.),
                  missing_source_frames=play['missing_source_frames'], pcm=measurement)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if (qualified if args.paced else complete and whole_audio) else 3


if __name__ == '__main__':
    raise SystemExit(main())
