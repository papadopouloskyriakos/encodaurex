"""Two self-identifying tape sides and an offline virtual cassette demo."""

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from . import transport
from .buffer import join_sides, simulate_playback
from .codec import (decode_tensor, layout, load_audio, load_model, measure_segments, music_file,
                    quality, read_container, write_audio)
from .defects import Dropout, impair_file
from .modem import MAX_PAYLOAD, SAMPLE_RATE, ModemError, _output
from .speed import Speed, simulate_file

SIDE = struct.Struct(">8sBBQQ32s")
MAGIC = b"EA-SIDE\0"


def make_sides(data: bytes, destinations) -> list:
    layout(data)
    if len(destinations) != 2 or any(os.path.lexists(p) for p in destinations):
        raise ModemError("two distinct new side paths are required")
    if destinations[0] == destinations[1]:
        raise ModemError("side paths must differ")
    digest = hashlib.sha256(data).digest()
    split = (len(data) + 1) // 2
    results = []
    with tempfile.TemporaryDirectory() as temporary:
        for side, (offset, end) in enumerate(((0, split), (split, len(data)))):
            path = Path(temporary) / "fragment.bin"
            path.write_bytes(SIDE.pack(MAGIC, 1, side, len(data), offset, digest) + data[offset:end])
            results.append(transport.encode_file(path, destinations[side]))
    return results


def recover_sides(captures, destination: Path, separate_process: bool = True) -> dict:
    if len(captures) != 2 or os.path.lexists(destination):
        raise ModemError("two captures and a new container destination are required")
    sides = {}
    with tempfile.TemporaryDirectory(prefix="encodaurex-receiver-") as temporary:
        directory = Path(temporary)
        for number, capture in enumerate(captures):
            output = directory / f"side-{number}.bin"
            if separate_process:
                report = directory / f"side-{number}.json"
                environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent),
                                   PYTHONDONTWRITEBYTECODE="1")
                command = [sys.executable, "-B", "-m", "encodaurex", "decode", "--format", "v2",
                           str(capture.resolve()), str(output), "--report", str(report)]
                try:
                    result = subprocess.run(command, cwd=directory, env=environment,
                                            capture_output=True, text=True, timeout=300)
                except subprocess.TimeoutExpired as error:
                    raise ModemError("side receiver exceeded five minute limit") from error
                if result.returncode:
                    raise ModemError("side receiver failed " + result.stderr.strip())
                stats = json.loads(report.read_text())
            else:
                stats = asdict(transport.decode_file(capture, output))
            payload = output.read_bytes()
            if len(payload) < SIDE.size:
                raise ModemError("missing tape-side header")
            magic, version, side, total, offset, digest = SIDE.unpack(payload[:SIDE.size])
            if magic != MAGIC or version != 1 or side not in (0, 1) or side in sides:
                raise ModemError("invalid or duplicate tape-side identity")
            if not 1 <= total <= MAX_PAYLOAD or not 0 <= offset < total:
                raise ModemError("invalid tape-side bounds")
            arrivals = []
            for item in stats["arrivals"]:
                first = max(SIDE.size, item["offset"])
                end = item["offset"] + item["bytes"]
                if first < end:
                    arrivals.append(dict(item, offset=first - SIDE.size, bytes=end - first))
            sides[side] = (total, offset, digest, payload[SIDE.size:], arrivals, stats)
        first, second = sides[0], sides[1]
        if (first[0] != second[0] or first[2] != second[2] or first[1] != 0
                or second[1] != len(first[3]) or len(first[3]) + len(second[3]) != first[0]):
            raise ModemError("tape sides do not form one complete stream")
        data = first[3] + second[3]
        if hashlib.sha256(data).digest() != first[2]:
            raise ModemError("tape-side end-to-end digest mismatch")
        layout(data)
        with _output(destination) as out:
            out.write(data)
        return {"container_sha256": first[2].hex(), "bytes": len(data), "split": len(first[3]),
                "sides": [{"arrivals": side[4], "transport": side[5]} for side in (first, second)]}


def timing_report(data, reception, flip, reserve, capacity, latencies, cold):
    sides = reception["sides"]
    durations = [s["transport"]["audio_frames"] / SAMPLE_RATE for s in sides]
    arrivals = join_sides(sides[0]["arrivals"], sides[1]["arrivals"], durations[0],
                          flip, reception["split"])
    second_start = durations[0] + flip
    first_in_order = next(a["seconds"] for a in sides[1]["arrivals"] if a["offset"] == 0)
    segment = next(s for s in layout(data)["segments"] if s["end"] > reception["split"])
    required = segment["end"] - reception["split"]
    playable_bytes = max(a["seconds"] for a in sides[1]["arrivals"] if a["offset"] < required)
    report = simulate_playback(data, arrivals, reserve, capacity, latencies, decoder_start=cold,
                               flip_window=(durations[0], second_start + playable_bytes))
    last_good = sides[0]["transport"]["end_record_seconds"]
    report.update({"side_durations": durations, "split": reception["split"], "flip_seconds": flip,
                   "b_first_packet_seconds": sides[1]["transport"]["first_packet_seconds"],
                   "b_first_data_seconds": min(a["seconds"] for a in sides[1]["arrivals"]),
                   "b_first_in_order_bytes_seconds": first_in_order,
                   "b_first_playable_bytes_seconds": playable_bytes,
                   "last_good_a_seconds": last_good,
                   "last_good_a_to_b_playable_bytes_seconds": second_start + playable_bytes - last_good,
                   "flip_pass": report["outcome"] == "continuous"
                   and report["startup_seconds"] <= durations[0] - 5
                   and report["finish_seconds"] > second_start + playable_bytes})
    return report


