"""Run the offline experiment with python3 -m encodaurex."""

from __future__ import annotations

import argparse
import json
import sys
import wave
from dataclasses import asdict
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
        command.add_argument("--format", choices=("v1", "v2"), default="v1")
        command.add_argument("--report", type=Path, help="write a new JSON result file")
        if name == "encode":
            command.add_argument("--no-fec", action="store_true", help="v2 uncoded control")
        if name == "decode":
            command.add_argument("--recover", action="store_true", help="acquire and track symbol timing")
    scan = commands.add_parser("scan", help="inspect verified v2 packets, without publishing payload")
    scan.add_argument("input", type=Path)
    impair = commands.add_parser("impair", help="apply deterministic dropouts, gain, hiss and crosstalk")
    impair.add_argument("input", type=Path)
    impair.add_argument("output", type=Path)
    impair.add_argument("--drop", action="append", default=[],
                        help="channel,start_seconds,duration_seconds,gain; repeatable")
    impair.add_argument("--gain-left", type=float, default=1.0)
    impair.add_argument("--gain-right", type=float, default=1.0)
    impair.add_argument("--noise", type=float, default=0.0, help="Gaussian sigma in PCM counts")
    impair.add_argument("--leakage", type=float, default=0.0, help="symmetric cross-channel fraction")
    impair.add_argument("--seed", type=int, default=0)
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
    music = commands.add_parser("music", help="write original deterministic stereo test music")
    music.add_argument("output", type=Path)
    music.add_argument("--seconds", type=float, default=6)
    codec = commands.add_parser("codec", help="optional official 48 kHz stereo EnCodec")
    codec.add_argument("operation", choices=("encode", "decode", "inspect"))
    codec.add_argument("input", type=Path)
    codec.add_argument("output", type=Path, nargs="?")
    codec.add_argument("--weights", type=Path)
    codec.add_argument("--bandwidth", type=int, choices=(3, 6), default=6)
    player = commands.add_parser("player", help="offline two-side virtual cassette")
    player_commands = player.add_subparsers(dest="operation", required=True)
    for operation in ("demo", "record", "replay", "recover"):
        sub = player_commands.add_parser(operation)
        if operation in ("replay", "recover"):
            sub.add_argument("captures", type=Path, nargs=2)
        if operation == "record":
            sub.add_argument("input", type=Path)
        sub.add_argument("output", type=Path)
        if operation != "recover":
            sub.add_argument("--weights", type=Path, required=True)
        if operation in ("demo", "record"):
            sub.add_argument("--bandwidth", type=int, choices=(3, 6), default=6)
        if operation == "demo":
            sub.add_argument("--seconds", type=float, default=80)
        if operation in ("demo", "replay"):
            sub.add_argument("--flip", type=float, default=10)
            sub.add_argument("--reserve", type=float, default=18)
            sub.add_argument("--capacity", type=int, default=65536)
    args = parser.parse_args(argv)
    try:
        if args.command == "player":
            from .player import demo, record, recover_sides, replay
            if args.operation == "demo":
                result = demo(args.output, args.weights, args.seconds, args.bandwidth,
                              args.flip, args.reserve, args.capacity)
            elif args.operation == "record":
                result = record(args.input, args.output, args.weights, args.bandwidth)
            elif args.operation == "replay":
                result = replay(args.captures, args.output, args.weights,
                                args.flip, args.reserve, args.capacity)
            else:
                result = recover_sides(args.captures, args.output)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "music":
            from .codec import music_file
            print(json.dumps(music_file(args.output, args.seconds), sort_keys=True))
            return 0
        if args.command == "codec":
            from .codec import layout, read_container, run_codec
            if args.operation == "inspect":
                result = layout(read_container(args.input))
            else:
                if args.output is None or args.weights is None:
                    raise ModemError("codec encode/decode require output and --weights")
                result = run_codec(args.operation, args.input, args.output, args.weights, args.bandwidth)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "scan":
            from .transport import scan_file
            print(json.dumps(scan_file(args.input), sort_keys=True))
            return 0
        if args.command == "impair":
            from .defects import Dropout, impair_file
            result = impair_file(args.input, args.output, [Dropout.parse(x) for x in args.drop],
                                 (args.gain_left, args.gain_right), args.noise, args.leakage, args.seed)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command in ("encode", "decode"):
            import os
            if args.report and (os.path.lexists(args.report) or args.report == args.output):
                raise ModemError("report must be a distinct new path")
            if args.command == "encode" and args.no_fec and args.format != "v2":
                raise ModemError("--no-fec requires --format v2")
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
            if args.format == "v2":
                from .transport import encode_file as encode_v2
                stats = encode_v2(args.input, args.output, not args.no_fec)
            else:
                stats = encode_file(args.input, args.output)
            label = "Encoded"
        else:
            if args.format == "v2":
                from .transport import decode_file as decode_v2
                stats = decode_v2(args.input, args.output)
            else:
                stats = decode_file(args.input, args.output, args.recover)
            label = "Recovered and CRC-checked"
        if getattr(args, "report", None):
            from .modem import _output
            with _output(args.report) as report:
                report.write((json.dumps(asdict(stats), sort_keys=True) + "\n").encode())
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
