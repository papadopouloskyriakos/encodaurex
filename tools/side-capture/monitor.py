#!/usr/bin/env python3
"""Mirror one bounded Cross9 capture. Only the board arm command opens an input."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import struct
import subprocess
import sys
import time


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def write_json(path, data):
    with path.open("x") as fp:
        json.dump(data, fp, indent=2, allow_nan=False)
        fp.write("\n")
        fp.flush()
        os.fsync(fp.fileno())


class Peer:
    def __init__(self, host, board, run, edition):
        if not board.startswith("/") or not run.startswith("/"):
            raise ValueError("board program and run must have absolute paths")
        if host and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*", host):
            raise ValueError("use a configured SSH host alias")
        self.host, self.board, self.run, self.edition = host, board, run, str(edition)

    def command(self, action, *values):
        args = [self.board, action, self.run, self.edition, *map(str, values)]
        if self.host:
            return ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=5",
                    "-oServerAliveInterval=4", "-oServerAliveCountMax=2", "--", self.host, shlex.join(args)]
        return args

    def read(self, action, *values):
        return subprocess.run(self.command(action, *values), capture_output=True, text=True, timeout=16)


def copy_stream(peer, dest, deadline, cancel):
    attempts = 0
    with dest.open("xb", buffering=0) as fp:
        while attempts < 16 and time.monotonic() < deadline and not cancel.is_set():
            # The board checks the saved byte offset even after closure.
            attempts += 1
            proc = subprocess.Popen(peer.command("stream", fp.tell()), stdout=subprocess.PIPE)
            try:
                while time.monotonic() < deadline and not cancel.is_set():
                    if not select.select([proc.stdout], [], [], 2)[0]:
                        continue
                    block = os.read(proc.stdout.fileno(), 256*1024)
                    if not block:
                        break
                    view = memoryview(block)
                    while view:
                        count = fp.write(view)
                        if not count:
                            raise OSError("short mirror write")
                        view = view[count:]
                status = proc.wait(timeout=4)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
            if status == 0:
                os.fsync(fp.fileno())
                return attempts
            if status == 3:
                raise ValueError("board closed before the PCM mirror became available")
            time.sleep(.75)
    raise ValueError("mirror retry or time limit reached")


def seal(raw, out, inventory):
    text = inventory.splitlines()
    state = dict(field.split("=", 1) for field in text[0].split())
    frames = int(state["frames"])
    if state["board_copy"] != "true" or raw.stat().st_size != 44 + 8*frames:
        raise ValueError("unverified board copy or frame count")
    seals = {name: value for value, name in re.findall(r"^([a-f0-9]{64})  (capture\.part|capture\.wav)$", inventory, re.M)}
    provisional, pcm, wav = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    pending = out / "capture.building"
    with raw.open("rb") as src, pending.open("xb") as dst:
        h = src.read(44)
        if (len(h) != 44 or h[:4] != b"RIFF" or h[8:16] != b"WAVEfmt " or h[36:40] != b"data" or
                struct.unpack_from("<IHHIIHH", h, 16) != (16, 1, 2, 48000, 384000, 8, 32)):
            raise ValueError("unexpected PCM header")
        provisional.update(h)
        h = bytearray(h)
        struct.pack_into("<I", h, 4, frames*8+36)
        struct.pack_into("<I", h, 40, frames*8)
        dst.write(h)
        wav.update(h)
        for block in iter(lambda: src.read(1<<20), b""):
            provisional.update(block)
            pcm.update(block)
            wav.update(block)
            dst.write(block)
        dst.flush()
        os.fsync(dst.fileno())
    if seals != {"capture.part": provisional.hexdigest(), "capture.wav": wav.hexdigest()}:
        raise ValueError("independent mirror differs from board seal")
    os.link(pending, out/"capture.wav")
    pending.unlink()
    log = dict(re.findall(r"\b(\w+)=(\d+)\b", "\n".join(text[1:])))
    complete = (state["exit"] == state["worker_exit"] == "0" and state["reason"] == "protected-tail" and
                log.get("transferred") == log.get("adc_frames") == log.get("persisted") == str(frames)
                and log.get("xruns") == "0" and log.get("injected_writer_delay_us") == "0" and
                (state["fixture"] == "1" or state["mixer_restored"] == state["lease_released"] == "true"))
    return dict(board=state, worker=log, frames=frames, same_unrepaired_mirror=True, complete=complete,
                wav_sha256=wav.hexdigest(), pcm_sha256=pcm.hexdigest(), provisional_sha256=provisional.hexdigest(),
                maximum_read_interval_ms=int(log["max_success_gap_us"])/1000 if "max_success_gap_us" in log else None,
                minimum_sampled_free_ring_frames=16384-int(log["max_sampled_avail"]) if "max_sampled_avail" in log else None,
                epipe_observed=bool(re.search(r"^fatal .*errno=-32\b", inventory, re.M)))


def monitor(peer, out, controls, edition):
    # Validate controls before creating any session. Monitoring itself cannot arm.
    from controls import kit, observe
    kit(controls, edition)
    out.mkdir(mode=0o700)
    if shutil.disk_usage(out).free < 2_100_000_000:
        raise ValueError("need 2.1 GB for independent raw mirror and final WAV")
    raw, closed = out/"mirror.part", out/"stream-closed"
    previous = None
    tail = None
    started = time.monotonic()
    deadline = started + 2400
    cancel = Event()
    with ThreadPoolExecutor(max_workers=2) as workers:
        copying = workers.submit(copy_stream, peer, raw, deadline, cancel)
        observer = None
        armed = False
        fault = None
        stale_check = started
        last_growth = started
        try:
            while not copying.done():
                now = time.monotonic()
                if now > deadline:
                    raise TimeoutError("bounded acquisition wait expired")
                size = raw.stat().st_size if raw.exists() else 0
                if size >= 44 and observer is None:
                    observer = workers.submit(observe, raw, controls, edition, out/"controls.jsonl", closed)
                if previous is None or size > previous["bytes"]:
                    last_growth = now
                if previous and previous["bytes"] > 44 and size > previous["bytes"] and observer and not armed:
                    witness = peer.read("witness")
                    if witness.returncode == 0:
                        data = dict(edition=edition, board=witness.stdout.strip(), mirror=[previous, dict(utc=utc(), bytes=size)])
                        write_json(out/"armed.json", data)
                        print("ARMED", json.dumps(data), flush=True)
                        armed = True
                previous = dict(utc=utc(), bytes=size)
                if observer and observer.done() and tail is None:
                    proof = observer.result()
                    if proof:
                        accepted = peer.read("tail", *proof["end_frames"], proof["archived_through_this_frame"])
                        accepted.check_returncode()
                        tail = proof
                        print("CUE STOP — protected ENDs and saved mirror tail", flush=True)
                if now-last_growth >= 2 and now >= stale_check and not fault:
                    stale_check = now+2
                    notice = peer.read("fault")
                    if notice.returncode == 0 and notice.stdout.strip():
                        fault = notice.stdout.strip()
                        print("CHECK CAPTURE / STOP on fault:", fault, flush=True)
                time.sleep(.2)
            attempts = copying.result()
        except BaseException:
            # Loss of the independent copy or observer cannot produce a clean read.
            try:
                peer.read("abort")
            finally:
                cancel.set()
            raise
        finally:
            closed.touch(exist_ok=False)
        if observer:
            observer.result()
    inventory = peer.read("inventory")
    inventory.check_returncode()
    (out/"board-inventory.txt").write_text(inventory.stdout)
    result = seal(raw, out, inventory.stdout)
    result.update(edition=edition, completed_utc=utc(), stream_attempts=attempts, protected_tail=tail)
    result["complete"] = result["complete"] and tail is not None
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", help="absolute path to staged board program")
    parser.add_argument("run", help="absolute path to the board's current capture")
    parser.add_argument("edition", type=int)
    parser.add_argument("controls", type=Path, help="directory with manifest.json, master-receipt.json and control-source.bin")
    parser.add_argument("out", type=Path)
    parser.add_argument("--ssh", metavar="HOST", help="configured board SSH alias (omit for local file fixtures)")
    a = parser.parse_args()
    os.umask(0o077)
    if a.out.exists():
        parser.error("output directory must be fresh")
    peer = Peer(a.ssh, a.board, a.run, a.edition)
    try:
        result = monitor(peer, a.out, a.controls, a.edition)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print("Acquisition incomplete:", exc, file=sys.stderr)
        if a.out.is_dir() and (a.out/"stream-closed").is_file():
            write_json(a.out/"receipt.json", dict(complete=False, error=str(exc), edition=a.edition, utc=utc()))
        return 3
    write_json(a.out/"receipt.json", result)
    print(json.dumps(result), flush=True)
    return 0 if result["complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
