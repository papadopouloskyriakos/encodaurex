"""Offline profile boundaries, normal input and lease lifetime checks."""

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from encodaurex.live import inspect_input
from tools.frequency_lease import parse_args as lease_args
from tools.guard_npu import finish_reason, lease_identity, parse_args as guard_args
from tools.playback_profile import completion_verdict, load_config, original_ceiling, verify_restored, worker_command
from encodaurex.playback import audio_verdict
from encodaurex.sustained import finished


class ProfileTests(unittest.TestCase):
    def test_passive_teardown_waits_for_actual_ceiling(self):
        for restored_at in (132, 182):
            with self.subTest(restored_at=restored_at):
                elapsed = [0]

                def wait(seconds):
                    elapsed[0] += seconds

                def read(path):
                    if path.name == 'cpuinfo_max_freq' or elapsed[0] >= restored_at:
                        return '2002000'
                    return '416000'

                with patch('tools.playback_profile.time.monotonic', lambda: elapsed[0]), \
                        patch('tools.playback_profile.time.sleep', wait), \
                        patch('pathlib.Path.read_text', read):
                    if restored_at == 132:
                        self.assertEqual(original_ceiling(180)[-1], [132, 2002000])
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'not observed') as caught:
                            original_ceiling(180)
                        self.assertEqual(caught.exception.observations[-1], [180, 416000])

    def test_incomplete_cpu_readback_keeps_other_cleanup_evidence(self):
        before = {'fixture': 'protections'}
        monitor = Mock()
        monitor.protections.return_value = before
        error = RuntimeError('effective ceiling still lowered')
        error.observations = [[0, 416000], [120, 416000]]
        result, errors = {'state': 'COMPLETE', 'rollback_verified': True}, []
        with patch('tools.playback_profile.original_ceiling', side_effect=error), \
                patch('pathlib.Path.read_text', return_value='performance\n'):
            verify_restored(monitor, before, result, errors)
        self.assertTrue(result['protections_unchanged'])
        self.assertTrue(result['dram_restored'])
        self.assertFalse(result['original_max_readback_verified'])
        self.assertEqual(result['final_max_observations'], error.observations)
        self.assertEqual(errors, ['final CPU verification RuntimeError'])
        self.assertEqual(result['state'], 'FAILED')
        self.assertEqual(result['playback_state'], 'COMPLETE')
        self.assertTrue(result['rollback_verified'])

    def test_observed_late_block_replay_and_fixed_buffer_option(self):
        from encodaurex.trace import replay
        arrivals = [(0.488285894, 47520), (1.493562027, 47520),
                    (3.471715334, 47520), (3.991607350, 47520), (4.031262558, 480)]
        original = replay(arrivals)
        self.assertEqual(original['status'], 'DEGRADED')
        self.assertEqual(original['fixed_deadline_misses'], 2)
        self.assertEqual(original['playout']['underruns'], 1)
        self.assertAlmostEqual(original['playout']['gap_seconds'], .501715334, places=8)
        buffered = replay(arrivals, True)
        self.assertEqual(buffered['status'], 'COMPLETE')
        self.assertEqual(buffered['startup_reserve_seconds'], 1.98)
        self.assertEqual(buffered['queue_capacity'], 3)
        self.assertEqual(buffered['playout']['gap_seconds'], 0)
        self.assertLessEqual(buffered['queue_peak_blocks'], 3)
        for records, switch in ((arrivals, 1.98), ([], False), ([(float('nan'), 1)], False),
                                ([(1, 47521)], False), ([(1, 1), (.5, 1)], False)):
            with self.assertRaises(ValueError):
                replay(records, switch)

    def test_audio_degradation_is_separate_from_guard_completion(self):
        summary = {'playout': {'underruns': 1}, 'fixed_deadline_misses': 2}
        self.assertEqual(completion_verdict({'state': 'COMPLETE'}, summary), 'DEGRADED')
        self.assertEqual(audio_verdict(summary['playout'], 2)['status'], 'DEGRADED')
        summary.update(status='DEGRADED', end_monotonic=10)
        self.assertEqual(completion_verdict({'state': 'FAILED', 'returncode': 2}, summary), 'DEGRADED')
        with self.assertRaises(RuntimeError):
            completion_verdict({'state': 'STOPPED', 'returncode': 2}, summary)
        for state in ({'xruns': 1, 'drained': True, 'closed': True},
                      {'suspends': 1, 'drained': True, 'closed': True}):
            self.assertEqual(audio_verdict({}, alsa=state)['status'], 'DEGRADED')
        for state in ({'drained': False, 'closed': True}, {'drained': True, 'closed': False}):
            self.assertEqual(audio_verdict({}, alsa=state)['status'], 'FAILED')
            with self.assertRaises(RuntimeError):
                completion_verdict({'state': 'COMPLETE'}, dict(summary, alsa=state))

    def test_explicit_thirty_minute_bounds_preserve_defaults(self):
        self.assertEqual(lease_args(['--cap-khz', '1014000']).seconds, 1800)
        with self.assertRaises(SystemExit):
            lease_args(['--cap-khz', '1014000', '--seconds', '2700'])
        self.assertEqual(lease_args(['--cap-khz', '1014000', '--seconds', '2700',
                                     '--profile', 'playback30']).seconds, 2700)
        for cap, seconds in [('780000', '2700'), ('1014000', '2701'), ('1014000', '2699')]:
            with self.assertRaises(SystemExit):
                lease_args(['--cap-khz', cap, '--seconds', seconds, '--profile', 'playback30'])
        base = ['--profile', 'a733-benchmark80', '--require-dram-demand', '--max-a76-khz', '1014000',
                '--lease-pid', str(os.getpid()), '--lease-deadline', '9999', '--timeout', '1830',
                '--output', 'unused']
        self.assertTrue(guard_args(base + ['--validation30', '--', 'unused']).validation30)
        self.assertEqual(guard_args(base + ['--playback-seconds', '1800', '--', 'unused']).playback_seconds, 1800)
        for extra in (['--playback-seconds', '1801'], ['--validation30', '--screen-seconds', '90'],
                      ['--validation30', '--timeout', '1831'], ['--validation30', '--max-a76-khz', '780000']):
            with self.assertRaises(SystemExit):
                guard_args(base + extra + ['--', 'unused'])

    def test_equilibrium_does_not_end_continuous_validation(self):
        report = {'equilibrium': True}
        self.assertEqual(finish_reason(600, 1320, report), 'equilibrium')
        self.assertIsNone(finish_reason(600, 1800, report, True))
        self.assertIsNone(finish_reason(1799.99, 1800, report, True))
        self.assertEqual(finish_reason(1800, 1800, report, True), 'active ceiling')
        self.assertFalse(finished(1800, 1799 * 48000, 1801, True, True))
        self.assertTrue(finished(1800, 1800 * 48000, 1801, True, True))
        self.assertTrue(finished(600, 599 * 48000, 600, False))

    def test_lease_identity_disappears_when_owner_exits(self):
        child = subprocess.Popen([sys.executable, '-I', '-B', '-c', 'import time;time.sleep(10)'])
        try:
            identity = lease_identity(child.pid)
            self.assertEqual(lease_identity(child.pid), identity)
        finally:
            child.terminate()
            child.wait(timeout=3)
        with self.assertRaises(OSError):
            lease_identity(child.pid)

    def test_normal_file_configuration_without_pcm_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'music.ecdc'
            header = json.dumps({'m': 'encodec_48khz', 'al': 320, 'nc': 4, 'lm': False}).encode()
            source.write_bytes(struct.pack('>4sBI', b'ECDC', 0, len(header)) + header
                               + struct.pack('>f', .1) + bytes(5))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            self.assertEqual(inspect_input(source, digest, 1800), (320, 4))
            config = {'mode': 'playback', 'input': str(source), 'input_sha256': digest,
                      **{k: str(root) for k in ('split', 'fallback', 'library', 'candidate')}}
            path = root / 'profile.json'
            path.write_text(json.dumps(config))
            loaded = load_config(path)
            self.assertEqual(loaded['seconds'], 1800)
            self.assertIn('encodaurex.live', worker_command(loaded, root))
            path.write_text(json.dumps(dict(config, engine='native')))
            command = worker_command(load_config(path), root)
            self.assertEqual(Path(command[0]).name, 'encodaurex-play')
            self.assertEqual(command[1:], [str(root / 'native.json'), str(root / 'evidence')])
            self.assertNotIn('--reference', worker_command(loaded, root))
            self.assertNotIn('--buffered', worker_command(loaded, root))
            path.write_text(json.dumps(dict(config, buffered=True)))
            self.assertIn('--buffered', worker_command(load_config(path), root))
            path.write_text(json.dumps(config))
            with patch('tools.playback_profile.run', side_effect=AssertionError('board contact')):
                from tools.playback_profile import main
                main([str(path), '--output', str(root / 'unused'), '--dry-run'])
            for change in ({'seconds': 1801}, {'mode': 'validation30'}, {'gain': 1},
                           {'alsa_device': 'default'}, {'alsa_device': 'null'},
                           {'buffered': 1}, {'buffered': 1.98}, {'startup_reserve_seconds': 2},
                           {'software_alsa_test': 'yes'}, {'input_sha256': 'wrong'},
                           {'engine': 'automatic'}):
                path.write_text(json.dumps(dict(config, **change)))
                with self.assertRaises(ValueError):
                    load_config(path)
            with self.assertRaises(ValueError):
                inspect_input(source, 'wrong', 1800)
            source.write_bytes(source.read_bytes()[:-1])
            with self.assertRaises(ValueError):
                inspect_input(source, hashlib.sha256(source.read_bytes()).hexdigest(), 1800)

    def test_isolated_public_controller_help(self):
        reply = subprocess.run([sys.executable, '-I', '-B', 'tools/playback_profile.py', '--help'],
                               capture_output=True, text=True, timeout=5)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn('--dry-run', reply.stdout)

    def test_degraded_playback_has_nonzero_cli_status(self):
        from encodaurex.live import main
        with patch('encodaurex.live.play', return_value={'status': 'DEGRADED', 'alsa': {'xruns': 1}}):
            with self.assertRaises(SystemExit) as caught:
                main(['--backend', 'cpu', '--input', 'unused', '--input-sha256', 'unused',
                      '--fallback', 'unused', '--output', 'unused'])
        self.assertEqual(caught.exception.code, 2)


