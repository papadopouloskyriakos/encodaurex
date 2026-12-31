#!/usr/bin/env python3
"""Prepare or receive a recording for an explicitly selected cassette deck."""

import argparse
from contextlib import contextmanager
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import math
import wave

import numpy as np
import aurex
import yamaha
from wire import FS, GROUP

AUREX = "aurex"
YAMAHA = "kx-10"


def profile(device, mode=None, bitrate=None, peak=None):
    if device == AUREX:
        if any(v is not None for v in (mode, bitrate, peak)):
            raise ValueError(
                "Modem, peak and codec overrides apply to the Yamaha trial profile"
            )
        return dict(
            device=device,
            model="AX-W10C",
            bias="DC",
            erase="permanent magnet",
            modem="Cross9",
            row_frames=3432,
            source_rows=17,
            wire_rows=20,
            outer_depth=9,
            receiver="Cross9 progressive",
            encoder="stereo RVQ, 16 stock and 4 extension books",
            codec_nominal_kbps=30,
            clock_hz=1000,
            reference_edition=1832066059,
            reference_active_transport_kbps=34.999,
            reference_full_side_transport_kbps=29.695,
        )
    if device != YAMAHA:
        raise ValueError("Unknown deck")
    mode = mode or "s16-7"
    bitrate = 16 if bitrate is None else bitrate
    peak = 0.81 if peak is None else peak
    if mode not in yamaha.MODES or not 6 <= bitrate <= 64 or not 0 < peak <= 1:
        raise ValueError("Invalid Yamaha modem, Opus bitrate or peak")
    number, sps, carrier = yamaha.MODES[mode]
    return dict(
        device=device,
        model="KX-10",
        bias="high-frequency AC with HX Pro",
        erase="erase head",
        modem=mode,
        wire_id=number,
        carrier_hz=carrier,
        clock_hz=1200,
        row_frames=480 * sps,
        source_rows=17,
        wire_rows=20,
        outer_depth=1,
        inner="two RS(208,192) words per row",
        receiver="S16 confidence-assisted RS",
        encoder="stereo Opus CBR",
        codec_nominal_kbps=bitrate,
        peak=peak,
    )


@contextmanager
def fresh(path):
    path.mkdir(mode=0o700)
    try:
        yield path
    except BaseException:
        shutil.rmtree(path)
        raise


