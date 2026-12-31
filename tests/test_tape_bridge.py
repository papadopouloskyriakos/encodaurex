"""Exercise the HTTP bridge with a paced PCM file and the production sender on a PTY."""

import asyncio
import fcntl
import importlib.util
import json
import os
import pty
import signal
import struct
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

try:
    if importlib.util.find_spec("serial") is None:
        raise ImportError("pyserial unavailable")
    from aiohttp.test_utils import TestClient, TestServer
except ImportError as exc:
    raise unittest.SkipTest("tape bridge tests need aiohttp and pyserial") from exc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/tape-bridge"))
from bridge import CHANNELS, LEVEL_FRAMES, RATE, Bridge, Detector, StreamGain, application, pcm16

from hardware import STREAM_FRAMES, GuardLock


class FileInput:
    def __init__(self, path):
        self.pcm = path / "input.s32"
        self.command = (
            sys.executable,
            "-uc",
            (
                "import pathlib, sys, time\n"
                "p = pathlib.Path(sys.argv[1])\n"
                "while True:\n"
                " sys.stdout.buffer.write(p.read_bytes())\n"
                " time.sleep(0.02)"
            ),
            str(self.pcm),
        )
        self.sessions = self.restores = 0
        self.pid = None
        self.level(0, 0)

    def level(self, left, right):
        temp = self.pcm.with_suffix(".new")
        temp.write_bytes(struct.pack("<ii", left << 16, right << 16) * STREAM_FRAMES)
        temp.replace(self.pcm)

    @contextmanager
    def session(self):
        self.sessions += 1
        try:
            yield
        finally:
            self.restores += 1

    def check(self, pid):
        self.pid = pid


class StickPTY:
    def __init__(self):
        self.master, self.slave = pty.openpty()
        self.port = os.ttyname(self.slave)
        self.frames = []
        self.lines = []
        self.buffer = b""
        self.mode = "ack"
        self.received = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        self.loop.add_reader(self.master, self.read)

    def read(self):
        self.buffer += os.read(self.master, 4096)
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            self.lines.append(line)
            prefix, action, fields = line.split(b" ", 2)
            if prefix == b"EA1" and action == b"KX10-CHECK":
                self.offer = fields + b" " + b"a" * 24
                reply = b"EA1 KX10-READY " + self.offer
                if self.mode == "wrong-ready":
                    reply = b"EA1 REFUSED"
            elif action == b"PRESS" and fields == self.offer:
                self.frames.append(fields.split()[1].decode())
                self.received.set()
                if self.mode == "hold":
                    continue
                reply = b"EA1 ACK " + fields if self.mode == "ack" else b"EA1 REFUSED"
            else:
                reply = b"EA1 REFUSED"
            os.write(self.master, reply + b"\n")

    def acknowledge(self):
        os.write(self.master, b"EA1 ACK " + self.offer + b"\n")

    def close(self):
        self.loop.remove_reader(self.master)
        os.close(self.master)
        os.close(self.slave)


