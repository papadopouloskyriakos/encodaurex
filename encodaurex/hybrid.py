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
from .cpu import current_cpu
from .accelerator import read_candidate
from .inference import Decoder, Reader, pcm_bytes, stream, unpack
from .modem import ModemError, _input, _output
from .npu import CONTRACT, read_split, session
from .playback import ClockedSink
from .viplite import FULL_SHA256, Network


class HybridDecoder:
    """FP32 CPU front, explicit FP16 NPU boundary and unchanged CPU short tails."""

    def __init__(self, split: Path, fallback: Path, candidate: Path = None):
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
        self.candidate = candidate
        self.remainder = None
        self.output_shape = [1, 2, 1, 48000]
        self.output_dfp = None
        if candidate is not None:
            self.manifest, blobs = read_candidate(candidate, graphs["back.onnx"])
            self.output_shape = self.manifest["output_shape"]
            self.output_dfp = self.manifest.get("output_fractional_bits")
            if "remainder.onnx" in blobs:
                self.remainder = session(blobs["remainder.onnx"])
                ports = self.remainder.get_inputs()
                ends = self.remainder.get_outputs()
                metadata = self.remainder.get_modelmeta().custom_metadata_map
                if (len(ports) != 1 or ports[0].shape != self.output_shape or ports[0].type != "tensor(float)"
                        or len(ends) != 1 or ends[0].shape != [1, 2, 1, 48000]
                        or ends[0].type != "tensor(float)" or metadata.get("contract") != CONTRACT
                        or metadata.get("checkpoint_sha256") != WEIGHT_SHA256):
                    raise ModemError("CPU remainder interface or metadata mismatch")
                self.remainder_input = ports[0].name
        self.network = None
        self.observation = {}

    def activate(self, library: Path, nbg: Path):
        if self.network is not None:
            raise ModemError("hybrid network already active")
        if self.candidate is None:
            self.network = Network(library, nbg, FULL_SHA256)
        else:
            self.network = Network(library, self.candidate / "network.nb",
                                   self.manifest["files"]["network.nb"]["sha256"],
                                   output_shape=tuple(reversed(self.output_shape)), output_dfp=self.output_dfp)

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
        front_cpu_before = current_cpu()
        begin = time.perf_counter()
        features = self.front.run(None, {"codes": unpack(segment, books), "use_four": self.flags[books]})[0]
        middle = time.perf_counter()
        front_cpu_after = current_cpu()
        if features.shape != (1, 512, 1, 150) or not np.isfinite(features).all():
            raise ModemError("invalid front output")
        with np.errstate(over="ignore"):
            half = features.astype("<f2")
        if not np.isfinite(half).all():
            raise ModemError("features overflow FP16")
        prepared = time.perf_counter()
        raw = self.network.run(half.tobytes())
        returned = time.perf_counter()
        if len(raw) != int(np.prod(self.output_shape)) * 2:
            raise ModemError("invalid NPU output size")
        output = np.frombuffer(raw, "<i2" if self.output_dfp is not None else "<f2").astype(np.float32).reshape(self.output_shape)
        if self.output_dfp is not None:
            output *= np.float32(2.0 ** -self.output_dfp)
        if not np.isfinite(output).all():
            raise ModemError("nonfinite NPU output")
        cast_end = time.perf_counter()
        remainder_cpu_before = current_cpu()
        if self.remainder is not None:
            output = self.remainder.run(None, {self.remainder_input: output})[0]
        remainder_end = time.perf_counter()
        remainder_cpu_after = current_cpu()
        output = output.reshape(2, 48000)
        output *= np.float32(segment.scale)
        if not np.isfinite(output).all():
            raise ModemError("nonfinite NPU audio")
        self.observation = {"path": "VIPLite hardware partition" if self.candidate else "VIPLite hardware suffix",
                            "front_seconds": middle - begin,
                            "cast_in_seconds": prepared - middle,
                            "cast_out_seconds": cast_end - returned,
                            "remainder_seconds": remainder_end - cast_end,
                            "front_cpu_before": front_cpu_before, "front_cpu_after": front_cpu_after,
                            "remainder_cpu_before": remainder_cpu_before,
                            "remainder_cpu_after": remainder_cpu_after,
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
        decoder = HybridDecoder(args.split, args.fallback, args.candidate)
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
            record["enqueue_seconds"] = available - measured
            record["playback_origin_monotonic"] = measured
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
    parser.add_argument("--candidate", type=Path, help="trusted validated experimental partition bundle")
    parser.add_argument("--pace", action="store_true")
    parser.add_argument("--clocked", action="store_true")
    parser.add_argument("--guarded", action="store_true")
    parser.add_argument("--warmup", action="store_true")
    parser.add_argument("--reserve", type=float, default=.99)
    args = parser.parse_args()
    if args.backend == "hybrid" and (args.split is None or args.library is None or (args.nbg is None and args.candidate is None)):
        parser.error("hybrid requires --split, --library and either --nbg or --candidate")
    if args.candidate is not None and (args.backend != "hybrid" or args.nbg is not None):
        parser.error("candidate replaces --nbg and requires the hybrid backend")
    if not 0 <= args.reserve <= 10:
        parser.error("reserve must be between zero and ten seconds")
    try:
        print(json.dumps(play(args)), flush=True)
    except (ModemError, OSError, ImportError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
