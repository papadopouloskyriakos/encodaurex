"""Music Assistant v1 line-input bridge for a Yamaha KX-10."""

import asyncio
import hmac
import ipaddress
import json
import logging
import math
import os
import signal
import subprocess
import sys
from array import array
from contextlib import suppress
from pathlib import Path
from time import monotonic

from aiohttp import web

from hardware import GUARD, STREAM_FRAMES, Board, Busy, GuardLock

RATE = 48000
CHANNELS = 2
LEVEL_FRAMES = 4800
KEYS = {"play": "FE0100FF", "stop": "FE01C03F", "rewind": "FE01807F", "fast-forward": "FE0140BF"}
LOG = logging.getLogger("tape-bridge")


class Detector:
    def __init__(self, threshold, on, off):
        if not -120 <= threshold <= 0 or not all(math.isfinite(x) and x > 0 for x in (on, off)):
            raise ValueError("invalid threshold or detection interval")
        self.threshold = threshold
        self.on_frames = math.ceil(on * RATE)
        self.off_frames = math.ceil(off * RATE)
        self.reset()

    def reset(self):
        self.frames = 0
        self.present = False

    def observe(self, pcm):
        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        power = sum(a * a for a in samples) / (len(samples) * 32768**2)
        level = 10 * math.log10(max(power, 1e-12))
        crossed = level < self.threshold if self.present else level > self.threshold
        self.frames = self.frames + len(samples) // CHANNELS if crossed else 0
        if self.frames >= (self.off_frames if self.present else self.on_frames):
            self.present = not self.present
            self.frames = 0
        return round(level, 1), self.present