class TestLevels(unittest.TestCase):
    def test_gain_is_unity_by_default_and_saturates_on_both_rails(self):
        samples = struct.pack("<6h", -20000, 20000, 0, -100, 100, -1)
        self.assertEqual(StreamGain(0).apply(samples), samples)
        self.assertEqual(
            StreamGain(18).apply(samples), struct.pack("<6h", -32768, 32767, 0, -794, 794, -8)
        )
        for value in (-1, 25, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                StreamGain(value)

    def test_full_scale_and_channel_order(self):
        raw = struct.pack("<iiii", 0x7FFFFFFF, -0x80000000, 0xFFFF, -1)
        self.assertEqual(pcm16(raw), struct.pack("<hhhh", 32767, -32768, 0, -1))

    def test_hysteresis_uses_consecutive_stereo_frames(self):
        detector = Detector(-45, 3, 20)
        loud = struct.pack("<hh", 0, 16384) * LEVEL_FRAMES
        quiet = bytes(4 * LEVEL_FRAMES)
        for _ in range(29):
            self.assertFalse(detector.observe(loud)[1])
        self.assertEqual(detector.observe(quiet), (-120, False))
        for _ in range(29):
            self.assertFalse(detector.observe(loud)[1])
        self.assertEqual(detector.observe(loud), (-9.0, True))
        for _ in range(199):
            self.assertTrue(detector.observe(quiet)[1])
        self.assertTrue(detector.observe(loud)[1])
        for _ in range(199):
            self.assertTrue(detector.observe(quiet)[1])
        self.assertFalse(detector.observe(quiet)[1])


class TestBridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.stick = StickPTY()
        self.addCleanup(self.stick.close)
        self.enterContext(patch.dict(os.environ, STICKS3_PORT=self.stick.port))
        self.file = FileInput(self.dir)
        self.bridge = Bridge(
            GuardLock(self.dir), self.file, ROOT / "tools/sticks3-ir", Detector(-45, 0.3, 0.4)
        )
        self.client = TestClient(TestServer(application(self.bridge, "test-token", ping=0.15)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer test-token"}
        await self.wait_state(busy=False)

    async def wait_state(self, **expected):
        async with asyncio.timeout(6):
            while True:
                async with self.client.get("/v1/state", headers=self.headers) as response:
                    self.assertEqual(response.status, 200)
                    state = await response.json()
                if all(state[k] == v for k, v in expected.items()):
                    return state
                await asyncio.sleep(0.015)

    async def press(self, key):
        async with self.client.post("/v1/transport/" + key, headers=self.headers) as response:
            return response.status, await response.json() if response.status == 202 else None

    async def test_bearer_on_all_routes_and_closed_key_list(self):
        for path in (
            "/v1/state",
            "/v1/stream",
            "/v1/events",
            "/v1/transport/play",
            "/v1/transport/record",
            "/elsewhere",
        ):
            method = self.client.post if "/transport/" in path else self.client.get
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "test-token"}):
                async with method(path, headers=headers) as response:
                    self.assertEqual(response.status, 401)
        for key in (
            "record",
            "record-mute",
            "rec-pause",
            "PLAY",
            "power",
            "eject",
            "nec-fe01e01f",
            "raw",
            "play/record",
            "play%0arecord",
        ):
            self.assertEqual(await self.press(key), (404, None), key)
        async with self.client.get("/v1/transport/play", headers=self.headers) as response:
            self.assertEqual(response.status, 405)
        async with self.client.post(
            "/v1/transport/play", data="record", headers=self.headers
        ) as response:
            self.assertEqual(response.status, 400)
        self.assertEqual(self.stick.lines, [])

    async def test_four_keys_emit_one_frame_each(self):
        for key in ("play", "stop", "rewind", "fast-forward"):
            self.assertEqual(await self.press(key), (202, {"sent": True}))
            await self.wait_state(transport=key)
        self.assertEqual(
            self.stick.frames, ["nec-fe0100ff", "nec-fe01c03f", "nec-fe01807f", "nec-fe0140bf"]
        )
        self.assertEqual(len(self.stick.lines), 8)

    async def test_inflight_and_uncertain_ack(self):
        self.stick.mode = "hold"
        press = asyncio.create_task(self.press("rewind"))
        await asyncio.wait_for(self.stick.received.wait(), 2)
        self.assertEqual(await self.press("play"), (409, None))
        self.stick.acknowledge()
        self.assertEqual(await press, (202, {"sent": True}))
        self.stick.mode = "wrong-ready"
        self.assertEqual(await self.press("play"), (202, {"sent": False}))
        self.stick.mode = "wrong-ack"
        self.assertEqual(await self.press("stop"), (202, {"sent": False}))
        self.assertEqual(self.stick.frames, ["nec-fe01807f", "nec-fe01c03f"])
        await self.wait_state(transport="rewind")

    async def test_events_and_shared_stream_continue_while_stopped(self):
        async with self.client.get("/v1/events", headers=self.headers) as events:
            self.assertEqual(events.content_type, "text/event-stream")
            first = await asyncio.wait_for(events.content.readline(), 1)
            self.assertEqual(
                json.loads(first.removeprefix(b"data: ")),
                {
                    "audio_present": False,
                    "level_dbfs": -120.0,
                    "transport": "unknown",
                    "busy": False,
                    "sample_rate": RATE,
                    "channels": CHANNELS,
                },
            )
            self.assertIn(b": ping\n", await asyncio.wait_for(events.content.readuntil(b": ping\n"), 1))
            self.assertEqual(await self.press("stop"), (202, {"sent": True}))
            async with (
                self.client.get("/v1/stream", headers=self.headers) as a,
                self.client.get("/v1/stream", headers=self.headers) as b,
            ):
                for response in (a, b):
                    self.assertEqual(response.status, 200)
                    # Music Assistant inserts silence after 100 ms without a packet.
                    packet = bytearray()
                    async with asyncio.timeout(2):
                        while True:
                            chunk, boundary = await response.content.readchunk()
                            packet.extend(chunk)
                            if boundary:
                                break
                            self.assertTrue(chunk, "EOF before the first complete HTTP chunk")
                    self.assertEqual(packet, bytes(RATE * CHANNELS * 2 // 50))
                self.file.level(-8192, 16384)
                async with asyncio.timeout(2):
                    while True:
                        line = await events.content.readline()
                        if line.startswith(b"data: ") and json.loads(line[6:])["audio_present"]:
                            self.assertEqual(json.loads(line[6:])["transport"], "stop")
                            break
                    for response in (a, b):
                        block = bytes(4 * STREAM_FRAMES)
                        while not any(block):
                            block = await response.content.readexactly(4 * STREAM_FRAMES)
                        self.assertEqual(block, struct.pack("<hh", -8192, 16384) * STREAM_FRAMES)
                self.file.level(0, 0)
                await self.wait_state(audio_present=False, transport="stop")
        self.assertEqual(self.file.sessions, 1)
        self.assertEqual(self.stick.frames, ["nec-fe01c03f"])

    async def test_stream_gain_leaves_input_detection_at_raw_level(self):
        self.bridge.gain = StreamGain(18)
        self.file.level(64, -64)
        state = await self.wait_state(level_dbfs=-54.2, audio_present=False)
        async with self.client.get("/v1/stream", headers=self.headers) as response:
            packet = await response.content.readexactly(4 * STREAM_FRAMES)
        self.assertEqual(packet, struct.pack("<hh", 508, -508) * STREAM_FRAMES)
        self.assertEqual(state["transport"], "unknown")
        self.assertEqual(self.stick.frames, [])

    async def test_foreground_first_open_yields_and_restores(self):
        async with self.client.get("/v1/stream", headers=self.headers) as stream:
            await stream.content.readexactly(4)

            # Existing bench jobs use a blocking open followed by a single nonblocking flock.
            def foreground():
                fd = os.open(self.dir / "lock", os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BaseException:
                    os.close(fd)
                    raise
                return fd

            fd = await asyncio.wait_for(asyncio.to_thread(foreground), 4)
            try:
                self.assertEqual(self.file.restores, 1)
                await self.wait_state(busy=True, audio_present=False)
                await asyncio.wait_for(stream.read(), 2)
                async with self.client.get("/v1/stream", headers=self.headers) as refused:
                    self.assertEqual(refused.status, 503)
                for key in ("play", "stop", "rewind", "fast-forward"):
                    self.assertEqual(await self.press(key), (409, None))
                self.assertEqual(await self.press("record"), (404, None))
                await asyncio.sleep(0.8)
                self.assertTrue((await self.wait_state(busy=True))["busy"])
            finally:
                os.close(fd)
        await self.wait_state(busy=False)
        self.assertEqual(self.file.sessions, 2)
        self.assertEqual(self.stick.lines, [])

    async def test_capture_failure_recovers_without_transport(self):
        os.kill(self.file.pid, signal.SIGKILL)
        await self.wait_state(busy=True)
        await self.wait_state(busy=False)
        self.assertEqual(self.file.sessions, 2)
        self.assertEqual(self.file.restores, 1)
        self.assertEqual(self.stick.lines, [])


if __name__ == "__main__":
    unittest.main()
