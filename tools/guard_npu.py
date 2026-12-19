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

try:
    from tools.npu_telemetry import benchmark_limits, check_cpu_cap, check_limits, protections, telemetry
    from tools.sustained_monitor import Equilibrium, Progress
except ModuleNotFoundError:
    from npu_telemetry import benchmark_limits, check_cpu_cap, check_limits, protections, telemetry
    from sustained_monitor import Equilibrium, Progress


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


def finish_reason(elapsed, duration, report, continuous=False):
    if elapsed >= duration:
        return 'active ceiling'
    if not continuous and report and report['equilibrium']:
        return 'equilibrium'
    return None


def lease_identity(pid):
    fields = Path('/proc', str(pid), 'stat').read_text().rsplit(')', 1)[1].split()
    if fields[0] == 'Z':
        raise RuntimeError('lease owner exited')
    return fields[19]


def guarded(args):
    initial = sensors()
    if len(initial) != 8:
        raise RuntimeError("expected all eight A733 thermal zones")
    keys = set(initial)
    profile = getattr(args, 'profile', 'standard')
    observed = getattr(args, 'telemetry', False) or profile == 'a733-benchmark80'
    config = None
    limits = {key: args.stop for key in keys}
    if profile == 'a733-benchmark80':
        model = Path('/sys/firmware/devicetree/base/model').read_bytes().rstrip(b'\0')
        if model != b'Radxa Cubie A7Z' or os.uname().release != '6.6.98-8-aw2511':
            raise RuntimeError('benchmark profile requires the reviewed A7Z release')
        config = protections()
        limits = benchmark_limits(config, args.stop)
        check_limits(initial, limits)
    baseline = telemetry() if observed else None
    cap = getattr(args, 'max_a76_khz', None)
    if cap is not None:
        check_cpu_cap(baseline, baseline, cap)
    if getattr(args, 'require_dram_demand', False):
        if baseline['devices']['a020000.dmcfreq']['governor'] != 'sunxi_actmon':
            raise RuntimeError('DRAM demand lease is not active')
    args.output.mkdir(mode=0o700)
    process = None
    started = time.monotonic()
    result = {"state": "WAITING", "stop_c": args.stop, "start_c": args.start,
              "initial": initial, "irq_before": irq(), "clocks_before": clocks(),
              "origin_monotonic": started, "profile": profile, "zone_limits_c": limits,
              "protections_before": config, "telemetry_enabled": observed,
              "telemetry_before": baseline, "max_a76_khz": cap}
    peak = dict(initial)
    observed_at = 0.0
    protection_at = 0.0
    sustained = (getattr(args, 'sustained_seconds', None) or getattr(args, 'screen_seconds', None)
                 or getattr(args, 'validation30', False) and 1800
                 or getattr(args, 'playback_seconds', None))
    continuous = bool(getattr(args, 'validation30', False) or getattr(args, 'playback_seconds', None))
    lease_pid = getattr(args, 'lease_pid', None)
    lease_start = lease_identity(lease_pid) if lease_pid is not None else None
    result.update(lease_pid=lease_pid, lease_start_ticks=lease_start,
                  lease_deadline=getattr(args, 'lease_deadline', None), lease_checks=0,
                  continuous_measurement=continuous)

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
            nonlocal observed_at, protection_at
            values = sensors()
            if set(values) != keys:
                raise RuntimeError("thermal sensor set changed")
            for name, value in values.items():
                peak[name] = max(peak[name], value)
            now = time.monotonic()
            if lease_pid is not None:
                if lease_identity(lease_pid) != lease_start or now >= args.lease_deadline - 20:
                    raise RuntimeError('lease lifetime lost or teardown margin exhausted')
                result['lease_checks'] += 1
            record = {"seconds": now - started, "monotonic": now, "c": values}
            if observed and now - observed_at >= .5:
                record['telemetry'] = telemetry(process.pid if process is not None else None)
                observed_at = now
            trace.write(json.dumps(record) + "\n")
            trace.flush()
            if active:
                check_limits(values, limits)
            if getattr(args, 'require_dram_demand', False) and 'telemetry' in record:
                if record['telemetry']['devices']['a020000.dmcfreq']['governor'] != 'sunxi_actmon':
                    raise RuntimeError('DRAM demand lease ended')
            if cap is not None and 'telemetry' in record:
                check_cpu_cap(record['telemetry'], baseline, cap)
            if config is not None and now - protection_at >= 2:
                if protections() != config:
                    raise RuntimeError('kernel thermal protections changed')
                protection_at = now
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
            if sustained is not None:
                env.update(EA_PROGRESS_FILE=str(args.output / 'progress.json'),
                           EA_STOP_FILE=str(args.output / 'finish'))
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
                if sustained is not None and args.lease_deadline - time.monotonic() < args.timeout + 30:
                    raise RuntimeError('insufficient bounded lease time for sustained test')
                result["test_irq_before"] = irq()
                (args.output / "go").write_text("go\n")
                os.killpg(process.pid, signal.SIGCONT)
                begin = time.monotonic()
                result["test_start_monotonic"] = begin
                watch = Progress(begin)
                equilibrium = Equilibrium()
                finish_requested = False
                if sustained is not None:
                    result['thermal_bins'] = []
                while process.poll() is None:
                    values = sample(True)
                    if sustained is not None:
                        now = time.monotonic()
                        progress = watch.read(args.output / 'progress.json', now)
                        if progress and progress.get('origin_monotonic') is not None:
                            elapsed = now - progress['origin_monotonic']
                            report = equilibrium.add(elapsed, values)
                            if report is not None:
                                result['thermal_bins'].append(report)
                                with (args.output / 'equilibrium.jsonl').open('a') as log:
                                    log.write(json.dumps(report) + '\n')
                                print(json.dumps({'thermal_bin': report, 'worker': progress}), flush=True)
                            reason = finish_reason(elapsed, sustained, report, continuous)
                            if not finish_requested and reason:
                                (args.output / 'finish').write_text(reason + '\n')
                                result['finish_reason'] = reason
                                result['finish_requested_monotonic'] = now
                                finish_requested = True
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
                result.update(state='STOPPED', final_sensor_error=True)
                result.setdefault('reason', 'final thermal sensor read failed')
            try:
                result['telemetry_after'] = telemetry() if observed else None
                result['protections_after'] = protections() if config is not None else None
                if config is not None and result['protections_after'] != config:
                    raise RuntimeError('kernel thermal protections changed')
            except (OSError, ValueError, RuntimeError) as error:
                result.update(state='STOPPED', final_telemetry_error=str(error))
                result.setdefault('reason', str(error))
            result.update(peak=peak, irq_after=irq(), clocks_after=clocks(),
                          elapsed_seconds=time.monotonic() - started)
            (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)
    return 0 if result["state"] == "COMPLETE" else 1


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", type=float, default=62)
    parser.add_argument('--profile', choices=('standard', 'a733-benchmark80'), default='standard')
    parser.add_argument("--stop", type=float)
    parser.add_argument('--telemetry', action='store_true')
    parser.add_argument('--require-dram-demand', action='store_true')
    parser.add_argument("--cooldown", type=float, default=180)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument('--sustained-seconds', type=int)
    parser.add_argument('--screen-seconds', type=int)
    parser.add_argument('--validation30', action='store_true')
    parser.add_argument('--playback-seconds', type=float)
    parser.add_argument('--lease-pid', type=int)
    parser.add_argument('--max-a76-khz', type=int)
    parser.add_argument('--lease-deadline', type=float)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    maximum = 80 if args.profile == 'a733-benchmark80' else 68
    args.stop = maximum if args.stop is None else args.stop
    args.telemetry = args.telemetry or args.require_dram_demand or args.profile == 'a733-benchmark80'
    if args.command[:1] == ["--"]:
        args.command.pop(0)
    if args.screen_seconds is not None and (args.sustained_seconds is not None
                                            or not 60 <= args.screen_seconds <= 90
                                            or args.max_a76_khz is None):
        parser.error('screen requires an explicit A76 cap and 60 to 90 seconds')
    if args.max_a76_khz is not None and (not 416000 < args.max_a76_khz < 2002000
                                        or args.profile != 'a733-benchmark80'
                                        or not args.require_dram_demand):
        parser.error('cap monitoring requires the reviewed profile and demand lease')
    modes = [args.sustained_seconds is not None, args.screen_seconds is not None,
             args.validation30, args.playback_seconds is not None]
    if sum(modes) > 1:
        parser.error('choose one bounded playback mode')
    if args.validation30 and args.max_a76_khz != 1014000:
        parser.error('validation30 requires the 1014000 kHz profile')
    if args.playback_seconds is not None and not 0 < args.playback_seconds <= 1800:
        parser.error('normal playback is bounded to 1800 seconds')
    if args.lease_pid is not None and (args.lease_pid <= 1 or args.lease_deadline is None):
        parser.error('lease monitoring requires a process and deadline')
    if (args.validation30 or args.playback_seconds is not None) and args.lease_pid is None:
        parser.error('profile playback requires independent lease process monitoring')
    duration = args.sustained_seconds or args.screen_seconds or (1800 if args.validation30 else args.playback_seconds)
    if duration is not None and ((args.sustained_seconds is not None and not 600 <= duration <= 1320)
                                or args.profile != 'a733-benchmark80'
                                or not args.require_dram_demand or args.lease_deadline is None
                                or not 0 < args.lease_deadline < float('inf')
                                or not duration < args.timeout <= duration + 30):
        parser.error('sustained mode requires the reviewed profile, demand lease deadline and bounded duration')
    limit = 30 if duration is None else duration + 30
    if (not args.command or not 0 < args.start <= 62 < args.stop <= maximum
            or not 0 < args.timeout <= limit or not 0 < args.cooldown <= 600):
        parser.error('require a command, start at most 62 C, stop within the selected profile, timeout at most 30 s, cooldown at most 600 s')
    return args


def main():
    if sys.argv[1:2] == ["--child"]:
        parent_death(int(sys.argv[2]))
        os.execvp(sys.argv[4], sys.argv[4:])
    args = parse_args()
    parent_death(os.getppid(), signal.SIGTERM)
    return guarded(args)


if __name__ == "__main__":
    sys.exit(main())
