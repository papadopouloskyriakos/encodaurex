"""Optional official EnCodec bridge and a bounded stdlib ECDC layout reader."""

import hashlib
import json
import math
import resource
import struct
import time
import wave
from pathlib import Path

from .modem import MAX_PAYLOAD, SAMPLE_RATE, ModemError, _input, _open_pcm, _output, _read_pcm

WEIGHT_NAME = "encodec_48khz-7e698e3e.th"
WEIGHT_SHA256 = "7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc0961"
MAX_SECONDS = 120
SEGMENT = 48000
STRIDE = 47520


def layout(data: bytes) -> dict:
    if not 9 <= len(data) <= MAX_PAYLOAD:
        raise ModemError("invalid ECDC size")
    magic, version, size = struct.unpack(">4sBI", data[:9])
    if magic != b"ECDC" or version != 0 or not 1 <= size <= 4096 or 9 + size > len(data):
        raise ModemError("unsupported or truncated ECDC header")
    try:
        meta = json.loads(data[9:9 + size])
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ModemError("invalid ECDC metadata") from error
    if (not isinstance(meta, dict) or set(meta) != {"m", "al", "nc", "lm"}
            or meta["m"] != "encodec_48khz" or meta["lm"] is not False
            or type(meta["al"]) is not int or not 1 <= meta["al"] <= MAX_SECONDS * SAMPLE_RATE
            or type(meta["nc"]) is not int or meta["nc"] not in (2, 4)):
        raise ModemError("only bounded 48 kHz stereo 3 or 6 kbit/s ECDC without LM is supported")
    cursor = 9 + size
    segments = []
    for offset in range(0, meta["al"], STRIDE):
        count = min(SEGMENT, meta["al"] - offset)
        tokens = (count + 319) // 320
        bits = tokens * meta["nc"] * 10
        end = cursor + 4 + (bits + 7) // 8
        if end > len(data):
            raise ModemError("truncated ECDC segment")
        scale = struct.unpack(">f", data[cursor:cursor + 4])[0]
        if not math.isfinite(scale) or scale < 0:
            raise ModemError("invalid ECDC scale")
        if bits % 8 and data[end - 1] >> (bits % 8):
            raise ModemError("nonzero ECDC bit padding")
        segments.append({"start": cursor, "end": end, "tokens": tokens, "scale": scale,
                         "audio_start": offset, "samples": min(STRIDE, meta["al"] - offset)})
        cursor = end
    if cursor != len(data):
        raise ModemError("unexpected trailing ECDC bytes")
    return {"metadata": meta, "segments": segments, "header_bytes": 9 + size,
            "bytes": len(data), "duration": meta["al"] / SAMPLE_RATE,
            "serialized_kbit_s": len(data) * 8 * SAMPLE_RATE / meta["al"] / 1000}


def read_container(path: Path) -> bytes:
    with _input(path) as source:
        data = source.read(MAX_PAYLOAD + 1)
    layout(data)
    return data


def music_file(destination: Path, seconds: float = 6.0) -> dict:
    if not math.isfinite(seconds) or not .1 <= seconds <= MAX_SECONDS:
        raise ModemError("music duration must be 0.1 to 120 seconds")
    count = round(seconds * SAMPLE_RATE)
    notes = (110.0, 130.8128, 164.8138, 146.8324, 196.0, 164.8138, 130.8128, 123.4708)
    peak = 0
    with _output(destination) as out, wave.open(out, "wb") as writer:
        writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for first in range(0, count, 4096):
            values = []
            for i in range(first, min(first + 4096, count)):
                t = i / SAMPLE_RATE
                beat = t % .5
                frequency = notes[int(t * 2) % len(notes)]
                envelope = min(1, beat / .015) * math.exp(-3.2 * beat)
                fade = min(1, t / .03, (count - 1 - i) / (.03 * SAMPLE_RATE))
                for channel in (0, 1):
                    melody = sum(math.sin(math.tau * frequency * h * t + channel * h * .17) / h**1.5
                                 for h in range(1, 6))
                    chord = math.sin(math.tau * frequency * 1.5 * t + channel * .8)
                    tick = math.sin(math.tau * (1700 + 300 * channel) * t) * math.exp(-80 * beat)
                    value = round(32767 * fade * (.23 * envelope * melody + .07 * chord + .04 * tick))
                    peak = max(peak, abs(value))
                    values.append(value)
            writer.writeframesraw(struct.pack("<" + "h" * len(values), *values))
    return {"audio_frames": count, "duration": count / SAMPLE_RATE, "peak_pcm": peak,
            "clipped_samples": 0}


