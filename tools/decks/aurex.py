"""Five-layer stereo source packing and the AUREX Cross9 recording waveform."""

from contextlib import ExitStack
import subprocess
import hashlib
import json
import math
import secrets
import struct
import sys
import wave

import numpy as np
from wire import CROSS9, FS, GROUP, clock, cross9_group, cross_outer, p, packets, radio
from chirp_prior import WIDE, reference
from plan import GUARD, PREFIX

sys.path.insert(0, str(CROSS9))
from prepare_player import EXT_SHA, STOCK_SHA, sha
from music import FRAME, STRIDE, GROUPS, Programme, Decoder

ROW_BODY = p.SIZE - 2


def encode_pcm(path, stock, extension):
    import torch
    from encodec import EncodecModel

    if sha(stock) != STOCK_SHA or sha(extension) != EXT_SHA:
        raise ValueError("Five-layer encoder weights did not match the qualified model")
    with wave.open(str(path), "rb") as reader:
        samples = reader.getnframes()
        if (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) != (
            2,
            2,
            FS,
        ):
            raise ValueError("Supply 48 kHz stereo signed PCM16")
        if not 1 <= samples <= FS * 1800:
            raise ValueError("Programme exceeds a C60 side or is empty")
        torch.set_num_threads(1)
        model = EncodecModel.encodec_model_48khz(pretrained=False).eval()
        model.load_state_dict(torch.load(stock, map_location="cpu", weights_only=True))
        model.set_target_bandwidth(24.0)
        books = torch.from_numpy(np.load(extension, allow_pickle=False))
        codes, scales = [], []
        with torch.inference_mode():
            for at in range(0, samples, STRIDE):
                reader.setpos(at)
                count = min(samples - at, FRAME)
                raw = reader.readframes(count)
                if len(raw) != count * 4:
                    raise ValueError("Incomplete source PCM")
                pcm = np.frombuffer(raw, "<i2").reshape(-1, 2).T.astype("f4") / 32768
                # Match the upstream frame normalization and use its 16 stock books.
                seen = []
                hook = model.encoder.register_forward_hook(
                    lambda module, args, out, seen=seen: seen.append(out)
                )
                try:
                    prefix, scale = model._encode_frame(torch.from_numpy(pcm)[None])
                finally:
                    hook.remove()
                residual = (seen[0] - model.quantizer.decode(prefix.transpose(0, 1)))[
                    0
                ].T
                indices = [prefix[0].T]
                for book in books:
                    idx = (2 * residual @ book.T - book.square().sum(1)).argmax(1)
                    residual = residual - book[idx]
                    indices.append(idx[:, None])
                codes.append(torch.cat(indices, 1).numpy().astype("u2"))
                scales.append(scale.item())
    return np.concatenate(codes), np.array(scales, "f4"), samples


def payload(codes, scales, samples, edition):
    if not 1 <= samples <= FS * 1800:
        raise ValueError("Invalid programme length")
    steps = [
        (min(samples - at, FRAME) + 319) // 320 for at in range(0, samples, STRIDE)
    ]
    if (
        codes.dtype.kind not in "iu"
        or codes.shape != (sum(steps), 20)
        or codes.min() < 0
        or codes.max() > 1023
        or scales.shape != (len(steps),)
        or scales.dtype != np.float32
        or not np.all(np.isfinite(scales) & (scales > 0))
    ):
        raise ValueError(
            "Expected 20 ten-bit codebooks and one positive scale per segment"
        )
    meta = json.dumps(
        dict(
            sample_rate=FS,
            channels=2,
            hop=320,
            segment=FRAME,
            stride=STRIDE,
            samples=samples,
            edition=edition,
            stock_weights_sha256=STOCK_SHA,
            extension_sha256=EXT_SHA,
        ),
        separators=(",", ":"),
    ).encode()
    body = bytearray(
        struct.pack(">8sIIQ", b"EAMOZ501", edition, len(meta), samples) + meta
    )
    at = 0
    for n, scale in zip(steps, scales, strict=True):
        body.extend(struct.pack(">f", scale))
        for lane in range(0, 20, 4):
            a, b, c, d = codes[at : at + n, lane : lane + 4].astype("u2").T
            body.extend(
                np.column_stack(
                    (
                        a >> 2,
                        (a << 6) | (b >> 4),
                        (b << 4) | (c >> 6),
                        (c << 2) | (d >> 8),
                        d,
                    )
                )
                .astype("u1")
                .tobytes()
            )
        at += n
    groups = math.ceil(len(body) / (ROW_BODY * p.K))
    if groups > GROUPS:
        raise ValueError("Five-layer programme exceeds the AUREX allocation")
    used = len(body)
    body.extend(secrets.token_bytes(groups * p.K * ROW_BODY - used))
    rows = np.frombuffer(body, "u1").reshape(-1, ROW_BODY)
    indices = np.arange(len(rows), dtype=">u2").view("u1").reshape(-1, 2)
    return np.column_stack((indices, rows)).tobytes(), used


