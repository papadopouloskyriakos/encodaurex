"""Bounded sample-clocked file sink with explicit starvation accounting."""

import collections
import math
import threading
import time

from .modem import ModemError, SAMPLE_RATE


def audio_verdict(playout, misses=0, alsa=None):
    reasons = []
    if misses:
        reasons.append('fixed playback deadlines missed')
    if playout.get('underruns'):
        reasons.append('software queue starvation')
    if alsa and (alsa.get('xruns') or alsa.get('suspends')):
        reasons.append('ALSA XRUN or suspend')
    if alsa and (not alsa.get('drained') or not alsa.get('closed')):
        return {'status': 'FAILED', 'reasons': reasons + ['ALSA drain or close incomplete']}
    return {'status': 'DEGRADED' if reasons else 'COMPLETE', 'reasons': reasons}


class ClockedSink:
    """Consume stereo s16le at 48 kHz without opening an audio device.

    Playback starts at the requested reserve or first availability. Two
    more blocks can wait in RAM. The caller
    blocks when that queue is full. Starvation extends wall time and never
    removes samples or conceals a gap. File output is not physical listening.
    """

    def __init__(self, write, capacity: int = 2, start_at=None, on_block=None):
        if type(capacity) is not int or not 1 <= capacity <= 4:
            raise ModemError("invalid playback queue capacity")
        if start_at is not None and (not math.isfinite(start_at) or start_at > time.monotonic() + 10):
            raise ModemError("invalid playback start time")
        self.write = write
        self.capacity = capacity
        self.start_at = start_at
        self.on_block = on_block
        self.queue = collections.deque()
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.finished = self.aborted = False
        self.error = None
        self.metrics = {"sink": "sample-clocked local file", "underruns": 0,
                        "gap_seconds": 0.0, "samples": 0, "queue_peak_blocks": 0,
                        "scheduler_late_seconds": 0.0, "blocks": []}
        self.thread = threading.Thread(target=self._consume, daemon=True)
        self.thread.start()

    def put(self, data: bytes):
        if not data or len(data) % 4 or len(data) > 47520 * 4:
            raise ModemError("invalid stereo playback block")
        with self.condition:
            while (len(self.queue) >= self.capacity and self.error is None
                   and not self.finished and not self.aborted):
                self.condition.wait()
            if self.error is not None:
                raise ModemError("playback sink failed") from self.error
            if self.finished or self.aborted:
                raise ModemError("playback sink is closed")
            enqueued = time.monotonic()
            self.queue.append((data, enqueued))
            self.metrics["queue_peak_blocks"] = max(self.metrics["queue_peak_blocks"], len(self.queue))
            self.condition.notify_all()
            return enqueued

    def _consume(self):
        deadline = None
        try:
            while True:
                with self.condition:
                    while not self.queue and not self.finished and not self.aborted:
                        self.condition.wait()
                    if self.aborted or not self.queue:
                        break
                    data, enqueued = self.queue.popleft()
                    self.condition.notify_all()
                now = time.monotonic()
                if deadline is None:
                    deadline = max(enqueued, self.start_at or enqueued)
                    self.metrics["start_monotonic"] = deadline
                    self.metrics["first_available_monotonic"] = enqueued
                elif enqueued > deadline:
                    self.metrics["underruns"] += 1
                    self.metrics["gap_seconds"] += enqueued - deadline
                    deadline = enqueued
                record = {"enqueued_monotonic": enqueued,
                          "deadline_monotonic": deadline, "dequeued_monotonic": now,
                          "samples": len(data) // 4, "sample_offset": self.metrics["samples"],
                          "underruns": self.metrics["underruns"],
                          "gap_seconds": self.metrics["gap_seconds"]}
                self.metrics["blocks"].append(record)
                self.metrics["blocks"] = self.metrics["blocks"][-64:]
                block_late = 0.0
                for offset in range(0, len(data), 480 * 4):
                    if self.aborted:
                        return
                    chunk = data[offset:offset + 480 * 4]
                    delay = deadline - time.monotonic()
                    if delay > 0 and self.stop.wait(delay):
                        return
                    block_late = max(block_late, time.monotonic() - deadline)
                    self.metrics["scheduler_late_seconds"] = max(
                        self.metrics["scheduler_late_seconds"], block_late)
                    self.write(chunk)
                    frames = len(chunk) // 4
                    self.metrics["samples"] += frames
                    deadline += frames / SAMPLE_RATE
                if self.on_block is not None:
                    self.on_block(dict(record, completed_monotonic=time.monotonic(),
                                       scheduler_late_seconds=block_late))
            if deadline is not None and not self.aborted:
                self.stop.wait(max(0.0, deadline - time.monotonic()))
            self.metrics["end_monotonic"] = time.monotonic()
        except BaseException as error:
            with self.condition:
                self.error = error
                self.condition.notify_all()

    def close(self, abort=False):
        with self.condition:
            self.finished = True
            self.aborted = abort
            if abort:
                self.stop.set()
            self.condition.notify_all()
        reserve = max(0.0, (self.start_at or 0) - time.monotonic())
        self.thread.join(timeout=5 + reserve)
        if self.thread.is_alive():
            raise ModemError("playback sink did not stop")
        if self.error is not None:
            raise ModemError("playback sink failed") from self.error
        return dict(self.metrics)
