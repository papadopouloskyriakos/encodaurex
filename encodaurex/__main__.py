"""Run the offline experiment with python3 -m encodaurex."""

from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path
from typing import Optional, Sequence

from .modem import SAMPLE_RATE, ModemError, calibrate_file, decode_file, demo_file, encode_file
from .speed import Speed, simulate_file


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Offline stereo WAV software modem; no playback.")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="write a deterministic WAV and verify exact recovery")
    demo.add_argument("output", type=Path)
    for name in ("encode", "decode"):
        command = commands.add_parser(name, help=f"{name} a local file; refuse existing output")
        command.add_argument("input", type=Path)
        command.add_argument("output", type=Path)
        if name == "decode":
            command.add_argument("--recover", action="store_true", help="acquire and track symbol timing")
    simulator = commands.add_parser("simulate", help="write a complete speed-varied PCM capture")
    simulator.add_argument("input", type=Path)
    simulator.add_argument("output", type=Path)
    units = {"offset": "constant speed offset in percent, positive is faster",
             "wow": "peak wow depth in percent", "flutter": "peak flutter depth in percent",
             "wow_hz": "wow cycles per second", "flutter_hz": "flutter cycles per second",
             "wow_phase": "initial wow phase in degrees", "flutter_phase": "initial flutter phase in degrees"}
    for name, default in vars(Speed()).items():
        simulator.add_argument("--" + name.replace("_", "-"), type=float, default=default,
                               help=f"{units[name]} (default {default})")
    simulator.add_argument("--lead", type=float, default=0.0, help="leading silence in seconds")
    calibration = commands.add_parser("calibrate", help="write left, right, then both test tones")
    calibration.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "simulate":
            speed = Speed(**{name: getattr(args, name) for name in vars(Speed())})
            frames = simulate_file(args.input, args.output, speed, args.lead)
            print(f"Wrote {frames} frames, {frames / SAMPLE_RATE:.6f} s of simulated PCM. No playback.")
            return 0
        if args.command == "calibrate":
            frames = calibrate_file(args.output)
            print(f"Wrote {frames / SAMPLE_RATE:.3f} s calibration WAV: "
                  "left 1000 Hz, right 1500 Hz, then both. No playback.")
            return 0
        if args.command == "demo":
            stats = demo_file(args.output)
            label = "Verified exact demo recovery"
        elif args.command == "encode":
            stats = encode_file(args.input, args.output)
            label = "Encoded"
        else:
            stats = decode_file(args.input, args.output, args.recover)
            label = "Recovered and CRC-checked"
        rate = "payload" if args.command == "encode" else "net verified payload"
        print(f"{label}: {stats.payload_bytes} bytes; {stats.audio_frames} audio frames; "
              f"{stats.duration:.6f} s; {rate} {stats.payload_kbit_s:.6f} kbit/s. "
              "Gross: 9.600 kbit/s. No playback.")
        return 0
    except (ModemError, OSError, wave.Error, EOFError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
