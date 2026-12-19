"""Bounded ECDC reading and optional CPU inference with no training stack."""

import hashlib
import json
import math
import os
import struct
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

from .codec import SEGMENT, STRIDE, WEIGHT_SHA256
from .export_codec import CONTRACT
from .cpu import current_cpu, select_a76, selected_cpu
from .modem import ModemError, SAMPLE_RATE, _input, _output

MAX_SAMPLES = 6 * 3600 * SAMPLE_RATE


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate metadata key")
        result[key] = value
    return result


def _read(source: BinaryIO, count: int) -> bytes:
    result = bytearray()
    while len(result) < count:
        part = source.read(count - len(result))
        if not part:
            raise ModemError("truncated ECDC input")
        result.extend(part)
    return bytes(result)


@dataclass(frozen=True)
class Segment:
    offset: int
    tokens: int
    scale: float
    packed: bytes


class Reader:
    """Keep at most one segment of codes, with a six-hour WAV length bound."""

    def __init__(self, source: BinaryIO):
        self.source = source
        magic, version, length = struct.unpack(">4sBI", _read(source, 9))
        if magic != b"ECDC" or version != 0 or not 1 <= length <= 4096:
            raise ModemError("unsupported ECDC header")
        try:
            meta = json.loads(_read(source, length), object_pairs_hook=_unique_pairs)
        except (ValueError, UnicodeError, RecursionError) as error:
            raise ModemError("invalid ECDC metadata") from error
        if (not isinstance(meta, dict) or set(meta) != {"m", "al", "nc", "lm"}
                or meta["m"] != "encodec_48khz" or meta["lm"] is not False
                or type(meta["al"]) is not int or not 1 <= meta["al"] <= MAX_SAMPLES
                or type(meta["nc"]) is not int or meta["nc"] not in (2, 4)):
            raise ModemError("expected 48 kHz stereo 3 or 6 kbit/s ECDC without LM, at most six hours")
        self.samples = meta["al"]
        self.books = meta["nc"]
        self.bytes = 9 + length
        self.started = False

    def __iter__(self) -> Iterator[Segment]:
        if self.started:
            raise ModemError("ECDC reader is single pass")
        self.started = True
        for offset in range(0, self.samples, STRIDE):
            tokens = (min(SEGMENT, self.samples - offset) + 319) // 320
            bits = tokens * self.books * 10
            scale = struct.unpack(">f", _read(self.source, 4))[0]
            if not math.isfinite(scale) or scale < 0:
                raise ModemError("invalid ECDC scale")
            packed = _read(self.source, (bits + 7) // 8)
            if bits % 8 and packed[-1] >> (bits % 8):
                raise ModemError("nonzero ECDC bit padding")
            self.bytes += 4 + len(packed)
            yield Segment(offset, tokens, scale, packed)
        if self.source.read(1):
            raise ModemError("unexpected trailing ECDC bytes")


def unpack(segment: Segment, books: int):
    import numpy as np
    codes = np.zeros((1, 4, segment.tokens), dtype=np.int64)
    packed = int.from_bytes(segment.packed, "little")
    for token in range(segment.tokens):
        for book in range(books):
            codes[0, book, token] = packed & 1023
            packed >>= 10
    return codes


class Decoder:
    """One reusable sequential CPU session, with explicitly bounded threading."""

    def __init__(self, model: Path, threads: int = 1, profile: str = "", a76: bool = False):
        if threads not in (1, 2):
            raise ModemError("CPU inference supports one or two threads")
        if a76 and threads != 1:
            raise ModemError("A76 selection is restricted to the one-thread decoder")
        self.cpu = select_a76() if a76 else None
        self.observation = {}
        begin = time.perf_counter()
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as error:
            raise ModemError("optional numpy and onnxruntime packages are required") from error
        try:
            with (model / "manifest.json").open("rb") as source:
                raw = source.read(16385)
            if len(raw) > 16384:
                raise ValueError("manifest too large")
            manifest = json.loads(raw, object_pairs_hook=_unique_pairs)
            expected = {"contract": CONTRACT, "checkpoint_sha256": WEIGHT_SHA256,
                        "sample_rate": 48000, "channels": 2, "codebooks": [2, 4],
                        "tokens": [1, 150], "dtype": "float32"}
            if not isinstance(manifest, dict) or any(manifest.get(k) != v for k, v in expected.items()):
                raise ValueError("incompatible manifest")
            with (model / "decoder.onnx").open("rb") as source:
                graph = source.read(100_000_001)
            if not 1 <= len(graph) <= 100_000_000 or len(graph) != manifest["graph_bytes"]:
                raise ValueError("invalid graph size")
            if hashlib.sha256(graph).hexdigest() != manifest["graph_sha256"]:
                raise ValueError("graph SHA-256 mismatch")
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise ModemError("invalid or mismatched CPU model artifact") from error
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        if profile:
            options.enable_profiling = True
            options.profile_file_prefix = profile
        try:
            self.session = ort.InferenceSession(graph, options, providers=["CPUExecutionProvider"])
        except Exception as error:
            raise ModemError("CPU model could not be loaded") from error
        metadata = self.session.get_modelmeta().custom_metadata_map
        if metadata.get("contract") != CONTRACT or metadata.get("checkpoint_sha256") != WEIGHT_SHA256:
            raise ModemError("graph metadata does not match model contract")
        inputs = [(item.name, item.type, item.shape) for item in self.session.get_inputs()]
        if inputs != [("codes", "tensor(int64)", [1, 4, "tokens"]),
                      ("use_four", "tensor(float)", [1])]:
            raise ModemError("unexpected model inputs")
        self.flags = {2: np.zeros(1, np.float32), 4: np.ones(1, np.float32)}
        self.setup_seconds = time.perf_counter() - begin
        self.settings = {"runtime": ort.__version__, "threads": threads, "spinning": False,
                         "provider": "CPUExecutionProvider", "graph_sha256": manifest["graph_sha256"],
                         "selected_cpu": self.cpu}

    def decode(self, segment: Segment, books: int):
        import numpy as np
        if books not in (2, 4) or not 1 <= segment.tokens <= 150:
            raise ModemError("invalid decoder dimensions")
        try:
            with selected_cpu(self.cpu):
                before = current_cpu()
                audio = self.session.run(["audio"], {"codes": unpack(segment, books),
                                                    "use_four": self.flags[books]})[0][0]
                self.observation = {"cpu_before": before, "cpu_after": current_cpu()}
        except Exception as error:
            raise ModemError("CPU segment inference failed") from error
        audio *= np.float32(segment.scale)
        if audio.shape != (2, segment.tokens * 320) or not np.isfinite(audio).all():
            raise ModemError("CPU decoder produced invalid audio")
        return audio


class Pacer:
    """Space actual starts, without accumulating a catch-up schedule."""

    def __init__(self, enabled: bool, clock=None, sleep=None):
        self.enabled = enabled
        self.clock = clock or time.perf_counter
        self.sleep = sleep or time.sleep
        self.previous = None

    def start(self) -> tuple:
        before = self.clock()
        now = before
        if self.enabled and self.previous is not None:
            deadline = self.previous + STRIDE / SAMPLE_RATE
            while now < deadline:
                self.sleep(deadline - now)
                now = self.clock()
        self.previous = now
        return now, now - before


def stream(reader: Reader, decoder, consume, on_segment=None, pace: bool = False) -> dict:
    """Emit in-order float32 PCM with only one overlap window retained."""
    import numpy as np
    numerator = np.zeros((2, SEGMENT), np.float32)
    denominator = np.zeros(SEGMENT, np.float32)
    first_length = min(150, (reader.samples + 319) // 320) * 320
    positions = np.linspace(0, 1, first_length + 2, dtype=np.float32)[1:-1]
    weight = np.float32(.5) - np.abs(positions - np.float32(.5))
    emitted = count = misses = 0
    total = longest = peak = square_sum = 0.0
    clipped = 0
    pacing = Pacer(pace)
    waited = sink_seconds = late_max = 0.0
    late_count = 0
    origin = time.perf_counter()
    for segment in reader:
        begin, wait = pacing.start()
        waited += wait
        audio = decoder.decode(segment, reader.books)
        elapsed = time.perf_counter() - begin
        length = min(audio.shape[-1], reader.samples - segment.offset)
        numerator[:, :length] += audio[:, :length] * weight[:length]
        denominator[:length] += weight[:length]
        ready = min(STRIDE, reader.samples - segment.offset)
        pcm = numerator[:, :ready] / denominator[:ready]
        if not np.isfinite(pcm).all():
            raise ModemError("overlap-add produced invalid audio")
        peak = max(peak, float(np.max(np.abs(pcm))))
        square_sum += float(np.sum(pcm.astype(np.float64) ** 2))
        clipped += int(np.count_nonzero(np.abs(pcm) >= 1))
        sink_start = time.perf_counter()
        consume(pcm)
        sink_wall = time.perf_counter() - sink_start
        sink_seconds += sink_wall
        completed = time.perf_counter()
        lateness = max(0.0, completed - begin - STRIDE / SAMPLE_RATE)
        late_max = max(late_max, lateness)
        late_count += lateness > 0
        emitted += ready
        count += 1
        total += elapsed
        longest = max(longest, elapsed)
        misses += elapsed > STRIDE / SAMPLE_RATE
        if on_segment:
            on_segment({"index": count - 1, "offset": segment.offset, "tokens": segment.tokens,
                        "samples": ready, "wall_seconds": elapsed,
                        "started_seconds": begin - origin, "completed_seconds": completed - origin,
                        "wait_seconds": wait, "sink_seconds": sink_wall,
                        "deadline_lateness_seconds": lateness,
                        **getattr(decoder, "observation", {})})
        numerator[:, :SEGMENT - STRIDE] = numerator[:, STRIDE:]
        numerator[:, SEGMENT - STRIDE:] = 0
        denominator[:SEGMENT - STRIDE] = denominator[STRIDE:]
        denominator[SEGMENT - STRIDE:] = 0
    if emitted != reader.samples:
        raise ModemError("decoded sample count mismatch")
    return {"samples": emitted, "duration": emitted / SAMPLE_RATE, "segments": count,
            "bytes": reader.bytes, "serialized_kbit_s": reader.bytes * 8 * SAMPLE_RATE / emitted / 1000,
            "inference_seconds": total, "max_segment_seconds": longest, "stride_misses": misses,
            "paced": pace, "pacing_wait_seconds": waited, "sink_seconds": sink_seconds,
            "deadline_misses": late_count, "max_deadline_lateness_seconds": late_max,
            "peak_float": peak, "rms_float": math.sqrt(square_sum / (2 * emitted)),
            "clipped_samples": clipped}


def pcm_bytes(audio) -> bytes:
    import numpy as np
    return np.clip(np.rint(audio.T * 32768), -32768, 32767).astype("<i2").tobytes()


def decode_file(source: Path, destination: Path, model: Path, threads: int = 1, a76: bool = False) -> dict:
    if os.path.lexists(destination):
        raise FileExistsError("inference output already exists")
    with _input(source) as incoming:
        reader = Reader(incoming)
        decoder = Decoder(model, threads, a76=a76)
        start = time.perf_counter()
        with _output(destination) as out, wave.open(out, "wb") as writer:
            writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            result = stream(reader, decoder, lambda audio: writer.writeframesraw(pcm_bytes(audio)))
        elapsed = time.perf_counter() - start
    return dict(result, wall_seconds=elapsed, audio_per_wall=result["duration"] / elapsed,
                setup_seconds=decoder.setup_seconds, settings=decoder.settings)


def decode_pipe(source: Path, output: BinaryIO, model: Path, threads: int = 1,
                a76: bool = False, pace: bool = False) -> dict:
    """Explicit streaming sink, which must discard partial PCM after an error."""
    with _input(source) as incoming:
        reader = Reader(incoming)
        decoder = Decoder(model, threads, a76=a76)
        start = time.perf_counter()

        def consume(audio):
            output.write(pcm_bytes(audio))
            output.flush()

        result = stream(reader, decoder, consume, pace=pace)
    elapsed = time.perf_counter() - start
    return dict(result, wall_seconds=elapsed, audio_per_wall=result["duration"] / elapsed,
                setup_seconds=decoder.setup_seconds, settings=decoder.settings, format="s16le stereo 48000 Hz")
