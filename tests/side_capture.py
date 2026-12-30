"""Physical-free Cross9 acquisition. Exercise real guarded entry, mirror and terminal proof."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "tools/side-capture"
BOARD = KIT / "board"
ED = 350420
os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
sys.path.insert(0, str(KIT))
from monitor import Peer, seal


def dump(path, obj):
    path.write_text(json.dumps(obj))


def audio_fixture(root):
    """Build only two synthetic protected ENDs using the public packet and modem format."""
    import numpy as np
    from scipy import signal
    from controls import FS, N
    import codec
    import physical as p
    import radio

    start = FS//4
    length = 11520 + 96000
    distance = length + 3840
    samples = np.zeros((start+distance+length+12*FS, 2), dtype="<i4")
    contents = bytearray()
    source = hashlib.sha256(b"file/null chapter").hexdigest()
    events = []
    for index in range(19):
        pos = start + (index-17)*distance
        terminal = index >= 17
        group = 60000+index
        event = dict(event=index, role="END" if terminal else "PRIMARY", control_gid=group,
                     slot_zero_based=0, visit=int(index==18), profile=0, first_gid=0, groups=0, tag_frame=pos)
        events.append(event)
        header = b"EAWIDE01" + radio.descriptor(ED, event, source)[8:] + b"EACG0901"
        body = header.ljust(368, b"\0")
        contents.extend(body * 17)
        if not terminal:
            continue
        frames = np.rint(radio.tag()*32767).astype("<i4") * 65536
        samples[pos:pos+len(frames)] = frames[:, None]
        def head(row):
            return struct.pack(">BIHB", 0x11, ED, group, row)
        first = np.stack([np.frombuffer(body+p.crc(head(k)+body), np.uint8) for k in range(17)])
        packets = []
        for row, word in enumerate(p.dot(p.control_generator(), first)):
            block = head(row)+bytes(word)
            packets.append(block+p.crc(block))
        bursts = []
        for idx, bits in enumerate(codec.layout(codec.encode(packets))):
            modem = radio.modems(0)[idx != 0]
            s = modem.fixed.copy()
            s[modem.data] = p.symbols(np.packbits(bits), 4)
            x = np.zeros((modem.ns, 2), dtype=complex)
            x[::modem.sps] = s
            y = signal.fftconvolve(x, modem.taps[:, None], mode="same", axes=0)
            t = np.arange(modem.ns)[:,None]/FS
            y = (y*np.exp(2j*np.pi*modem.fc*t)).real * np.sqrt(2*modem.sps)
            bursts.append(y + np.sqrt(.2)*np.cos(2*np.pi*1000*t))
        waveform = np.vstack(bursts)
        samples[pos+11520:pos+length] = np.rint(waveform*(.1*32767/p.rms(waveform))).astype("<i4")*65536
    controls = root / "kit"
    controls.mkdir()
    (controls/"control-source.bin").write_bytes(contents)
    dump(controls/"manifest.json", dict(edition=ED, events=events, source_sha256=source))
    dump(controls/"master-receipt.json", dict(edition=ED, control_source_sha256=hashlib.sha256(contents).hexdigest()))
    assert len(contents) == len(events)*N
    src = root / "input.s32"
    samples.tofile(src)
    return src, controls, start+distance+length


def wait_for(path, child, seconds=12):
    until = time.monotonic()+seconds
    while not path.is_file():
        if time.monotonic()>until or child.poll() is not None:
            raise AssertionError(f"missing {path.name}; process={child.poll()}")
        time.sleep(.05)


def test_run(root, worker, src, kit, fault):
    run = root / ("fault" if fault else "clean")
    out = run.with_name(run.name + "-mirror")
    env = dict(os.environ, ENCODAUREX_FIXTURE_WORKER=str(worker))
    cmd = [BOARD, "fixture", run, str(ED), src, "xrun" if fault else "normal"]
    monitor = [sys.executable, KIT/"monitor.py", BOARD, run, str(ED), kit, out]
    with subprocess.Popen(cmd, env=env) as board:
        try:
            wait_for(run/"edition", board)
            with subprocess.Popen(monitor) as host:
                try:
                    if not fault:
                        wait_for(out/"armed.json", host)
                        witness = json.loads((out/"armed.json").read_text())
                        assert witness["mirror"][1]["bytes"] > witness["mirror"][0]["bytes"] > 44
                        assert subprocess.run([BOARD, "playing", run, str(ED+1)]).returncode != 0
                        subprocess.run([BOARD, "playing", run, str(ED)], check=True)
                        assert subprocess.run([BOARD, "playing", run, str(ED)]).returncode != 0
                        assert subprocess.run([BOARD, "tail", run, str(ED), "10", "11", "300010"]).returncode != 0
                        assert subprocess.run([BOARD, "tail", run, str(ED), "9", "10", "112320000"]).returncode != 0
                    assert host.wait(timeout=35) == (3 if fault else 0)
                finally:
                    if host.poll() is None:
                        host.kill()
        finally:
            if board.poll() is None and not (run/"closure").exists():
                subprocess.run([BOARD, "abort", run, str(ED)])
        assert board.wait(timeout=8) == (3 if fault else 0)
    receipt = json.loads((out/"receipt.json").read_text())
    assert receipt["same_unrepaired_mirror"] and receipt["complete"] == (not fault)
    assert receipt["epipe_observed"] == fault
    assert receipt["board"]["fixture"] == "1"
    assert not (run/"stopped").exists()
    assert subprocess.run(cmd, env=env).returncode != 0
    assert subprocess.run(monitor).returncode != 0
    with wave.open(str(out/"capture.wav")) as w:
        frames = w.getnframes()
        assert 0 < frames == receipt["frames"]
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2,4,48000)
        with src.open("rb") as fp:
            assert w.readframes(frames) == fp.read(8*frames)
    assert (out/"capture.wav").read_bytes() == (run/"capture.wav").read_bytes()
    if fault:
        assert not (run/"protected-tail").exists()
        assert receipt["protected_tail"] is None
    else:
        assert receipt["protected_tail"]["end_control_gids"] == [60017,60018]
        assert int(receipt["worker"]["xruns"]) == 0
        assert receipt["frames"] >= receipt["protected_tail"]["end_frames"][1] + 300000
    # Tampering with one mirrored PCM bit prevents publication of the WAV.
    raw = out/"mirror.part"
    with raw.open("r+b") as f:
        f.seek(49)
        v = f.read(1)[0]
        f.seek(49)
        f.write(bytes([v ^ 1]))
    broken = out/"broken"
    broken.mkdir()
    try:
        seal(raw, broken, (out/"board-inventory.txt").read_text())
    except ValueError:
        assert not (broken/"capture.wav").exists()
    else:
        raise AssertionError("bad mirror accepted")


if __name__ == "__main__":
    worker = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory)
        src, kit, end = audio_fixture(out)
        test_run(out, worker, src, kit, False)
        test_run(out, worker, src, kit, True)
