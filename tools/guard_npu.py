"""Independent Linux thermal guard for a short isolated inference command."""

import argparse
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def parent_death(parent, sig=signal.SIGKILL):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, int(sig), 0, 0, 0) != 0 or os.getppid() != parent:
        raise RuntimeError("unable to bind worker lifetime to its parent")


def sensors():
    result = {}
    for path in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        value = int(path.read_text()) / 1000
        if not 0 < value < 120:
            raise RuntimeError("invalid thermal sensor")
        result[path.parent.name + "/" + path.with_name("type").read_text().strip()] = value
    if not result:
        raise RuntimeError("thermal sensors unavailable")
    return result


def irq():
    try:
        for line in Path("/proc/interrupts").read_text().splitlines():
            if line.split()[-1:] == ["vipcore_0"]:
                counts = []
                for word in line.split()[1:]:
                    if not word.isdecimal():
                        break
                    counts.append(int(word))
                return sum(counts) if counts else None
    except OSError:
        pass
    return None


def clocks():
    result = {}
    patterns = (("cpu", "/sys/devices/system/cpu/cpufreq", "policy*/scaling_cur_freq"),
                ("device", "/sys/class/devfreq", "*/cur_freq"))
    for kind, root, pattern in patterns:
        for path in Path(root).glob(pattern):
            try:
                result[kind + "/" + path.parent.name] = int(path.read_text())
            except (OSError, ValueError):
                continue
    return result


def ready():
    """The worker calls this before any NPU init or measured inference."""
    path = os.environ.get("EA_READY_FILE")
    go = os.environ.get("EA_GO_FILE")
    if not path or not go:
        raise RuntimeError("run hardware checks through tools/guard_npu.py")
    Path(path).write_text("ready\n")
    deadline = time.monotonic() + 180
    while not Path(go).exists():
        if time.monotonic() > deadline:
            raise RuntimeError("guard did not release worker")
        time.sleep(.05)


def guarded(args):
    initial = sensors()
    if len(initial) != 8:
        raise RuntimeError("expected all eight A733 thermal zones")
    keys = set(initial)
    args.output.mkdir(mode=0o700)
    process = None
    started = time.monotonic()
    result = {"state": "WAITING", "stop_c": args.stop, "start_c": args.start,
              "initial": initial, "irq_before": irq(), "clocks_before": clocks(),
              "origin_monotonic": started}
    peak = dict(initial)

    def reap():
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                result["unreaped_worker"] = True

    def interrupted(signum, frame):
        raise InterruptedError("guard interrupted")

    previous = {sig: signal.signal(sig, interrupted)
                for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    with (args.output / "thermal.jsonl").open("x") as trace:
        def sample(active=False):
            values = sensors()
            if set(values) != keys:
                raise RuntimeError("thermal sensor set changed")
            for name, value in values.items():
                peak[name] = max(peak[name], value)
            now = time.monotonic()
            trace.write(json.dumps({"seconds": now - started, "monotonic": now, "c": values}) + "\n")
            trace.flush()
            if active and max(values.values()) >= args.stop:
                raise RuntimeError("thermal cutoff")
            return values

        def cool(active=False):
            begin = time.monotonic()
            count = 0
            while count < 3:
                values = sample(active)
                count = count + 1 if max(values.values()) <= args.start else 0
                if time.monotonic() - begin > args.cooldown:
                    raise RuntimeError("idle temperature gate not reached")
                if count < 3:
                    time.sleep(2)
            return values

        try:
            result["admitted"] = cool()
            result["admitted_monotonic"] = time.monotonic()
            env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                       PYTHONDONTWRITEBYTECODE="1",
                       EA_READY_FILE=str(args.output / "ready"), EA_GO_FILE=str(args.output / "go"))
            command = [sys.executable, "-B", str(Path(__file__).resolve()),
                       "--child", str(os.getpid()), "--", *args.command]
            with (args.output / "stdout.txt").open("x") as stdout, \
                    (args.output / "stderr.txt").open("x") as stderr:
                process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                           stdout=stdout, stderr=stderr, start_new_session=True)
                os.killpg(process.pid, signal.SIGSTOP)
                begin = time.monotonic()
                while not (args.output / "ready").exists():
                    values = sample(True)
                    if process.poll() is not None:
                        raise RuntimeError("worker failed during preparation")
                    if time.monotonic() - begin > 240:
                        raise RuntimeError("preparation timeout")
                    if max(values.values()) < 62.5:
                        os.killpg(process.pid, signal.SIGCONT)
                        time.sleep(.05)
                        os.killpg(process.pid, signal.SIGSTOP)
                    time.sleep(.20)
                result["setup_wall_seconds"] = time.monotonic() - begin
                result["prepared_monotonic"] = time.monotonic()
                result["test_start"] = cool(True)
                result["test_irq_before"] = irq()
                (args.output / "go").write_text("go\n")
                os.killpg(process.pid, signal.SIGCONT)
                begin = time.monotonic()
                result["test_start_monotonic"] = begin
                while process.poll() is None:
                    sample(True)
                    if time.monotonic() - begin > args.timeout:
                        raise RuntimeError("worker timeout")
                    time.sleep(.05)
                result.update(test_wall_seconds=time.monotonic() - begin,
                              test_end_monotonic=time.monotonic(),
                              returncode=process.returncode,
                              state="COMPLETE" if process.returncode == 0 else "FAILED")
        except (OSError, ValueError, RuntimeError, InterruptedError) as error:
            result.update(state="STOPPED", reason=str(error), stopped_monotonic=time.monotonic())
        finally:
            reap()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            try:
                result["final"] = sensors()
                for name, value in result["final"].items():
                    peak[name] = max(peak.get(name, value), value)
            except (OSError, ValueError, RuntimeError):
                result["final"] = None
            result.update(peak=peak, irq_after=irq(), clocks_after=clocks(),
                          elapsed_seconds=time.monotonic() - started)
            (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)
    return 0 if result["state"] == "COMPLETE" else 1


def main():
    if sys.argv[1:2] == ["--child"]:
        parent_death(int(sys.argv[2]))
        os.execvp(sys.argv[4], sys.argv[4:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", type=float, default=62)
    parser.add_argument("--stop", type=float, default=68)
    parser.add_argument("--cooldown", type=float, default=180)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command.pop(0)
    if (not args.command or not 0 < args.start <= 62 < args.stop <= 68
            or not 0 < args.timeout <= 30 or not 0 < args.cooldown <= 600):
        parser.error("require a command, start at most 62 C, stop at most 68 C, timeout at most 30 s, cooldown at most 600 s")
    parent_death(os.getppid(), signal.SIGTERM)
    return guarded(args)


if __name__ == "__main__":
    sys.exit(main())
