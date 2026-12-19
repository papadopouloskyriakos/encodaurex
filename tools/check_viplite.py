"""One guarded hardware invocation of a verified NBG and known input."""

import argparse
import hashlib
import json
import resource
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from encodaurex.modem import _output
from encodaurex.accelerator import BOUNDARIES
from encodaurex.viplite import Network, checked_bytes
from guard_npu import irq, ready


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--nbg", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--input-sha256")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--control", action="store_true")
    parser.add_argument("--stage", choices=tuple(BOUNDARIES), default="full")
    parser.add_argument("--dfp13", action="store_true", help="explicit full-output INT16 with 13 fractional bits")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists")
    if args.dfp13 and (args.control or args.stage != "full"):
        parser.error("DFP13 requires the full real graph")
    if args.control:
        data = struct.pack("<4f", -2, 0, 1, 3)
        expected = struct.pack("<4f", 0, 0, 1, 3)
        shape_in = shape_out = (4, 1, 1, 1)
    else:
        if args.input is None or args.input_sha256 is None:
            parser.error("real graph requires a hashed feature input")
        data = checked_bytes(args.input, args.input_sha256, 153600)
        shape_in, shape_out = (150, 1, 512, 1), tuple(reversed(BOUNDARIES[args.stage]))
    ready()
    before = irq()
    cpu = time.process_time()
    begin = time.perf_counter()
    begin_mono = time.monotonic()
    with Network(args.library, args.nbg, args.sha256, shape_in, shape_out,
                 data_format=0 if args.control else 1, output_dfp=13 if args.dfp13 else None) as network:
        result = network.run(data)
        if args.control and result != expected:
            raise RuntimeError("hardware control output does not match")
        report = dict(network.settings, **network.observation)
    report.update(irq_before=before, irq_after=irq(), wall_seconds=time.perf_counter() - begin,
                  start_monotonic=begin_mono, end_monotonic=time.monotonic(),
                  cpu_seconds=time.process_time() - cpu, output_bytes=len(result),
                  input_sha256=hashlib.sha256(data).hexdigest(),
                  output_sha256=hashlib.sha256(result).hexdigest(),
                  peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if report["irq_before"] is None or report["irq_after"] <= report["irq_before"]:
        raise RuntimeError("hardware interrupt increment was not observed")
    with _output(args.output) as output:
        output.write(result)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
