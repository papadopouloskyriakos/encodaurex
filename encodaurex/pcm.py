"""Bounded, interpolated access to stereo PCM in a seekable WAV."""

import array
import math
import sys
import wave

from .modem import ModemError


class StereoBuffer:
    def __init__(self, reader: wave.Wave_read):
        self.reader = reader
        self.frames = reader.getnframes()
        self.start = -1
        self.samples = array.array("h")

    def at(self, position: float) -> tuple[float, float]:
        if not 0 <= position < self.frames:
            raise ModemError("truncated PCM during timing recovery")
        index = math.floor(position)
        following = min(index + 1, self.frames - 1)
        if not self.start <= index <= following < self.start + len(self.samples) // 2:
            self.start = max(0, index - 64)
            self.reader.setpos(self.start)
            count = min(4096, self.frames - self.start)
            raw = self.reader.readframes(count)
            if len(raw) != count * 4:
                raise ModemError("truncated PCM")
            self.samples = array.array("h", raw)
            if sys.byteorder != "little":
                self.samples.byteswap()
        offset = 2 * (index - self.start)
        next_offset = 2 * (following - self.start)
        fraction = position - index
        left, right = self.samples[offset:offset + 2]
        return (left + fraction * (self.samples[next_offset] - left),
                right + fraction * (self.samples[next_offset + 1] - right))