def load_model(weights: Path):
    start = time.perf_counter()
    if weights.name != WEIGHT_NAME or not weights.is_file():
        raise ModemError("supply the official local 48 kHz checkpoint with --weights")
    digest = hashlib.sha256()
    with weights.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != WEIGHT_SHA256:
        raise ModemError("48 kHz checkpoint SHA-256 mismatch")
    try:
        import torch
        from encodec import EncodecModel
    except ImportError as error:
        raise ModemError("optional torch, torchaudio and encodec packages are required") from error
    torch.set_num_threads(1)
    model = EncodecModel.encodec_model_48khz(repository=weights.parent)
    return model, time.perf_counter() - start


def load_audio(path: Path):
    import torch
    with _input(path) as source, _open_pcm(source) as reader:
        if not 1 <= reader.getnframes() <= MAX_SECONDS * SAMPLE_RATE:
            raise ModemError("codec WAV must contain up to 120 seconds of stereo PCM")
        values = _read_pcm(reader, reader.getnframes())
    return torch.tensor(values, dtype=torch.float32).reshape(-1, 2).T / 32768


def code_frames(data: bytes):
    import torch
    info = layout(data)
    frames = []
    books = info["metadata"]["nc"]
    for segment in info["segments"]:
        packed = int.from_bytes(data[segment["start"] + 4:segment["end"]], "little")
        values = []
        for _ in range(segment["tokens"] * books):
            values.append(packed & 1023)
            packed >>= 10
        codes = torch.tensor(values, dtype=torch.long).reshape(1, segment["tokens"], books).transpose(1, 2)
        frames.append((codes, torch.tensor([segment["scale"]], dtype=torch.float32)))
    return frames


def decode_tensor(model, data: bytes):
    import torch
    frames = code_frames(data)
    with torch.inference_mode():
        return model.decode(frames)[0, :, :layout(data)["metadata"]["al"]]


def measure_segments(model, data: bytes) -> list:
    import torch
    latencies = []
    with torch.inference_mode():
        for frame in code_frames(data):
            start = time.perf_counter()
            model.decode([frame])
            latencies.append(time.perf_counter() - start)
    return latencies


def write_audio(destination: Path, audio) -> dict:
    import torch
    if not bool(torch.isfinite(audio).all()):
        raise ModemError("codec produced nonfinite audio")
    clipped = int((audio.abs() >= 1).sum())
    values = (audio.T * 32768).round().clamp(-32768, 32767).to(torch.int16).contiguous().numpy()
    with _output(destination) as out, wave.open(out, "wb") as writer:
        writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        writer.writeframes(values.astype("<i2", copy=False).tobytes())
    return {"peak_float": float(audio.abs().max()), "rms_float": float(audio.square().mean().sqrt()),
            "clipped_samples": clipped}


def quality(reference, decoded) -> dict:
    import torch
    error = float((reference - decoded).square().mean())
    power = float(reference.square().mean())
    channels = [float(torch.nn.functional.cosine_similarity(reference[c], decoded[c], dim=0)) for c in (0, 1)]
    return {"mse": error, "snr_db": 10 * math.log10(max(power, 1e-30) / max(error, 1e-30)),
            "channel_cosine": channels, "alignment": "unaligned samplewise, no delay fitting"}


def run_codec(operation: str, source: Path, destination: Path, weights: Path,
              bandwidth: int = 6) -> dict:
    if destination.exists():
        raise FileExistsError("codec output already exists")
    if bandwidth not in (3, 6):
        raise ModemError("codec bandwidth must be 3 or 6 kbit/s")
    model, cold = load_model(weights)
    if operation == "encode":
        from encodec.compress import compress
        audio = load_audio(source)
        model.set_target_bandwidth(bandwidth)
        start = time.perf_counter()
        data = compress(model, audio, use_lm=False)
        elapsed = time.perf_counter() - start
        info = layout(data)
        with _output(destination) as out:
            out.write(data)
        levels = {}
    elif operation == "decode":
        data = read_container(source)
        start = time.perf_counter()
        audio = decode_tensor(model, data)
        elapsed = time.perf_counter() - start
        levels = write_audio(destination, audio)
        info = layout(data)
    else:
        raise ModemError("unknown codec operation")
    return {"operation": operation, "cold_model_seconds": cold, "wall_seconds": elapsed,
            "audio_per_wall": info["duration"] / elapsed,
            "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "duration": info["duration"], "bytes": len(data), "segments": len(info["segments"]),
            "serialized_kbit_s": info["serialized_kbit_s"], "levels": levels}
