"""Acquire an onset and track the common stereo symbol clock from carrier phase."""

import math
import wave

from .modem import COS, SIN, MIN_AMPLITUDE, SAMPLE_RATE, ModemError, PHASE_STEP
from .pcm import StereoBuffer

QUIET_PEAK = 512
MAX_LEAD = 2 * SAMPLE_RATE
MAX_TRAIL = SAMPLE_RATE // 4


class Recovery:
    def __init__(self, reader: wave.Wave_read):
        self.pcm = StereoBuffer(reader)
        self.period = 20.0
        for index in range(min(self.pcm.frames, MAX_LEAD + 1)):
            if (min(map(abs, self.pcm.at(index))) > QUIET_PEAK
                    and self._sustained_carrier(index)):
                self.position = float(index)
                break
        else:
            raise ModemError("no signal onset within two seconds")

    def _sustained_carrier(self, index: int) -> bool:
        if index + 20 > self.pcm.frames:
            return False
        for start in (0, 10):
            signals = [0j, 0j]
            for i in range(start, start + 10):
                pair = self.pcm.at(index + i)
                for channel in (0, 1):
                    signals[channel] += pair[channel] * complex(COS[i], -SIN[i])
            if min(map(abs, signals)) < QUIET_PEAK * 10:
                return False
        return True

    def symbol(self) -> tuple[int, int]:
        real = [0.0, 0.0]
        imag = [0.0, 0.0]
        for i in range(5, 15):
            pair = self.pcm.at(self.position + i * self.period / 20)
            for channel in (0, 1):
                real[channel] += pair[channel] * COS[i]
                imag[channel] -= pair[channel] * SIN[i]
        angles = []
        for channel in (0, 1):
            if math.hypot(real[channel], imag[channel]) < MIN_AMPLITUDE * 5:
                raise ModemError(f"missing or weak signal on channel {channel}")
            angles.append(math.atan2(imag[channel], real[channel]))
        residual = math.atan2(sum(math.sin(4 * angle) for angle in angles),
                              sum(math.cos(4 * angle) for angle in angles)) / 4
        error = residual * self.period / (4 * math.pi)
        self.period -= 0.03 * error
        if not 18 <= self.period <= 22:
            raise ModemError("symbol clock outside recovery limits")
        self.position += self.period - 0.6 * error
        return tuple(round(angle / (math.pi / 2)) % 4 for angle in angles)

    def packet(self):
        return RecoveredPacket(self)

    def finish(self) -> None:
        if self.pcm.frames < self.position - 2:
            raise ModemError("truncated final symbol")
        if self.pcm.frames > self.position + MAX_TRAIL:
            raise ModemError("trailing PCM exceeds 250 ms")
        for index in range(max(0, math.ceil(self.position) + 1), self.pcm.frames):
            if max(map(abs, self.pcm.at(index))) > QUIET_PEAK:
                raise ModemError("unexpected signal after end record")


class RecoveredPacket:
    def __init__(self, clock: Recovery):
        self.clock = clock
        self.previous = clock.symbol()

    def read(self, size: int) -> tuple[bytes, bytes]:
        result = [bytearray(), bytearray()]
        for _ in range(size):
            values = [0, 0]
            for _ in range(4):
                phases = self.clock.symbol()
                for channel in (0, 1):
                    step = (phases[channel] - self.previous[channel]) % 4
                    values[channel] = (values[channel] << 2) | PHASE_STEP[step]
                self.previous = phases
            for channel in (0, 1):
                result[channel].append(values[channel])
        return bytes(result[0]), bytes(result[1])
