"""Optional guarded VIPLite EnCodec playback with CPU front and short tails."""

import argparse
import collections
import json
import os
import resource
import sys
import time
import wave
from pathlib import Path

from .codec import WEIGHT_SHA256
from .inference import Decoder, Reader, pcm_bytes, stream, unpack
from .modem import ModemError, _input, _output
from .npu import CONTRACT, read_split, session
from .playback import ClockedSink
from .viplite import FULL_SHA256, Network


class HybridDecoder:
    """FP32 CPU front, explicit FP16 NPU boundary and unchanged CPU short tails."""

    def __init__(self, split: Path, fallback: Path):
        import numpy as np
        graphs = read_split(split)
        self.front = session(graphs["front.onnx"])
        inputs = [(x.name, x.type, x.shape) for x in self.front.get_inputs()]
        outputs = [(x.name, x.type, x.shape) for x in self.front.get_outputs()]
        meta = self.front.get_modelmeta().custom_metadata_map
        if (inputs != [("codes", "tensor(int64)", [1, 4, 150]), ("use_four", "tensor(float)", [1])]
                or outputs != [("features", "tensor(float)", [1, 512, 1, 150])]
                or meta.get("contract") != CONTRACT or meta.get("checkpoint_sha256") != WEIGHT_SHA256):
            raise ModemError("CPU front interface or metadata mismatch")
        self.fallback = Decoder(fallback)
        self.flags = {2: np.zeros(1, np.float32), 4: np.ones(1, np.float32)}
        self.network = None
        self.observation = {}

    def activate(self, library: Path, nbg: Path):
        if self.network is not None:
            raise ModemError("hybrid network already active")
        self.network = Network(library, nbg, FULL_SHA256)

    def close(self):
        if self.network is not None:
            self.network.close()
            if self.network.cleanup_errors:
                raise ModemError("hybrid network cleanup failed")
            self.network = None

    def decode(self, segment, books):
        import numpy as np
        if books not in (2, 4) or not 1 <= segment.tokens <= 150:
            raise ModemError("invalid hybrid decoder dimensions")
        if segment.tokens != 150:
            start = time.perf_counter()
            output = self.fallback.decode(segment, books)
            self.observation = {"path": "CPU short tail", "tail_seconds": time.perf_counter() - start}
            return output
        if self.network is None:
            raise ModemError("hybrid NPU is not active")
        begin = time.perf_counter()
        features = self.front.run(None, {"codes": unpack(segment, books), "use_four": self.flags[books]})[0]
        middle = time.perf_counter()
        if features.shape != (1, 512, 1, 150) or not np.isfinite(features).all():
            raise ModemError("invalid front output")
        with np.errstate(over="ignore"):
            half = features.astype("<f2")
        if not np.isfinite(half).all():
            raise ModemError("features overflow FP16")
        prepared = time.perf_counter()
        raw = self.network.run(half.tobytes())
        returned = time.perf_counter()
        if len(raw) != 192000:
            raise ModemError("invalid NPU output size")
        output = np.frombuffer(raw, "<f2").astype(np.float32).reshape(2, 48000)
        output *= np.float32(segment.scale)
        if not np.isfinite(output).all():
            raise ModemError("nonfinite NPU audio")
        self.observation = {"path": "VIPLite hardware suffix", "front_seconds": middle - begin,
                            "cast_in_seconds": prepared - middle,
                            "cast_out_seconds": time.perf_counter() - returned,
                            **self.network.observation}
        return output


def wait_guard():
    ready = os.environ.get("EA_READY_FILE")
    if not ready:
        raise ModemError("run hardware playback through tools/guard_npu.py")
    Path(ready).write_text("ready\n")
    deadline = time.monotonic() + 180
    while not Path(os.environ["EA_GO_FILE"]).exists():
        if time.monotonic() > deadline:
            raise ModemError("guard release timed out")
        time.sleep(.05)


