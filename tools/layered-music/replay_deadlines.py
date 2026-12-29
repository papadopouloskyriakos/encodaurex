"""Replay the compact-edition comparison on a 48 kHz sample clock."""
import argparse
import csv
import json
from pathlib import Path

RATE = 48_000


def replay(ready, compute, lengths, admission, startup, period, *, overlap=False):
    """Simulate one ready slot, optionally computing while the preceding block occupies it."""
    if not lengths or not len(ready) == len(compute) == len(lengths):
        raise ValueError("Missing segment timeline")
    if min(admission, startup, min(ready), min(compute)) < 0 or min(lengths) <= 0 or period <= 0:
        raise ValueError("Invalid time or frame count")

    total_hold = 0
    episodes = 0
    compute_available = slot_available = ready[0] + admission
    for i, (arrived, cost, count) in enumerate(zip(ready, compute, lengths)):
        computed = max(compute_available, arrived) + cost
        enqueued = max(slot_available, computed)
        if i == 0:
            first_music = due = enqueued + startup
        late = max(0, enqueued - due)
        hold = ((late + period - 1) // period) * period
        total_hold += hold
        episodes += bool(hold)
        slot_available = due + hold
        compute_available = enqueued if overlap else slot_available
        due = slot_available + count
    return dict(first_music_frames=first_music, hold_frames=total_hold, hold_segments=episodes,
                programme_frames=sum(lengths), end_music_frames=due)


def compare(fixture, *, overlap=False):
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
                                                             wait*RATE, quantum, overlap=overlap)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("fixture", type=Path)
    cli.add_argument("--overlap", action="store_true",
                     help="allow the next verified segment to compute while one PCM block is queued")
    args = cli.parse_args()
    print(json.dumps(compare(args.fixture, overlap=args.overlap), indent=2))
