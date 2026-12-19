"""Offline sustained clock, thermal rule, queue trace and watchdog checks."""

import json
import argparse
import hashlib
import os
import struct
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from encodaurex.playback import ClockedSink
from encodaurex.sustained import Schedule, a76_worker, checked
from tools.guard_npu import parse_args
from tools.sustained_monitor import Equilibrium, PHYSICAL, Progress


class SustainedTests(unittest.TestCase):
    def test_equilibrium_three_windows_and_minimum(self):
        detector = Equilibrium()
        reports = []
        for i in range(1201):
            report = detector.add(i / 2, {k: 64 for k in PHYSICAL})
            if report:
                reports.append(report)
        self.assertEqual(len(reports), 20)
        self.assertFalse(any(x['equilibrium'] for x in reports[:-1]))
        self.assertTrue(reports[-1]['equilibrium'])
        self.assertEqual(reports[-1]['trends']['hottest']['slope_c_per_minute'], 0)

    def test_drifting_zone_and_sensor_gap(self):
        detector = Equilibrium()
        last = None
        for i in range(1201):
            values = {k: 63 for k in PHYSICAL}
            values['ddr_thermal_zone'] += i / 2 / 60 * .11
            last = detector.add(i / 2, values) or last
        self.assertFalse(last['equilibrium'])
        self.assertGreater(last['trends']['ddr_thermal_zone']['slope_c_per_minute'], .10)
        with self.assertRaisesRegex(RuntimeError, 'sampling gap'):
            detector.add(604, values)
        with self.assertRaises(RuntimeError):
            Equilibrium().add(0, {'npu_thermal_zone': 60})

    def test_progress_timeout_replay_and_bounds(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'progress.json'
            monitor = Progress(10)
            self.assertIsNone(monitor.read(path, 24.9))
            with self.assertRaisesRegex(RuntimeError, 'watchdog'):
                monitor.read(path, 25)
            path.write_text(json.dumps({'monotonic': 24, 'sequence': 1}))
            self.assertEqual(monitor.read(path, 25)['sequence'], 1)
            with self.assertRaisesRegex(RuntimeError, 'watchdog'):
                monitor.read(path, 39)
            for value in ({'monotonic': 50, 'sequence': 2}, {'monotonic': 30, 'sequence': 0}):
                path.write_text(json.dumps(value))
                with self.assertRaises(RuntimeError):
                    monitor.read(path, 30)

    def test_explicit_sustained_guard_only(self):
        command = ['--output', 'unused', '--', 'unused']
        with self.assertRaises(SystemExit):
            parse_args(['--timeout', '1350', *command])
        args = ['--profile', 'a733-benchmark80', '--require-dram-demand', '--lease-deadline', '9999',
                '--sustained-seconds', '1320', '--timeout', '1350']
        self.assertEqual(parse_args([*args, *command]).timeout, 1350)
        for extra in (['--sustained-seconds', '1321'], ['--lease-deadline', 'nan'], ['--timeout', '1351']):
            with self.assertRaises(SystemExit):
                parse_args([*args, *extra, *command])

    def test_absolute_origin_recovers_lateness(self):
        now = [100.0]
        schedule = Schedule(100, lambda: now[0], lambda seconds: now.__setitem__(0, now[0] + seconds))
        a = schedule.start(0)
        self.assertEqual(a['started_monotonic'], 100)
        now[0] += 1.2
        b = schedule.start(47520)
        self.assertAlmostEqual(b['schedule_debt_seconds'], .21)
        now[0] += .4
        c = schedule.start(95040)
        self.assertAlmostEqual(c['started_monotonic'], 101.98)
        self.assertAlmostEqual(c['nominal_monotonic'], 101.98)

    def test_repeated_slow_tail_and_sleep_overshoot_do_not_accumulate(self):
        now = [100.0]
        schedule = Schedule(100, lambda: now[0], lambda seconds: now.__setitem__(0, now[0] + seconds + .02))
        lateness = []
        for cycle in range(100):
            for block in range(5):
                record = schedule.start(cycle * 190560 + block * 47520)
                lateness.append(record['schedule_debt_seconds'])
                now[0] += .05 if block == 4 else .425
        self.assertLess(max(lateness), .061)
        self.assertAlmostEqual(lateness[1], lateness[-4])
        self.assertEqual(schedule.origin, 100)

    def test_sink_keeps_full_true_enqueue_trace(self):
        records, data = [], []
        sink = ClockedSink(data.append, on_block=records.append)
        enqueues = [sink.put(b'\x00' * 4) for _ in range(70)]
        result = sink.close()
        self.assertEqual(len(records), 70)
        self.assertEqual(len(result['blocks']), 64)
        self.assertEqual([x['enqueued_monotonic'] for x in records], enqueues)
        self.assertEqual([x['sample_offset'] for x in records], list(range(70)))
        self.assertEqual(result['samples'], 70)
        self.assertEqual(sum(len(x) for x in data), 280)

    def test_sink_starvation_distinct_from_scheduler(self):
        records = []
        sink = ClockedSink(lambda data: None, on_block=records.append)
        sink.put(b'\x00' * 480 * 4)
        time.sleep(.04)
        sink.put(b'\x00' * 480 * 4)
        result = sink.close()
        self.assertEqual(result['underruns'], 1)
        self.assertGreater(result['gap_seconds'], .02)
        self.assertEqual(records[1]['enqueued_monotonic'], records[1]['deadline_monotonic'])

    def test_affinity_restoration_and_hash_rejection(self):
        mask = set(range(8))
        def set_mask(pid, value):
            nonlocal mask
            self.assertEqual(pid, 0)
            mask = set(value)
        with patch('encodaurex.sustained.os.sched_getaffinity', side_effect=lambda pid: mask if pid == 0 else set(range(8))), \
                patch('encodaurex.sustained.os.sched_setaffinity', side_effect=set_mask), \
                patch('encodaurex.sustained.Path.read_text', return_value='unused'), \
                patch('encodaurex.sustained.a76_candidates', return_value=[6, 7]):
            with self.assertRaises(ValueError), a76_worker():
                self.assertEqual(mask, {6, 7})
                raise ValueError('worker failure')
        self.assertEqual(mask, set(range(8)))
        with tempfile.TemporaryDirectory() as temporary:
            p = Path(temporary) / 'fixture'
            p.write_bytes(b'wrong')
            with self.assertRaises(ValueError):
                checked(p, '0' * 64, 4)


@unittest.skipUnless(os.environ.get('ENCODAUREX_TEST_ONNX'), 'optional numpy not selected')
class SustainedPlumbingTests(unittest.TestCase):
    def test_one_model_clock_and_reserve_across_fixture_boundaries(self):
        import numpy as np
        from encodaurex.sustained import NETWORK_SHA256, play
        calls = []
        class FakeDecoder:
            output_dfp = 13
            manifest = {'files': {'network.nb': {'sha256': NETWORK_SHA256}}}
            observation = {'test_double': True}
            def __init__(self, *args):
                calls.append('setup')
            def activate(self, *args):
                calls.append('activate')
            def decode(self, segment, books):
                calls.append(segment.tokens)
                return np.zeros((2, segment.tokens * 320), np.float32)
            def close(self):
                calls.append('close')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, reference = root / 'fixture.ecdc', root / 'reference.wav'
            header = json.dumps({'m': 'encodec_48khz', 'al': 190560, 'nc': 4, 'lm': False}).encode()
            source.write_bytes(struct.pack('>4sBI', b'ECDC', 0, len(header)) + header + b''.join(
                struct.pack('>f', .1) + bytes(tokens * 5) for tokens in (150, 150, 150, 150, 2)))
            with wave.open(str(reference), 'wb') as wav:
                wav.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
                wav.writeframes(bytes(190560 * 4))
            args = argparse.Namespace(input=source, reference=reference, output=root / 'output',
                                      input_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                                      reference_sha256=hashlib.sha256(reference.read_bytes()).hexdigest(),
                                      split=root, fallback=root, library=root, candidate=root, seconds=4.5)
            with patch('encodaurex.hybrid.HybridDecoder', FakeDecoder), \
                    patch('encodaurex.hybrid.wait_guard'), \
                    patch.dict(os.environ, {'EA_PROGRESS_FILE': str(root / 'progress.json'),
                                            'EA_STOP_FILE': str(root / 'finish')}):
                result = play(args)
            self.assertEqual(result['cycles'], 2)
            self.assertEqual(calls, ['setup', 'activate', 150, *([150, 150, 150, 150, 2] * 2), 'close'])
            self.assertEqual(result['frames'], 381120)
            self.assertEqual(result['playout']['underruns'], 0)
            self.assertEqual(result['fixed_deadline_misses'], 0)
            self.assertAlmostEqual(result['playout']['start_monotonic'] - result['origin_monotonic'], .99)
            producer = [json.loads(x) for x in (args.output / 'blocks.jsonl').read_text().splitlines()]
            sink = [json.loads(x) for x in (args.output / 'sink.jsonl').read_text().splitlines()]
            self.assertEqual(len(producer), 10)
            self.assertEqual([x['enqueued_monotonic'] for x in producer], [x['enqueued_monotonic'] for x in sink])
            self.assertEqual([x['samples'] for x in producer], [x['samples'] for x in sink])


if __name__ == '__main__':
    unittest.main()
