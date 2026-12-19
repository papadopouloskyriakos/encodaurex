"""Integrate playback velocity and resample both channels on the same clock."""

import math
import struct
import wave
from dataclasses import dataclass
from pathlib import Path

from .modem import SAMPLE_RATE, ModemError, _input, _open_pcm, _output
from .pcm import StereoBuffer


@dataclass(frozen=True)
class Speed:
    offset: float = 0.0
    wow: float = 0.0
    flutter: float = 0.0
    wow_hz: float = 0.55
    flutter_hz: float = 6.0
    wow_phase: float = 0.0
    flutter_phase: float = 0.0

    def validate(self) -> None:
        if not all(math.isfinite(value) for value in vars(self).values()):
            raise ModemError("speed controls must be finite")
        if min(self.wow, self.flutter) < 0 or abs(self.offset) + self.wow + self.flutter > 10:
            raise ModemError("speed depths must be nonnegative and total variation at most 10 percent")
        if not 0.01 <= self.wow_hz <= 100 or not 0.01 <= self.flutter_hz <= 100:
            raise ModemError("modulation rates must be between 0.01 and 100 Hz")

    def velocity(self, seconds: float) -> float:
        wow = self.wow * math.sin(math.tau * (self.wow_hz * seconds + self.wow_phase / 360))
        flutter = self.flutter * math.sin(
            math.tau * (self.flutter_hz * seconds + self.flutter_phase / 360))
        return 1 + (self.offset + wow + flutter) / 100


def simulate_file(source: Path, destination: Path, speed: Speed = Speed(),
                  lead: float = 0.0) -> int:
    speed.validate()
    if not math.isfinite(lead) or not 0 <= lead <= 2:
        raise ModemError("leading silence must be between zero and two seconds")
    with _input(source) as incoming, _output(destination) as target:
        try:
            reader = _open_pcm(incoming)
        except (wave.Error, EOFError, struct.error) as error:
            raise ModemError("malformed or unsupported WAV") from error
        with reader, wave.open(target, "wb") as writer:
            pcm = StereoBuffer(reader)
            leading_frames = round(lead * SAMPLE_RATE)
            if math.ceil(pcm.frames / 0.9) + leading_frames > (2**32 - 36) // 4:
                raise ModemError("simulation would exceed the RIFF size limit")
            writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            for start in range(0, leading_frames, 4096):
                writer.writeframesraw(b"\0" * (min(4096, leading_frames - start) * 4))
            position = 0.0
            frame = 0
            output = bytearray()
            while position < pcm.frames:
                left, right = pcm.at(position)
                output.extend(struct.pack("<hh", round(left), round(right)))
                position += speed.velocity((frame + 0.5) / SAMPLE_RATE)
                frame += 1
                if len(output) == 16384:
                    writer.writeframesraw(output)
                    output.clear()
            writer.writeframesraw(output)
            return writer.getnframes()