def master(a, cfg):
    edition = a.edition if a.edition is not None else secrets.randbelow(2**32 - 1) + 1
    with fresh(a.output) as out:
        if a.device == AUREX:
            if a.tokens:
                if a.stock or a.extension:
                    raise ValueError(
                        "Choose a token archive or PCM and both model files"
                    )
                with np.load(a.input, allow_pickle=False) as z:
                    samples = z["samples"]
                    if samples.shape != () or samples.dtype.kind not in "iu":
                        raise ValueError("Archive has an invalid sample count")
                    data, used = aurex.payload(
                        z["codes"], z["scales"], int(samples), edition
                    )
            else:
                if not a.stock or not a.extension:
                    raise ValueError("Supply --stock and --extension to encode PCM")
                data, used = aurex.payload(
                    *aurex.encode_pcm(a.input, a.stock, a.extension), edition
                )
            render = partial(aurex.render, source=data, edition=edition)
        else:
            if a.tokens or a.stock or a.extension:
                raise ValueError("The Yamaha encoder accepts audio input")
            cargo = out / "source.opus"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-xerror",
                    "-i",
                    a.input,
                    "-map",
                    "0:a:0",
                    "-map_metadata",
                    "-1",
                    "-vn",
                    "-ac",
                    "2",
                    "-ar",
                    str(FS),
                    "-c:a",
                    "libopus",
                    "-b:a",
                    f"{cfg['codec_nominal_kbps']}k",
                    "-vbr",
                    "off",
                    "-f",
                    "ogg",
                    cargo,
                ],
                check=True,
            )
            data = cargo.read_bytes()
            used = len(data)
            render = partial(
                yamaha.render,
                data=data,
                edition=edition,
                mode=cfg["modem"],
                peak=cfg["peak"],
            )
        with wave.open(str(out / "master.wav"), "wb") as wav:
            wav.setparams((2, 4, FS, 0, "NONE", ""))

            def write(samples):
                if (
                    samples.ndim != 2
                    or not np.isfinite(samples).all()
                    or np.max(abs(samples)) > 1.0000001
                ):
                    raise ValueError("Invalid modem waveform")
                q = np.rint(samples * 32767).astype("<i4") * 65536
                if q.shape[1] == 1:
                    q = np.repeat(q, 2, axis=1)
                wav.writeframesraw(q.tobytes())
                return len(q)

            active, frames = render(write)
            if frames != wav.getnframes():
                raise ValueError("Master frame count differs from the schedule")
        transport = (
            len(data)
            if a.device == AUREX
            else GROUP * math.ceil((used + 2 * yamaha.HEADER.size) / GROUP)
        )
        stats = dict(
            profile=cfg,
            edition=edition,
            file_or_used_programme_bytes=used,
            transport_source_bytes=transport,
            source_sha256=hashlib.sha256(data).hexdigest(),
            active_frames=active,
            master_frames=frames,
            payload_burst_kbps=8 * used * FS / active / 1000,
            whole_master_payload_kbps=8 * used * FS / frames / 1000,
            transport_burst_kbps=8 * transport * FS / active / 1000,
            whole_master_transport_kbps=8 * transport * FS / frames / 1000,
            scope="prepared file",
        )
        (out / "master.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def receive(a, cfg):
    with fresh(a.output) as out:
        if a.device == YAMAHA:
            if a.model:
                raise ValueError("The Yamaha music decoder uses FFmpeg")
            data, info = yamaha.receive(a.input, a.edition, cfg["modem"])
            cargo = out / "recovered.ogg"
            cargo.write_bytes(data)
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-xerror",
                    "-i",
                    cargo,
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-ar",
                    str(FS),
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    out / "audio.wav",
                ],
                check=True,
            )
            digest = hashlib.sha256(data).hexdigest()
            size = len(data)
        else:
            digest, size, info = aurex.receive(a.input, out, a.edition, a.model)
        stats = dict(
            device=a.device,
            modem=cfg["modem"],
            edition=a.edition,
            complete=True,
            source_bytes=size,
            source_sha256=digest,
            **info,
        )
        (out / "receive.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for action in ("show", "master", "receive"):
        p = sub.add_parser(action)
        p.add_argument("device", choices=(AUREX, YAMAHA))
        p.add_argument("--mode", choices=tuple(yamaha.MODES), help="Yamaha wire mode")
        if action in ("show", "master"):
            p.add_argument("--bitrate", type=int, help="Yamaha Opus kb/s")
            p.add_argument(
                "--peak", type=float, help="Yamaha whole-edition peak fraction"
            )
        if action != "show":
            p.add_argument("input", type=Path)
            p.add_argument("output", type=Path, help="new directory")
            p.add_argument("--edition", type=int, required=action == "receive")
        if action == "master":
            p.add_argument(
                "--tokens",
                action="store_true",
                help="AUREX input contains pre-encoded 20-book NPZ",
            )
            p.add_argument("--stock", type=Path)
            p.add_argument("--extension", type=Path)
        if action == "receive":
            p.add_argument(
                "--model",
                type=Path,
                help="render received AUREX music with a prepared Cross9 decoder",
            )
    a = parser.parse_args()
    if getattr(a, "edition", None) is not None and not 1 <= a.edition < 2**32:
        parser.error("edition must fit a positive unsigned 32-bit value")
    os.umask(0o077)
    try:
        cfg = profile(
            a.device, a.mode, getattr(a, "bitrate", None), getattr(a, "peak", None)
        )
        result = (
            cfg
            if a.command == "show"
            else master(a, cfg)
            if a.command == "master"
            else receive(a, cfg)
        )
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
