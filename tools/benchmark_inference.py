"""Short CPU inference trials with a parent thermal guard and no sound device."""

import argparse
import hashlib
import json
import os
import select
import signal
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path


def temperatures():
    readings = [int(p.read_text()) / 1000 for p in Path("/sys/class/thermal").glob("thermal_zone*/temp")]
    if not readings or any(not 0 < value < 120 for value in readings):
        raise RuntimeError("reliable thermal readings unavailable")
    return readings


def worker(args):
    import resource
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from encodaurex.inference import Decoder, Reader, pcm_bytes, stream
    from encodaurex.modem import _output
    decoder = Decoder(args.model, args.threads, a76=args.a76)
    print(json.dumps({"state": "READY", "setup_seconds": decoder.setup_seconds,
                      "settings": decoder.settings}), flush=True)
    for line in sys.stdin:
        command = json.loads(line)
        if command["mode"] == "quit":
            return
        source = Path(command["input"])
        destination = args.output / (command["name"] + ".wav")
        concurrent = None
        if command["mode"] == "concurrent":
            from encodaurex.transport import decode_file
            recovered = args.output / (command["name"] + ".ecdc")
            begin = time.perf_counter()
            modem = decode_file(source, recovered)
            first_modem_seconds = time.perf_counter() - begin
            digest = hashlib.sha256(recovered.read_bytes()).hexdigest()
            if digest != command["ecdc_sha256"]:
                raise RuntimeError("modem result integrity mismatch")
            duplicate = args.output / (command["name"] + "-second.ecdc")
            concurrent = subprocess.Popen([sys.executable, "-B", "-m", "encodaurex", "decode",
                                           "--format", "v2", str(source), str(duplicate)],
                                          stdout=subprocess.DEVNULL)
            source = recovered
        records = []
        start = time.perf_counter()
        with source.open("rb") as incoming:
            reader = Reader(incoming)
            def observe(record):
                records.append(record)
                with (args.output / (command["name"] + "-segments.jsonl")).open("a") as progress:
                    progress.write(json.dumps(record) + "\n")

            with _output(destination) as out, wave.open(out, "wb") as writer:
                writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                result = stream(reader, decoder, lambda audio: writer.writeframesraw(pcm_bytes(audio)),
                                observe, pace=command["mode"] == "paced")
        wall = time.perf_counter() - start
        if concurrent:
            if concurrent.wait(timeout=20) or hashlib.sha256(duplicate.read_bytes()).hexdigest() != digest:
                raise RuntimeError("concurrent modem verification failed")
            result.update(first_modem_seconds=first_modem_seconds,
                          concurrent_total_seconds=time.perf_counter() - start,
                          payload_sha256=digest, modem_payload_bytes=modem.payload_bytes)
        latencies = [r["wall_seconds"] for r in records]
        result.update(state="DONE", name=command["name"], mode=command["mode"],
                      wall_seconds=wall, audio_per_wall=result["duration"] / wall,
                      latencies=records, median_seconds=statistics.median(latencies),
                      p95_seconds=sorted(latencies)[max(0, int(len(latencies) * .95 + .999) - 1)],
                      peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        print(json.dumps(result), flush=True)


def guarded(args):
    initial = max(temperatures())
    if initial >= args.stop:
        raise RuntimeError("initial temperature is above the guard")
    args.output.mkdir(mode=0o700)
    plan = json.loads(args.plan.read_text())
    if not isinstance(plan, list) or not 1 <= len(plan) <= 8:
        raise ValueError("a bounded trial plan is required")
    environment = dict(os.environ, OMP_NUM_THREADS=str(args.threads), OPENBLAS_NUM_THREADS="1",
                       PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--worker",
               "--model", str(args.model), "--output", str(args.output), "--threads", str(args.threads)]
    if args.a76:
        command.append("--a76")
    result = {"trials": [], "thermal_stop_c": args.stop, "start_limit_c": args.start}
    process = None

    def reap():
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)

    def interrupted(signum, frame):
        reap()
        raise InterruptedError("parent interrupted")

    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    with (args.output / "worker-errors.txt").open("w") as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=errors, text=True, bufsize=1, env=environment, start_new_session=True)
        paused = False
        peak = initial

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
            nonlocal peak
            current = max(temperatures())
            peak = max(peak, current)
            if current >= args.stop:
                raise RuntimeError("thermal limit reached")
            if process.poll() is not None:
                raise RuntimeError("worker stopped before result")
            return current

        def receive():
            if select.select([process.stdout], [], [], 0)[0]:
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError("worker output closed")
                return json.loads(line)
            return None

        try:
            pause()
            begin = time.monotonic()
            message = None
            while message is None:
                if time.monotonic() - begin > 240:
                    raise RuntimeError("preparation timeout")
                if guard() < min(args.start, 63):
                    resume()
                    time.sleep(.05)
                    guard()
                pause()
                message = receive()
                time.sleep(.20)
            if message.get("state") != "READY":
                raise RuntimeError("invalid readiness message")
            result["preparation"] = dict(message, wall_seconds=time.monotonic() - begin, peak_c=peak)
            print(json.dumps(result["preparation"]), flush=True)
            for trial in plan:
                begin = time.monotonic()
                while guard() > args.start:
                    if time.monotonic() - begin > 150:
                        raise RuntimeError("cooldown timeout")
                    time.sleep(.25)
                starting = peak = guard()
                result["active_trial"] = {"name": trial["name"], "mode": trial["mode"],
                                          "starting_c": starting, "cooldown_seconds": time.monotonic() - begin}
                (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
                process.stdin.write(json.dumps(trial) + "\n")
                process.stdin.flush()
                resume()
                began = time.monotonic()
                message = None
                while message is None:
                    guard()
                    if time.monotonic() - began > 25:
                        raise RuntimeError("trial timeout")
                    message = receive()
                    if message is None:
                        time.sleep(.05)
                pause()
                report = dict(message, starting_c=starting, peak_c=peak, final_c=guard(),
                              cooldown_seconds=began - begin)
                result["trials"].append(report)
                result.pop("active_trial")
                (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
                print(json.dumps(report), flush=True)
            result["state"] = "COMPLETE"
        except Exception as error:
            result.update(state="STOPPED", reason=str(error), peak_c=peak)
            print(json.dumps({k: result[k] for k in ("state", "reason", "peak_c")}), flush=True)
        finally:
            reap()
            process.stdin.close()
            process.stdout.close()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            try:
                result["final_c"] = max(temperatures())
            except (OSError, ValueError, RuntimeError):
                result["final_c"] = None
            (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    return 0 if result["state"] == "COMPLETE" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--threads", type=int, choices=(1, 2), default=1)
    parser.add_argument("--a76", action="store_true")
    parser.add_argument("--start", type=float, default=62)
    parser.add_argument("--stop", type=float, default=70)
    args = parser.parse_args()
    if not 0 < args.start <= 63 < args.stop <= 70:
        parser.error("require start at most 63 C and stop at most 70 C")
    if args.worker:
        worker(args)
        return 0
    if args.plan is None:
        parser.error("--plan is required")
    return guarded(args)


if __name__ == "__main__":
    sys.exit(main())
