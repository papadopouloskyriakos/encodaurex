"""Own the ULTRA V3 input only while no foreground job wants the device."""

import errno
import fcntl
import hashlib
import json
import os
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

GUARD = Path("/run/encodaurex-bench-guard")
CARD = Path("/proc/asound/V3")
STREAM_FRAMES = 960
BASELINE = "4b219d2969cd975734eff24072291a78cabf4652da7a45e22af867c8abc22b12"
LISTENING = "fb3a7b95fbd4ccc19692627ce791914990fca82fc15f4b2ed163e44a2e697918"
CONTROLS = (
    ("Speaker Playback Volume", "0,0", "104,104"),
    ("Left Input Boost Mixer LINPUT3 Volume", "3", "0"),
    ("Right Input Boost Mixer RINPUT3 Volume", "3", "0"),
)


class Busy(Exception):
    """The board cannot currently grant capture ownership."""


class GuardLock:
    """A foreground open breaks our Linux file lease before its nonblocking flock."""

    def __init__(self, directory):
        self.path = directory / "lock"
        self.fd = None

    def acquire(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.fcntl(fd, fcntl.F_SETOWN, os.getpid())
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BaseException:
                os.close(fd)
                raise
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise Busy("foreground audio owner") from exc
            raise
        self.fd = fd

    @property
    def owned(self):
        return self.fd is not None and fcntl.fcntl(self.fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK

    def close(self):
        if self.fd is not None:
            # Release the flock before the final close wakes a waiting open.
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


def output(*args):
    return subprocess.check_output(args, timeout=3, stdin=subprocess.DEVNULL)


def checked(condition, reason):
    if not condition:
        raise Busy(reason)


def wait_until(check, timeout, reason):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            raise Busy(reason)
        time.sleep(0.05)


def text(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ""


def mixer():
    return output("amixer", "-c", "V3", "contents")


def set_control(key, value):
    output("amixer", "-q", "-c", "V3", "cset", "name=" + key, value)
    checked(
        "  : values=" + value
        in output("amixer", "-c", "V3", "cget", "name=" + key).decode().splitlines(),
        "mixer readback failed",
    )


def owner():
    # Restrict lookup to the unique reservation. An activatable name without a PID is idle.
    for line in output("busctl", "--user", "--no-pager", "--no-legend", "list").decode().splitlines():
        fields = line.split()
        if (
            len(fields) >= 3
            and fields[0] == "org.freedesktop.ReserveDevice1.Audio1"
            and fields[1].isdigit()
        ):
            return int(fields[1]), fields[2]
    return None, None


class Board:
    command = (
        "arecord",
        "--fatal-errors",
        "-q",
        "-D",
        "hw:V3,0",
        "-c",
        "2",
        "-r",
        "48000",
        "-f",
        "S32_LE",
        f"--period-size={STREAM_FRAMES}",
        "--buffer-size=16384",
        "-t",
        "raw",
    )

    def __init__(self, lock):
        self.lock = lock
        self.ticket = None
        self.deadline = 0
        self.reserver = None

    def identity(self):
        checked(
            Path("/proc/device-tree/model").read_bytes().rstrip(b"\x00") == b"Radxa Cubie A7Z"
            and os.uname().release == "6.6.98-8-aw2511"
            and Path("/sys/bus/i2c/devices/7-001a/driver").resolve().name == "wm8960"
            and CARD.resolve() == Path("/proc/asound/card1"),
            "unexpected board or codec",
        )
        for name in ("encodaurex-bench-guard.path", "encodaurex-ultra-v3.service"):
            output("systemctl", "is-active", "--quiet", name)

    def reserved(self):
        return self.reserver.poll() is None and owner() == (self.reserver.pid, "pw-reserve")

    def idle(self):
        return all(text(CARD / f"pcm0{direction}/sub0/status") == "closed" for direction in ("c", "p"))

    def pipewire_idle(self):
        for obj in json.loads(output("pw-dump")):
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            node = obj.get("info") or {}
            props = node.get("props") or {}
            card = props.get("api.alsa.pcm.card", props.get("api.alsa.card"))
            if str(card) == "1" and node.get("state") == "running":
                return False
        return True

    def renew(self):
        ticket = str(uuid.uuid4())
        new = GUARD / "new"
        new.write_text(ticket + "\n")
        new.replace(GUARD / "armed")
        self.ticket = ticket
        self.deadline = time.monotonic() + 15
        wait_until(
            lambda: text(GUARD / "ready") == self.ticket and text(GUARD / "armed") == self.ticket,
            3,
            "guard did not acknowledge capture",
        )

    def check(self, pid):
        status = (CARD / "pcm0c/sub0/status").read_text().splitlines()
        checked(
            any(line.split() == ["owner_pid", ":", str(pid)] for line in status)
            and text(CARD / "pcm0p/sub0/status") == "closed",
            "PCM ownership changed",
        )
        checked(
            text(GUARD / "armed") == self.ticket
            and text(GUARD / "ready") == self.ticket
            and self.reserved(),
            "guard or Audio1 reservation lost",
        )
        if time.monotonic() >= self.deadline:
            checked(time.monotonic() < self.deadline + 18, "guard renewal overdue")
            checked(hashlib.sha256(mixer()).hexdigest() == LISTENING, "input routing changed")
            self.renew()

    def restore(self, baseline):
        self.identity()
        checked(
            text(GUARD / "armed") == self.ticket
            and text(GUARD / "boot") == text(Path("/proc/sys/kernel/random/boot_id")),
            "guard ownership changed",
        )
        for key, _, original in reversed(CONTROLS):
            set_control(key, original)
        after = mixer()
        checked(after == baseline, "mixer restore differs from snapshot")
        (GUARD / "mixer.after").write_bytes(after)
        checked(text(GUARD / "armed") == self.ticket, "lost ticket during restore")
        (GUARD / "armed").unlink()
        wait_until(lambda: not (GUARD / "ready").exists(), 3, "watchdog still restoring")

    @contextmanager
    def session(self):
        self.identity()
        checked(not any((GUARD / name).exists() for name in ("armed", "ready")), "guard is active")
        for scope, pattern in (([], "ea-v3-*"), (["--user"], "encodaurex-restore-*")):
            checked(
                not output("systemctl", *scope, "list-timers", "--all", "--no-legend", pattern).strip(),
                "mixer timer is active",
            )
        checked(
            owner()[1] in (None, "wireplumber") and self.idle() and self.pipewire_idle(),
            "audio device is in use",
        )
        checked(self.lock.owned, "foreground admission")
        # Above WirePlumber's idle reservation and below the bench's priority of 100.
        self.reserver = subprocess.Popen(
            ["pw-reserve", "-n", "Audio1", "-a", "EncodAurexTapeBridge", "-p", "50", "-r"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        try:
            wait_until(lambda: self.reserved() and self.idle(), 5, "Audio1 unavailable")
            baseline = mixer()
            checked(hashlib.sha256(baseline).hexdigest() == BASELINE, "unexpected mixer baseline")
            checked(self.lock.owned, "foreground admission")
            (GUARD / "mixer.before").write_bytes(baseline)
            (GUARD / "boot").write_bytes(Path("/proc/sys/kernel/random/boot_id").read_bytes())
            try:
                self.renew()
                for key, active, _ in CONTROLS:
                    set_control(key, active)
                checked(
                    hashlib.sha256(mixer()).hexdigest() == LISTENING, "unexpected line input routing"
                )
                checked(self.reserved() and self.idle(), "capture reservation lost")
                yield
            finally:
                if self.ticket:
                    self.restore(baseline)
        finally:
            self.ticket = None
            self.reserver.terminate()
            try:
                self.reserver.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.reserver.kill()
                self.reserver.wait()
