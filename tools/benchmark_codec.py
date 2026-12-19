"""Run short optional codec decodes with a Linux thermal guard and no playback."""

import argparse
import json
import os
import signal
import select
import subprocess
import sys
import time
from pathlib import Path


def temperatures():
    values = [int(p.read_text()) / 1000 for p in Path("/sys/class/thermal").glob("thermal_zone*/temp")]
    if not values:
        raise RuntimeError("no readable thermal sensors, guarded trial unavailable")
    return values


def worker(args):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from encodaurex.codec import load_model, read_container, decode_tensor, write_audio, layout
    import resource
    begin = time.process_time()
    model, cold = load_model(args.weights)
    print(json.dumps({"state": "READY", "cold_wall_seconds": cold,
                      "cold_cpu_seconds": time.process_time() - begin}), flush=True)
    for line in sys.stdin:
        if line.strip() == "quit":
            return 0
        index = int(line)
        data = read_container(args.inputs[index])
        begin = time.perf_counter()
        audio = decode_tensor(model, data)
        elapsed = time.perf_counter() - begin
        levels = write_audio(args.output / f"decoded-{index}.wav", audio)
        info = layout(data)
        print(json.dumps({"state": "DECODED", "trial": index, "wall_seconds": elapsed,
                          "duration": info["duration"], "audio_per_wall": info["duration"] / elapsed,
                          "bytes": len(data), "levels": levels,
                          "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}), flush=True)
    return 0


def paced(args):
    args.output.mkdir(mode=0o700)
    environment = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                       PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--worker",
               "--weights", str(args.weights), "--output", str(args.output)] + [str(p) for p in args.inputs]
    results = {"mode": "paced cold setup, uninterrupted measured decodes", "trials": []}
    with (args.output / "worker-errors.txt").open("w") as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=errors, text=True, bufsize=1, env=environment, start_new_session=True)
        paused = False
        def pause():
            nonlocal paused
            if not paused and process.poll() is None:
                os.killpg(process.pid, signal.SIGSTOP)
                paused = True
        def resume():
            nonlocal paused
            if paused and process.poll() is None:
                os.killpg(process.pid, signal.SIGCONT)
                paused = False
        def guard():
            current = max(temperatures())
            if current >= args.stop:
                raise RuntimeError("thermal guard stopped paced worker")
            if process.poll() is not None:
                raise RuntimeError("paced worker exited before result")
            return current
        def receive():
            if select.select([process.stdout], [], [], 0)[0]:
                line = process.stdout.readline()
                return json.loads(line) if line else None
            return None
        try:
            peak = guard()
            start = time.monotonic()
            message = None
            while message is None:
                if time.monotonic() - start > 300:
                    raise RuntimeError("paced cold setup time limit")
                current = guard()
                peak = max(peak, current)
                if current < 63:
                    resume()
                    time.sleep(.1)
                pause()
                message = receive()
                time.sleep(.4)
            if message.get("state") != "READY":
                raise RuntimeError("unexpected worker readiness")
            results["preparation"] = dict(message, peak_c=peak, total_seconds=time.monotonic() - start)
            print(json.dumps(results["preparation"]), flush=True)
            for index in range(len(args.inputs)):
                cooling = time.monotonic()
                while guard() > min(args.start, 61):
                    if time.monotonic() - cooling > 180:
                        raise RuntimeError("paced worker cooldown time limit")
                    time.sleep(.25)
                starting = peak = guard()
                process.stdin.write(str(index) + "\n")
                process.stdin.flush()
                resume()
                begin = time.monotonic()
                message = None
                while message is None:
                    peak = max(peak, guard())
                    if time.monotonic() - begin > 30:
                        raise RuntimeError("decode time limit")
                    message = receive()
                    if message is None:
                        time.sleep(.1)
                pause()
                report = dict(message, starting_c=starting, peak_c=peak, final_c=guard(),
                              cooldown_seconds=begin - cooling)
                results["trials"].append(report)
                print(json.dumps(report), flush=True)
                (args.output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
            resume()
            process.stdin.write("quit\n")
            process.stdin.flush()
            process.wait(timeout=10)
            return process.returncode
        except RuntimeError as error:
            results["stopped"] = str(error)
            (args.output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
            print(json.dumps({"stopped": str(error)}), flush=True)
            return 1
        finally:
            if process.poll() is None:
                resume()
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="+")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stop", type=float, default=70)
    parser.add_argument("--start", type=float, default=65)
    parser.add_argument("--paced", action="store_true", help="pace cold preparation and cool before each decode")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 0 < args.start < args.stop <= 70:
        parser.error("require 0 < start < stop <= 70 C")
    if args.worker:
        return worker(args)
    if args.paced:
        return paced(args)
    args.output.mkdir(mode=0o700)
    results = []
    for index, source in enumerate(args.inputs):
        deadline = time.monotonic() + 180
        while max(temperatures()) > args.start:
            if time.monotonic() >= deadline:
                raise RuntimeError("cooldown timed out, no trial started")
            print("COOLDOWN", flush=True)
            time.sleep(10)
        starting = max(temperatures())
        peak = starting
        output = args.output / f"decoded-{index}.wav"
        command = [sys.executable, "-B", "-m", "encodaurex", "codec", "decode",
                   str(source), str(output), "--weights", str(args.weights)]
        environment = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                           PYTHONDONTWRITEBYTECODE="1")
        begin = time.monotonic()
        with (args.output / f"trial-{index}.txt").open("w+") as log:
            process = subprocess.Popen(command, stdout=log, stderr=log, env=environment, start_new_session=True)
            stopped = None
            try:
                while process.poll() is None:
                    peak = max(peak, max(temperatures()))
                    if peak >= args.stop or time.monotonic() - begin > 90:
                        stopped = "thermal guard" if peak >= args.stop else "90 second time guard"
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=10)
                        break
                    time.sleep(.25)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=10)
            log.seek(0)
            lines = log.read().splitlines()
        report = {"trial": index, "starting_c": starting, "peak_c": peak,
                  "final_c": max(temperatures()), "process_seconds": time.monotonic() - begin,
                  "returncode": process.returncode, "stopped": stopped}
        if process.returncode == 0:
            report["codec"] = json.loads(lines[-1])
        results.append(report)
        (args.output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
        print(json.dumps(report), flush=True)
        if process.returncode:
            return 1
        time.sleep(10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