@unittest.skipUnless(os.environ.get('ENCODAUREX_TEST_ONNX'), 'optional verified CPU model')
class NormalPlaybackTests(unittest.TestCase):
    def test_real_model_null_output_matches_file_without_reference_hash(self):
        self.check_mode(False)

    def test_buffered_real_model_null_matches_file(self):
        self.check_mode(True)

    def check_mode(self, buffered):
        import argparse
        import wave
        from encodaurex.live import play
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'normal.ecdc'
            count = 48001
            header = json.dumps({'m': 'encodec_48khz', 'al': count, 'nc': 4, 'lm': False}).encode()
            source.write_bytes(struct.pack('>4sBI', b'ECDC', 0, len(header)) + header
                               + b''.join(struct.pack('>f', .01) + bytes(tokens * 5) for tokens in (150, 2)))
            options = dict(input=source, input_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                           fallback=Path(os.environ['ENCODAUREX_TEST_ONNX']), seconds=2, backend='cpu',
                           alsa_device='null', software_alsa_test=True, gain=.1, capture_wav=False,
                           buffered=buffered)
            null = play(argparse.Namespace(**options, output=root / 'null'))
            self.assertFalse((root / 'null/playback.wav').exists())
            self.assertEqual(null['alsa']['frames_written'], count)
            self.assertEqual(null['status'], 'COMPLETE')
            self.assertTrue(null['alsa']['drained'])
            self.assertEqual(null['startup_reserve_seconds'], 1.98 if buffered else .99)
            self.assertEqual(null['queue_capacity'], 3 if buffered else 2)
            self.assertAlmostEqual(null['playout']['start_monotonic']-null['origin_monotonic'],
                                   1.98 if buffered else .99)
            records = [json.loads(x) for x in (root / 'null/blocks.jsonl').read_text().splitlines()]
            self.assertGreaterEqual(records[1]['previous_log_seconds'], 0)
            self.assertGreaterEqual(records[1]['previous_heartbeat_seconds'], 0)
            options['alsa_device'] = None
            saved = play(argparse.Namespace(**options, output=root / 'file'))
            with wave.open(str(root / 'file/playback.wav')) as wav:
                self.assertEqual(wav.getnframes(), count)
                self.assertEqual(hashlib.sha256(wav.readframes(count)).hexdigest(), null['stream_pcm_sha256'])
            self.assertEqual(saved['stream_pcm_sha256'], null['stream_pcm_sha256'])
            with self.assertRaises(FileExistsError):
                play(argparse.Namespace(**options, output=root / 'file'))


if __name__ == '__main__':
    unittest.main()
