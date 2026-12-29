"""Replay the compact-edition comparison on a 48 kHz sample clock."""
import argparse
import csv
import json
from pathlib import Path

RATE = 48_000


def replay(ready, compute, lengths, admission, startup, period):
    """One PCM slot. A due segment can take the slot after its predecessor plays."""
    if not lengths or not len(ready) == len(compute) == len(lengths):
        raise ValueError("Missing segment timeline")
    if min(admission, startup, min(ready), min(compute)) < 0 or min(lengths) <= 0 or period <= 0:
        raise ValueError("Invalid time or frame count")

    total_hold = 0
    episodes = 0
    available_slot = ready[0] + admission
    for i, (arrived, cost, count) in enumerate(zip(ready, compute, lengths)):
        computed = max(available_slot, arrived) + cost
        if i == 0:
            first_music = due = computed + startup
        late = max(0, computed - due)
        hold = ((late + period - 1) // period) * period
        total_hold += hold
        episodes += bool(hold)
        available_slot = due + hold
        due = available_slot + count
    return dict(first_music_frames=first_music, hold_frames=total_hold, hold_segments=episodes,
                programme_frames=sum(lengths), end_music_frames=due)


def compare(fixture):
    with fixture.open(newline="") as f:
        rows = [{key: int(value) for key, value in row.items()} for row in csv.DictReader(f)]
    if [r["segment"] for r in rows] != list(range(len(rows))):
        raise ValueError("Segments are missing or out of order")
    lengths = [r["programme_frames"] for r in rows]
    result = {}
    for edition in ("recorded", "compact"):
        result[edition] = {}
        for variant in ("media_only", "board_service_model"):
            ready = [r[edition+"_"+variant+"_release_frame"] for r in rows]
            if variant == "media_only":
                costs, admission, quantum = [0]*len(rows), 0, 1
            else:
                costs = [r["measured_compute_frames"] for r in rows]
                admission, quantum = rows[0]["first_worker_admission_frames"], 480
            for wait in (0, 1, 2):
                result[edition][f"{variant}-{wait}s"] = replay(ready, costs, lengths, admission,
                                                             wait*RATE, quantum)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("fixture", type=Path)
    print(json.dumps(compare(cli.parse_args().fixture), indent=2))