def render(write, source, edition):
    digest = hashlib.sha256(source).hexdigest()
    groups = len(source) // GROUP
    counts = [min(70, groups - i) for i in range(0, groups, 70)]
    schedule = [("START", 0, 0), ("START", 1, counts[0])]
    schedule += [("PRIMARY", i, n) for i, n in enumerate(counts[1:])]
    schedule += [("END", 0, 0), ("END", 1, 0)]
    wide = reference(WIDE)
    pilot = 0.045 * clock(len(wide), 1000)[:, 0]
    a, b, c = np.mean(wide**2), np.mean(wide * pilot), np.mean(pilot**2) - 0.01
    probe = (wide * ((np.sqrt(b * b - a * c) - b) / a) + pilot)[:, None]
    guard = 0.045 * clock(576, 1000)
    ramp = np.linspace(0, np.pi / 2, len(guard))[:, None]
    pos = write(np.zeros((5 * FS, 1)))
    gid = 0
    for i, (role, visit, count) in enumerate(schedule):
        header = dict(
            event=i,
            role=role,
            visit=visit,
            slot_zero_based=pos // (60 * FS),
            profile=6 if count else 0,
            first_gid=gid,
            groups=count,
        )
        prefix = (
            b"EAWIDE01"
            + radio.descriptor(edition, header, digest)[8:]
            + cross_outer.CONTROL_EXTENSION
        )
        body = b"".join(
            prefix + secrets.token_bytes(p.SIZE - len(prefix)) for _ in range(p.K)
        )
        tag = radio.tag()
        pos += write(tag[:, None]) + write(np.zeros((PREFIX - len(tag), 1)))
        pos += write(cross9_group(0, packets(body, edition, 60000 + i, 1, 0x11)))
        if count:
            pos += write(np.zeros((GUARD, 1)))
        for offset in range(0, count, cross_outer.DEPTH):
            depth = min(cross_outer.DEPTH, count - offset)
            block = packets(
                source[gid * GROUP : (gid + depth) * GROUP], edition, gid, depth, 0x59
            )
            for j in range(depth):
                pos += write(guard * np.sin(ramp) ** 2 if offset + j == 0 else guard)
                pos += write(probe) + write(guard)
                pos += write(cross9_group(6, block[j * p.N : (j + 1) * p.N]))
                gid += 1
        if count:
            pos += write(guard * np.cos(ramp) ** 2)
        pos += write(np.zeros((round(0.08 * FS), 1)))
    pos += write(np.zeros((6 * FS, 1)))
    if pos > 1800 * FS:
        raise ValueError("Master with protected controls and tail exceeds 30 minutes")
    return groups * radio.PS[6]["group_frames"], pos


def receive(path, out, edition, model):
    run = out / "groups"
    with (out / "receiver.log").open("w") as log:
        subprocess.run(
            [
                sys.executable,
                CROSS9 / "stream.py",
                path,
                run,
                "--edition",
                str(edition),
            ],
            check=True,
            stdout=log,
        )
    prog = Programme(edition)
    decoder = Decoder(model, 2) if model else None
    events = [json.loads(s) for s in (run / "events.jsonl").read_text().splitlines()]
    frame_count = 0

    with ExitStack() as stack:
        if decoder:
            wav = stack.enter_context(wave.open(str(out / "audio.wav"), "wb"))
            wav.setparams((2, 2, FS, 0, "NONE", ""))
        for e in events:
            if "first_row" in e:
                for _, steps, use, segment in prog.feed(e, run.resolve()):
                    if segment is None:
                        raise ValueError("Programme has a missing segment")
                    if decoder:
                        first_steps = (min(prog.samples, FS) + 319) // 320
                        wav.writeframesraw(
                            decoder.render(segment, steps, use, first_steps)
                        )
                    frame_count += use
    final = events[-1]
    digest = prog.source_digest.hexdigest()
    size = prog.source_bytes
    if (
        final.get("end") is not True
        or final.get("complete") is not True
        or final["sha256"] != digest
        or final["ordered_available_bytes"] != size
        or not frame_count
        or frame_count != prog.samples
    ):
        raise ValueError("Protected recording or music programme is incomplete")
    return digest, size, {
        "transport_source_bytes": size,
        "programme_bytes": prog.cursor,
        "programme_frames": frame_count,
    }
