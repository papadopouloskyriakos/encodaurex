"""Recalculate sample delivery and output holds from the published per-segment CSV."""
import argparse
import csv
import json
from pathlib import Path

RATE = 48_000


def measure(path):
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError("empty timeline")

    first_adc = int(rows[0]["actual_required_adc_end_frame"])
    previous_adc = first_adc
    programme = holds = episodes = 0
    peak_lag = peak_segment = peak_parity_wait = 0
    for segment, row in enumerate(rows):
        onset = int(row["programme_first_frame"])
        count = int(row["programme_frames"])
        hold = int(row["hold_frames_before_this_segment"])
        adc = int(row["actual_required_adc_end_frame"])
        direct = int(row["if_all_groups_checked_adc_end_frame"])
        if int(row["segment"]) != segment or onset != programme or count <= 0:
            raise ValueError(f"programme discontinuity at segment {segment}")
        if hold < 0 or adc < previous_adc or adc < direct:
            raise ValueError(f"invalid input position or hold at segment {segment}")
        previous_adc = adc
        holds += hold
        episodes += int(hold > 0)
        if int(row["accepted_first_programme_frame"]) != onset + holds:
            raise ValueError(f"accepted output position differs at segment {segment}")
        # Both the recorded ADC and the decoded programme use the nominal 48 kHz rate.
        lag = adc - first_adc - onset
        if lag > peak_lag:
            peak_lag, peak_segment = lag, segment
        peak_parity_wait = max(peak_parity_wait, adc - direct)
        programme += count

    return {
        "segments": len(rows),
        "programme_frames": programme,
        "accepted_frames": programme + holds,
        "hold_boundaries": episodes,
        "hold_frames": holds,
        "hold_seconds": holds / RATE,
        "peak_media_lag_segment": peak_segment,
        "peak_media_lag_seconds_from_first_playable": peak_lag / RATE,
        "largest_extra_wait_for_parity_seconds": peak_parity_wait / RATE,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timeline", type=Path)
    print(json.dumps(measure(parser.parse_args().timeline), indent=2))