def pcm16(raw):
    pcm = bytearray(len(raw) // 2)
    pcm[::2] = raw[2::4]
    pcm[1::2] = raw[3::4]
    return bytes(pcm)


class StreamGain:
    def __init__(self, db):
        if not 0 <= db <= 24:
            raise ValueError("stream gain must be between 0 and 24 dB")
        self.table = None
        if db:
            factor = 10 ** (db / 20)
            self.table = array(
                "h", (max(-32768, min(32767, round(x * factor))) for x in range(-32768, 32768))
            )

    def apply(self, pcm):
        if self.table is None:
            return pcm
        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        output = array("h", (self.table[x + 32768] for x in samples))
        if sys.byteorder != "little":
            output.byteswap()
        return output.tobytes()


class Subscribers:
    def __init__(self, size):
        self.size = size
        self.clients = set()

    def subscribe(self):
        queue = asyncio.Queue(self.size)
        self.clients.add(queue)
        return queue

    def close(self, queue):
        self.clients.discard(queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def send(self, value):
        for queue in tuple(self.clients):
            if queue.full():
                self.close(queue)
            else:
                queue.put_nowait(value)

    def close_all(self):
        for queue in tuple(self.clients):
            self.close(queue)


class Bridge:
    def __init__(self, lock, board, sender, detector, gain_db=0):
        self.lock = lock
        self.board = board
        self.sender = str(sender)
        self.detector = detector
        self.gain = StreamGain(gain_db)
        self.state = {
            "audio_present": False,
            "level_dbfs": -120.0,
            "transport": "unknown",
            "busy": True,
            "sample_rate": RATE,
            "channels": CHANNELS,
        }
        self.events = Subscribers(64)
        # Each HTTP listener can fall up to 800 ms behind capture.
        self.audio = Subscribers(RATE * 800 // 1000 // STREAM_FRAMES)
        self.stopping = asyncio.Event()
        self.press_task = None
        self.task = None
        self.last_fault = None

    def publish(self, **changes):
        if any(self.state[k] != v for k, v in changes.items()):
            self.state.update(changes)
            self.events.send(self.state.copy())

    def unavailable(self):
        self.detector.reset()
        self.publish(busy=True, audio_present=False, level_dbfs=-120.0)
        self.audio.close_all()

    def refresh(self):
        if not self.lock.owned:
            self.unavailable()

    async def send_key(self, key):
        try:
            p = await asyncio.create_subprocess_exec(
                self.sender,
                "nec",
                KEYS[key],
                stdout=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL,
            )
            try:
                stdout, _ = await asyncio.wait_for(p.communicate(), 6)
            except TimeoutError:
                if p.returncode is None:
                    p.kill()
                await p.wait()
                return False
            sent = (
                p.returncode == 0
                and stdout.strip()
                == ("Controller acknowledged one press. nec-" + KEYS[key].lower()).encode()
            )
            if sent:
                self.publish(transport=key)
            return sent
        except OSError:
            LOG.exception("StickS3 invocation failed")
            return False

    async def press(self, key):
        if key not in KEYS:
            raise web.HTTPNotFound()
        self.refresh()
        if self.state["busy"] or self.press_task and not self.press_task.done():
            raise web.HTTPConflict()
        self.press_task = asyncio.create_task(self.send_key(key))
        # A lost HTTP client cannot cancel a serial PRESS already in flight.
        return web.json_response({"sent": await asyncio.shield(self.press_task)}, status=202)

    async def receive(self):
        session = self.board.session()
        await asyncio.to_thread(session.__enter__)
        try:
            if self.stopping.is_set() or not self.lock.owned:
                return
            p = await asyncio.create_subprocess_exec(
                *self.board.command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE
            )
            check = None
            try:
                next_check = 0
                level_window = bytearray()
                while self.lock.owned and not self.stopping.is_set():
                    raw = await asyncio.wait_for(
                        p.stdout.readexactly(STREAM_FRAMES * CHANNELS * 4), 2
                    )
                    if check is not None and check.done():
                        await check
                        check = None
                    if check is None and monotonic() >= next_check:
                        check = asyncio.create_task(asyncio.to_thread(self.board.check, p.pid))
                        next_check = monotonic() + 1
                        if self.state["busy"]:
                            await check
                    if self.stopping.is_set() or not self.lock.owned:
                        break
                    pcm = pcm16(raw)
                    # Send each 20 ms packet promptly and keep the 100 ms RMS window.
                    level_window.extend(pcm)
                    if len(level_window) == LEVEL_FRAMES * CHANNELS * 2:
                        level, present = self.detector.observe(level_window)
                        self.publish(busy=False, audio_present=present, level_dbfs=level)
                        level_window.clear()
                    if self.audio.clients:
                        self.audio.send(self.gain.apply(pcm))
                    self.last_fault = None
            finally:
                self.unavailable()
                try:
                    if p.returncode is None:
                        with suppress(ProcessLookupError):
                            p.terminate()
                    try:
                        await asyncio.wait_for(p.communicate(), 2)
                    except TimeoutError:
                        with suppress(ProcessLookupError):
                            p.kill()
                        await p.communicate()
                finally:
                    if check is not None:
                        await check
        finally:
            await asyncio.to_thread(session.__exit__, None, None, None)

    async def supervise(self):
        while not self.stopping.is_set():
            try:
                self.lock.acquire()
                await self.receive()
            except (
                Busy,
                OSError,
                ValueError,
                RuntimeError,
                asyncio.IncompleteReadError,
                TimeoutError,
                subprocess.SubprocessError,
            ) as exc:
                fault = str(exc) or type(exc).__name__
                if fault != self.last_fault:
                    LOG.info("Input unavailable: %s", fault)
                    self.last_fault = fault
            finally:
                self.unavailable()
                if self.press_task:
                    await asyncio.shield(self.press_task)
                self.lock.close()
            with suppress(TimeoutError):
                await asyncio.wait_for(self.stopping.wait(), 0.75)

    async def start(self, app):
        asyncio.get_running_loop().add_signal_handler(signal.SIGIO, self.refresh)
        self.task = asyncio.create_task(self.supervise())

    async def shutdown(self, app):
        self.stopping.set()
        self.unavailable()
        self.events.close_all()
        await self.task
        asyncio.get_running_loop().remove_signal_handler(signal.SIGIO)


async def transmit(response, payload):
    # Bound writers independently of the capture worker and the other listeners.
    await asyncio.wait_for(response.write(payload), 2)


def application(bridge, token, ping=10):
    if not token or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError("missing or invalid bridge token")
    expected = ("Bearer " + token).encode()

    @web.middleware
    async def authorize(request, handler):
        values = request.headers.getall("Authorization", [])
        if len(values) != 1 or not hmac.compare_digest(values[0].encode(), expected):
            raise web.HTTPUnauthorized(headers={"WWW-Authenticate": "Bearer"})
        bridge.refresh()
        return await handler(request)

    async def state(request):
        return web.json_response(bridge.state)

    async def events(request):
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"}
        )
        queue = bridge.events.subscribe()
        queue.put_nowait(bridge.state.copy())
        deadline = asyncio.get_running_loop().time() + ping
        try:
            await response.prepare(request)
            while True:
                now = asyncio.get_running_loop().time()
                if now >= deadline:
                    await transmit(response, b": ping\n\n")
                    deadline = now + ping
                try:
                    item = await asyncio.wait_for(queue.get(), max(0, deadline - now))
                except TimeoutError:
                    continue
                if item is None:
                    break
                await transmit(
                    response, b"data: " + json.dumps(item, allow_nan=False).encode() + b"\n\n"
                )
        except (ConnectionError, TimeoutError):
            response.force_close()
        finally:
            bridge.events.clients.discard(queue)
        return response

    async def stream(request):
        if bridge.state["busy"]:
            raise web.HTTPServiceUnavailable()
        response = web.StreamResponse(
            headers={"Content-Type": "application/octet-stream", "Cache-Control": "no-store"}
        )
        queue = bridge.audio.subscribe()
        try:
            await response.prepare(request)
            while (chunk := await queue.get()) is not None:
                await transmit(response, chunk)
        except (ConnectionError, TimeoutError):
            response.force_close()
        finally:
            bridge.audio.clients.discard(queue)
        return response

    async def press(request):
        key = request.match_info["key"]
        if key not in KEYS:
            raise web.HTTPNotFound()
        if request.can_read_body:
            raise web.HTTPBadRequest(text="This command takes no body")
        return await bridge.press(key)

    app = web.Application(middlewares=[authorize])
    app.router.add_get("/v1/state", state, allow_head=False)
    app.router.add_get("/v1/events", events, allow_head=False)
    app.router.add_get("/v1/stream", stream, allow_head=False)
    app.router.add_post("/v1/transport/{key}", press)
    app.on_startup.append(bridge.start)
    app.on_shutdown.append(bridge.shutdown)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    addr = ipaddress.IPv4Address(os.environ["BENCH_LAN_IP"])
    if (
        addr.is_unspecified
        or addr.is_loopback
        or addr.is_multicast
        or addr.is_reserved
        or addr not in ipaddress.IPv4Network(os.environ["BENCH_LAN_CIDR"], strict=False)
    ):
        raise SystemExit("a specific Cubie LAN address is required")
    lock = GuardLock(GUARD)
    detector = Detector(
        *(
            float(os.environ.get("BRIDGE_" + key, default))
            for key, default in (("THRESHOLD_DBFS", -45), ("ON_SECONDS", 3), ("OFF_SECONDS", 20))
        )
    )
    service = Bridge(
        lock, Board(lock), Path(__file__).resolve().parents[1] / "sticks3-ir", detector,
        gain_db=float(os.environ.get("BRIDGE_STREAM_GAIN_DB", 0)),
    )
    secret = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "token").read_text().strip()
    web.run_app(
        application(service, secret), host=str(addr), port=8474, access_log=None, shutdown_timeout=4
    )
