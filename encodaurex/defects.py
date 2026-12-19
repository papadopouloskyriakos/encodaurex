"""Deterministic defects applied to actual stereo PCM, without playback."""

import math
import random
import struct
import wave
from dataclasses import dataclass
from pathlib import Path

from .modem import SAMPLE_RATE, ModemError, _input, _open_pcm, _output, _read_pcm


@dataclass(frozen=True)
class Dropout:
    channel: str
    start: float
    duration: float
    gain: float = 0.0

    def validate(self) -> None:
        if self.channel not in ("left", "right", "both"):
            raise ModemError("dropout channel must be left, right or both")
        if not all(math.isfinite(x) for x in (self.start, self.duration, self.gain)):
            raise ModemError("dropout controls must be finite")
        if not 0 <= self.start <= 86400 or not 0 < self.duration <= 86400 or not 0 <= self.gain < 1:
            raise ModemError("invalid dropout start, duration or gain")

    @classmethod
    def parse(cls, text: str):
        try:
            channel, start, duration, gain = text.split(",")
            item = cls(channel, float(start), float(duration), float(gain))
        except ValueError as error:
            raise ModemError("use channel,start_seconds,duration_seconds,gain") from error
        item.validate()
        return item


def impair_file(source: Path, destination: Path, dropouts=(), gains=(1.0, 1.0),
                noise: float = 0.0, leakage: float = 0.0, seed: int = 0) -> dict:
    if len(dropouts) > 1024:
        raise ModemError("at most 1024 dropout intervals")
    for item in dropouts:
        item.validate()
    if (len(gains) != 2 or not all(math.isfinite(x) and 0 <= x <= 2 for x in gains)
            or not math.isfinite(noise) or not 0 <= noise <= 8192
            or not math.isfinite(leakage) or not 0 <= leakage <= 1):
        raise ModemError("invalid gain, Gaussian noise sigma or crosstalk")
    intervals = [(item.channel, round(item.start * SAMPLE_RATE),
                  round((item.start + item.duration) * SAMPLE_RATE), item.gain)
                 for item in dropouts]
    if any(last <= first for _, first, last, _ in intervals):
        raise ModemError("dropout must cover at least one rounded PCM frame")
    rng = random.Random(seed)
    clipped = 0
    with _input(source) as incoming, _open_pcm(incoming) as reader, _output(destination) as out:
        frames = reader.getnframes()
        if any(first >= frames for _, first, _, _ in intervals):
            raise ModemError("dropout starts outside this capture")
        coverage = {}
        for side in ("left", "right"):
            spans = sorted((first, min(last, frames)) for channel, first, last, _ in intervals
                           if channel in (side, "both"))
            requested = sum(last - first for channel, first, last, _ in intervals
                            if channel in (side, "both"))
            clipped_sum = sum(last - first for first, last in spans)
            union = end = 0
            for first, last in spans:
                union += max(0, last - max(first, end))
                end = max(end, last)
            coverage[side] = {"requested_frames": requested, "effective_frames": union,
                              "outside_frames": requested - clipped_sum,
                              "overlap_frames": clipped_sum - union}
        with wave.open(out, "wb") as writer:
            writer.setparams(reader.getparams())
            for start in range(0, frames, 4096):
                values = _read_pcm(reader, min(4096, frames - start))
                result = []
                for index in range(len(values) // 2):
                    left, right = values[index * 2:index * 2 + 2]
                    pair = [(left + leakage * right) * gains[0],
                            (right + leakage * left) * gains[1]]
                    for channel, first, last, gain in intervals:
                        if first <= start + index < last:
                            for side, name in enumerate(("left", "right")):
                                if channel in (name, "both"):
                                    pair[side] *= gain
                    for value in pair:
                        value = round(value + (rng.gauss(0, noise) if noise else 0))
                        clipped += not -32768 <= value <= 32767
                        result.append(max(-32768, min(32767, value)))
                writer.writeframesraw(struct.pack("<" + "h" * len(result), *result))
    return {"audio_frames": frames, "duration": frames / SAMPLE_RATE,
            "clipped_samples": clipped, "dropout_intervals": len(intervals),
            "dropout_frames": coverage}