def play(args):
    if os.path.lexists(args.output):
        raise FileExistsError("playback output already exists")
    with _input(args.input) as incoming:
        Reader(incoming)
    begin = time.monotonic()
    if args.backend == "hybrid":
        decoder = HybridDecoder(args.split, args.fallback)
    else:
        decoder = Decoder(args.fallback)
    prepared = time.monotonic()
    print(json.dumps({"phase": "CPU_READY", "monotonic": prepared}), file=sys.stderr, flush=True)
    if args.guarded or args.backend == "hybrid":
        wait_guard()
    reports = collections.deque(maxlen=64)
    sink = None
    try:
        if args.backend == "hybrid":
            decoder.activate(args.library, args.nbg)
        active = time.monotonic()
        print(json.dumps({"phase": "ACTIVE", "monotonic": active}), file=sys.stderr, flush=True)
        if args.warmup:
            with _input(args.input) as incoming:
                reader = Reader(incoming)
                first = next(iter(reader))
                warm_begin = time.monotonic()
                print(json.dumps({"phase": "WARMUP_START", "monotonic": warm_begin}), file=sys.stderr, flush=True)
                decoder.decode(first, reader.books)
                warmup = time.monotonic() - warm_begin
                print(json.dumps({"phase": "WARMUP_DONE", "monotonic": time.monotonic(),
                                  "wall_seconds": warmup}), file=sys.stderr, flush=True)
        else:
            warmup = 0.0
        measured = time.monotonic()
        cpu = time.process_time()
        print(json.dumps({"phase": "PLAYBACK_START", "monotonic": measured}), file=sys.stderr, flush=True)
        available = measured
        def observe(record):
            record.update(completed_monotonic=time.monotonic(), cpu_seconds=time.process_time() - cpu)
            record["available_monotonic"] = available
            reports.append(record)
            print(json.dumps({"segment": record}), file=sys.stderr, flush=True)
        with _input(args.input) as incoming, _output(args.output) as output, wave.open(output, "wb") as writer:
            reader = Reader(incoming)
            writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            if args.clocked:
                sink = ClockedSink(writer.writeframesraw, start_at=measured + args.reserve)
            def consume(audio):
                nonlocal available
                data = pcm_bytes(audio)
                available = time.monotonic()
                if sink:
                    sink.put(data)
                else:
                    writer.writeframesraw(data)
            result = stream(reader, decoder, consume, observe, pace=args.pace)
            if sink:
                result["playout"] = sink.close()
                if result["playout"]["samples"] != reader.samples:
                    raise ModemError("playback sample count mismatch")
                sink = None
        result.update(backend=args.backend, setup_start_monotonic=begin, prepared_monotonic=prepared,
                      setup_seconds=prepared - begin, active_monotonic=active, warmup_seconds=warmup,
                      measured_monotonic=measured, end_monotonic=time.monotonic(),
                      measured_wall_seconds=time.monotonic() - measured,
                      measured_cpu_seconds=time.process_time() - cpu, segments_detail=list(reports),
                      startup_reserve_seconds=args.reserve,
                      peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return result
    finally:
        if sink:
            sink.close(abort=True)
        if args.backend == "hybrid":
            decoder.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--backend", choices=("hybrid", "cpu"), default="hybrid")
    parser.add_argument("--split", type=Path)
    parser.add_argument("--fallback", type=Path, required=True)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--nbg", type=Path)
    parser.add_argument("--pace", action="store_true")
    parser.add_argument("--clocked", action="store_true")
    parser.add_argument("--guarded", action="store_true")
    parser.add_argument("--warmup", action="store_true")
    parser.add_argument("--reserve", type=float, default=.99)
    args = parser.parse_args()
    if args.backend == "hybrid" and any(x is None for x in (args.split, args.library, args.nbg)):
        parser.error("hybrid requires --split, --library and --nbg")
    if not 0 <= args.reserve <= 10:
        parser.error("reserve must be between zero and ten seconds")
    try:
        print(json.dumps(play(args)), flush=True)
    except (ModemError, OSError, ImportError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