def demo(directory: Path, weights: Path, seconds: float = 80, bandwidth: int = 6,
         flip: float = 10, reserve: float = 18, capacity: int = 65536) -> dict:
    if os.path.lexists(directory):
        raise ModemError("demo directory must be new")
    if bandwidth not in (3, 6):
        raise ModemError("bandwidth must be 3 or 6")
    directory.mkdir(mode=0o700)
    music_file(directory / "original.wav", seconds)
    model, cold = load_model(weights)
    original = load_audio(directory / "original.wav")
    from encodec.compress import compress
    model.set_target_bandwidth(bandwidth)
    start = time.perf_counter()
    data = compress(model, original, use_lm=False)
    encoded_seconds = time.perf_counter() - start
    info = layout(data)
    clean = decode_tensor(model, data)
    levels = write_audio(directory / "clean-codec.wav", clean)
    captures = []
    defects = []
    with tempfile.TemporaryDirectory(prefix="encodaurex-recording-") as temporary:
        temporary = Path(temporary)
        tapes = [temporary / f"side-{i}.wav" for i in (0, 1)]
        make_sides(data, tapes)
        for side, tape in enumerate(tapes):
            moved = temporary / f"moved-{side}.wav"
            simulate_file(tape, moved, Speed(offset=-.4 if side == 0 else .3,
                                            wow=.3, flutter=.1, wow_phase=31 + side * 47,
                                            flutter_phase=127 - side * 39), .101)
            capture = directory / f"capture-{'ab'[side]}.wav"
            defects.append(impair_file(moved, capture, [Dropout("both", 1.25, .1)],
                                       (.46, .64), 45, .02, 91 + side))
            captures.append(capture)
    start = time.perf_counter()
    recovered_path = directory / "recovered.ecdc"
    reception = recover_sides(captures, recovered_path)
    recovery_seconds = time.perf_counter() - start
    recovered = read_container(recovered_path)
    if recovered != data:
        raise ModemError("recovered codec bytes differ from original encoding")
    start = time.perf_counter()
    rebuilt = decode_tensor(model, recovered)
    decode_seconds = time.perf_counter() - start
    latencies = measure_segments(model, recovered)
    write_audio(directory / "reconstructed.wav", rebuilt)
    if (directory / "clean-codec.wav").read_bytes() != (directory / "reconstructed.wav").read_bytes():
        raise ModemError("reconstructed WAV differs from clean codec output")
    sides = reception["sides"]
    buffering = timing_report(recovered, reception, flip, reserve, capacity, latencies, cold)
    negative = timing_report(recovered, reception, flip + 20, 1, capacity, latencies, cold)
    longer = timing_report(recovered, reception, flip + 30, reserve, capacity, latencies, cold)
    margin = (timing_report(recovered, reception, flip, 24, capacity, latencies, cold)
              if info["duration"] >= 24 else None)
    capture_seconds = sum(s["transport"]["audio_frames"] / SAMPLE_RATE for s in sides)
    second_first = min(a["seconds"] for a in sides[1]["arrivals"])
    report = {"codec": {"nominal_kbit_s": bandwidth, "serialized_kbit_s": info["serialized_kbit_s"],
                         "duration": info["duration"], "bytes": len(data), "cold_seconds": cold,
                         "encode_seconds": encoded_seconds, "decode_seconds": decode_seconds,
                         "levels": levels, "quality": quality(original, rebuilt)},
              "transport": {"capture_seconds": capture_seconds, "recovery_wall_seconds": recovery_seconds,
                            "container_kbit_s": len(data) * 8 / capture_seconds / 1000,
                            "repaired_blocks": sum(s["transport"]["repaired_blocks"] for s in sides),
                            "second_side_first_verified_block_seconds": second_first,
                            "flip_seconds": flip},
              "buffer": buffering, "negative_buffer": negative, "longer_flip_buffer": longer,
              "higher_margin_buffer": margin,
              "defects": defects, "reception": reception,
              "container_exact": True, "reconstructed_wav_exact": True,
              "tests": "synthetic PCM, optional CPU codec, modeled playback, no hardware"}
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def record(source: Path, directory: Path, weights: Path, bandwidth: int = 6) -> dict:
    if os.path.lexists(directory):
        raise ModemError("recording directory must be new")
    directory.mkdir(mode=0o700)
    model, cold = load_model(weights)
    from encodec.compress import compress
    model.set_target_bandwidth(bandwidth)
    data = compress(model, load_audio(source), use_lm=False)
    (directory / "clean.ecdc").write_bytes(data)
    write_audio(directory / "clean-codec.wav", decode_tensor(model, data))
    stats = make_sides(data, [directory / "side-a.wav", directory / "side-b.wav"])
    return {"codec": layout(data), "cold_seconds": cold, "sides": [asdict(s) for s in stats]}


def replay(captures, directory: Path, weights: Path, flip=10.0, reserve=18.0, capacity=65536) -> dict:
    if os.path.lexists(directory):
        raise ModemError("replay directory must be new")
    directory.mkdir(mode=0o700)
    reception = recover_sides(captures, directory / "recovered.ecdc")
    data = read_container(directory / "recovered.ecdc")
    model, cold = load_model(weights)
    write_audio(directory / "reconstructed.wav", decode_tensor(model, data))
    report = {"reception": reception,
              "buffer": timing_report(data, reception, flip, reserve, capacity, measure_segments(model, data), cold)}
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report
