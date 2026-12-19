"""Bounded encoded-byte storage and an offline cassette playback clock model."""

import math

from .codec import layout
from .modem import ModemError, SAMPLE_RATE


class Reservoir:
    def __init__(self, capacity: int):
        if type(capacity) is not int or not 1 <= capacity <= 16 * 1024 * 1024:
            raise ModemError("buffer capacity must be 1 byte to 16 MiB")
        self.capacity = capacity
        self.cursor = 0
        self.queued = 0
        self.peak = 0
        self.parts = {}

    def put(self, offset: int, data: bytes) -> None:
        if offset < self.cursor or not data:
            raise ModemError("invalid or already consumed buffer block")
        if any(offset < first + len(part) and first < offset + len(data)
               for first, part in self.parts.items()):
            raise ModemError("overlapping buffer block")
        if self.queued + len(data) > self.capacity:
            raise ModemError("encoded RAM buffer overflow")
        self.parts[offset] = data
        self.queued += len(data)
        self.peak = max(self.peak, self.queued)

    def available(self) -> int:
        position = self.cursor
        while position in self.parts:
            position += len(self.parts[position])
        return position - self.cursor

    def take(self, size: int) -> bytes:
        if size < 0 or self.available() < size:
            raise ModemError("encoded RAM buffer underrun")
        result = bytearray()
        while size:
            part = self.parts.pop(self.cursor)
            count = min(size, len(part))
            result.extend(part[:count])
            self.cursor += count
            self.queued -= count
            size -= count
            if count < len(part):
                self.parts[self.cursor] = part[count:]
        return bytes(result)


def simulate_playback(data: bytes, arrivals, reserve: float = 10.0,
                      capacity: int = 65536, decode_seconds=0.0,
                      pcm_capacity: float = 30.0, decoder_start: float = 0.0,
                      flip_window=None) -> dict:
    info = layout(data)
    if not math.isfinite(reserve) or not 0 <= reserve <= info["duration"]:
        raise ModemError("reserve must fit the music duration")
    segments = info["segments"]
    latencies = ([float(decode_seconds)] * len(segments) if isinstance(decode_seconds, (int, float))
                 else list(decode_seconds))
    if len(latencies) != len(segments) or any(not math.isfinite(t) or t < 0 for t in latencies):
        raise ModemError("invalid per-segment decoder times")
    if not math.isfinite(pcm_capacity) or not max(reserve, 1.0) <= pcm_capacity <= 120:
        raise ModemError("decoded queue must fit startup reserve and one second, up to 120 seconds")
    if not math.isfinite(decoder_start) or decoder_start < 0:
        raise ModemError("invalid cold decoder start")
    if flip_window is not None and (len(flip_window) != 2 or not all(math.isfinite(x) for x in flip_window)
                                    or not 0 <= flip_window[0] <= flip_window[1]):
        raise ModemError("invalid flip observation window")
    ordered = sorted(arrivals, key=lambda a: a["offset"])
    end = 0
    for event in ordered:
        if (type(event["offset"]) is not int or type(event["bytes"]) is not int
                or event["offset"] != end or event["bytes"] <= 0
                or not math.isfinite(event["seconds"]) or event["seconds"] < 0):
            raise ModemError("arrival records must cover the container exactly once")
        end += event["bytes"]
    if end != len(data):
        raise ModemError("arrival coverage differs from container length")
    events = iter(sorted(ordered, key=lambda a: (a["seconds"], a["offset"])))
    following = next(events, None)
    reservoir = Reservoir(capacity)
    clock = ready = played = peak_ready = 0.0
    next_segment = 0
    worker = None
    startup = gap_start = None
    gaps = []
    completions = []
    flip_minimum = None
    checkpoints = list(flip_window or ())
    epsilon = 1e-8
    while played < info["duration"] - epsilon:
        while following is not None and following["seconds"] <= clock + epsilon:
            offset, size = following["offset"], following["bytes"]
            reservoir.put(offset, data[offset:offset + size])
            following = next(events, None)
        if worker is not None and worker[0] <= clock + epsilon:
            ready += worker[1]
            completions.append(clock)
            worker = None
        peak_ready = max(peak_ready, ready)
        if startup is None and ready > epsilon and (ready + epsilon >= reserve or next_segment == len(segments)):
            startup = clock
        if startup is not None and ready > epsilon and gap_start is not None:
            if clock - gap_start > epsilon:
                gaps.append({"start": gap_start, "seconds": clock - gap_start})
            gap_start = None
        if (worker is None and next_segment < len(segments) and clock + epsilon >= decoder_start):
            segment = segments[next_segment]
            seconds = segment["samples"] / SAMPLE_RATE
            size = segment["end"] - reservoir.cursor
            if reservoir.available() >= size and ready + seconds <= pcm_capacity + epsilon:
                before = reservoir.cursor
                if reservoir.take(size) != data[before:segment["end"]]:
                    raise ModemError("buffer byte identity mismatch")
                worker = clock + latencies[next_segment], seconds
                next_segment += 1
        if flip_window is not None and startup is not None and flip_window[0] <= clock <= flip_window[1]:
            flip_minimum = ready if flip_minimum is None else min(flip_minimum, ready)
        times = []
        if following is not None:
            times.append(following["seconds"])
        if worker is not None:
            times.append(worker[0])
        if clock < decoder_start:
            times.append(decoder_start)
        if startup is not None and ready > epsilon:
            times.append(clock + ready)
            if worker is None and next_segment < len(segments):
                required = segments[next_segment]["samples"] / SAMPLE_RATE
                if ready + required > pcm_capacity + epsilon:
                    times.append(clock + ready + required - pcm_capacity)
        times.extend(t for t in checkpoints if t > clock + epsilon)
        if not times:
            raise ModemError("playback cannot make progress")
        next_time = max(clock, min(times))
        if startup is not None:
            consumed = min(ready, next_time - clock)
            ready -= consumed
            played += consumed
            if ready <= epsilon and played < info["duration"] - epsilon and gap_start is None:
                gap_start = clock + consumed
        clock = next_time
        if flip_window is not None and startup is not None and flip_window[0] <= clock <= flip_window[1]:
            flip_minimum = ready if flip_minimum is None else min(flip_minimum, ready)
    if following is not None or reservoir.queued:
        raise ModemError("unexpected buffered bytes after music end")
    return {"mode": "offline arrival and playback model, no audio device",
            "outcome": "underrun" if gaps else "continuous", "startup_seconds": startup,
            "duration": info["duration"], "finish_seconds": clock,
            "gap_seconds": sum(g["seconds"] for g in gaps), "gaps": gaps,
            "minimum_ready_during_flip_seconds": flip_minimum,
            "end_of_song_queue_seconds": max(0.0, ready), "peak_encoded_bytes": reservoir.peak,
            "peak_decoded_seconds": peak_ready, "decoded_capacity_seconds": pcm_capacity,
            "decoded_capacity_float32_bytes": round(pcm_capacity * SAMPLE_RATE * 8),
            "capacity_bytes": capacity, "reserve_seconds": reserve,
            "decode_seconds_per_segment": latencies, "decoder_completion_seconds": completions,
            "cold_decoder_start_seconds": decoder_start,
            "integrity": "retrospective timing of a fully verified capture"}


def join_sides(first, second, first_duration: float, flip: float, split: int):
    if not all(math.isfinite(x) and x >= 0 for x in (first_duration, flip)):
        raise ModemError("invalid side duration or flip time")
    arrivals = [dict(a) for a in first]
    for item in second:
        event = dict(item)
        event["offset"] += split
        event["seconds"] += first_duration + flip
        arrivals.append(event)
    return arrivals
