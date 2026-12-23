"""Actual null-plugin checks and deterministic PCM transfer fault injection."""

import ctypes as C
import ctypes.util
import errno
import struct
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from encodaurex.alsa import AlsaPcm, attenuate, connection_evidence
from encodaurex.modem import ModemError
from encodaurex.playback import ClockedSink


class AlsaTests(unittest.TestCase):
    def test_connection_evidence_excludes_monitor_identifiers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            connector = root / 'drm/card0-HDMI-A-1'
            connector.mkdir(parents=True)
            (connector / 'status').write_text('disconnected\n')
            card = root / 'asound/card0'
            card.mkdir(parents=True)
            (card / 'eld#0.0').write_text('monitor_present 0\neld_valid 0\nmonitor_name private\nsad_count 0\n')
            (root / 'interrupts').write_text(' 33: 4 5 GIC hdmi\n 34: 999 GIC unrelated\n')
            result = connection_evidence(root / 'drm', root / 'asound', root / 'interrupts')
            self.assertEqual(result['irq'], {'hdmi': 9})
            self.assertEqual(result['connectors'], {'card0-HDMI-A-1': 'disconnected'})
            self.assertEqual(result['eld']['card0/eld#0.0'], {'monitor_present': 0, 'eld_valid': 0, 'sad_count': 0})

    def test_explicit_device_and_quiet_level(self):
        for name in ('default', 'plughw:0,0', 'null', 'hw:0,0;anything'):
            with self.assertRaises(ModemError):
                AlsaPcm(name)
        self.assertEqual(attenuate(b'\x00\x40\x00\xc0', .25), b'\x00\x10\x00\xf0')
        for gain in (0, 1, float('nan')):
            with self.assertRaises(ModemError):
                attenuate(bytes(4), gain)

    @unittest.skipUnless(ctypes.util.find_library('asound'), 'installed ALSA library')
    def test_actual_null_plugin_with_clocked_stream_and_drain(self):
        device = AlsaPcm('null', software_test=True)
        sink = ClockedSink(device.write)
        try:
            sink.put(bytes(range(256)) * 30)
            sink.put(bytes(480 * 4))
            playout = sink.close()
            result = device.close()
            self.assertEqual(result['frames_written'], playout['samples'])
            self.assertEqual(result['parameters']['rate'], 48000)
            self.assertEqual(result['parameters']['channels'], 2)
            self.assertEqual(result['parameters']['format'], 'S16_LE')
            self.assertEqual(result['pcm_type'], 'NULL')
            self.assertTrue(result['drained'])
            self.assertTrue(result['closed'])
            self.assertEqual(result['xruns'], 0)
            self.assertFalse(result['downstream_audibility_verified'])
        finally:
            device.close(abort=True)

    def fake(self, returns, pcm_format='S16_LE'):
        value = AlsaPcm.__new__(AlsaPcm)
        value.pcm_format = pcm_format
        value.handle = C.c_void_p(1)
        value.timeout = .1
        value.next_status = float('inf')
        value.metrics = {'frames_written': 0, 'write_calls': 0, 'partial_writes': 0, 'eagain': 0,
                         'xruns': 0, 'suspends': 0, 'recoveries': 0, 'wait_seconds': 0.0}
        value.api = Mock()
        value.api.snd_pcm_prepare.return_value = 0
        value.api.snd_pcm_wait.return_value = 1
        value.api.snd_strerror.return_value = b'fixture error'
        value.snapshot = Mock(return_value={'state': 'DRAINING', 'delay_frames': 32})
        received = bytearray()
        sequence = iter(returns)
        def write(handle, data, frames):
            result = next(sequence)
            if result > 0:
                received.extend(C.string_at(data, result * (8 if pcm_format == 'S32_LE' else 4)))
            return result
        value.api.snd_pcm_writei.side_effect = write
        return value, received

    def test_native_format_preference_and_probe_errors(self):
        for results, expected in [([0], 'S16_LE'), ([-errno.EINVAL, 0], 'S32_LE'),
                                  ([-errno.EBUSY], 'probe S16_LE failed'),
                                  ([-errno.EINVAL, -errno.EIO], 'probe S32_LE failed'),
                                  ([-errno.EINVAL, -errno.EINVAL], 'neither')]:
            with self.subTest(results=results):
                pcm, unused = self.fake([])
                api = pcm.api
                for action in ('malloc', 'any', 'set_access', 'set_channels', 'set_rate'):
                    getattr(api, 'snd_pcm_hw_params_' + action).return_value = 0
                api.snd_pcm_format_value.side_effect = {b'S16_LE': 2, b'S32_LE': 10}.__getitem__
                api.snd_pcm_hw_params_test_format.side_effect = results
                if expected in ('S16_LE', 'S32_LE'):
                    self.assertEqual(pcm._native_format(), (expected, 2 if expected == 'S16_LE' else 10))
                else:
                    with self.assertRaisesRegex(ModemError, expected):
                        pcm._native_format()
                self.assertEqual(api.snd_pcm_hw_params_test_format.call_count, len(results))
                api.snd_pcm_hw_params_free.assert_called_once()

    def test_native_s32_partial_writes_preserve_signed_stereo_levels(self):
        samples = (-32768, 32767, -1, 1, 0, -256, 0x1234, -0x1234)
        pcm, received = self.fake([1, -errno.EINTR, -errno.EAGAIN, 2, 1], 'S32_LE')
        pcm.write(struct.pack('<8h', *samples))
        self.assertEqual(received, struct.pack('<8i', *(sample << 16 for sample in samples)))
        self.assertEqual(pcm.metrics['frames_written'], 4)
        self.assertEqual(pcm.metrics['partial_writes'], 2)
        for rejected in (b'', bytes(2), bytes(47521 * 4)):
            with self.assertRaises(ModemError):
                pcm.write(rejected)

    def test_partials_retry_same_bytes_and_report_xrun(self):
        pcm, received = self.fake([-errno.EAGAIN, 1, -errno.EPIPE, 2, 1])
        data = bytes(range(16))
        pcm.write(data)
        self.assertEqual(received, data)
        self.assertEqual(pcm.metrics['frames_written'], 4)
        self.assertEqual(pcm.metrics['partial_writes'], 2)
        self.assertEqual(pcm.metrics['xruns'], 1)
        self.assertEqual(pcm.metrics['recoveries'], 1)
        self.assertTrue(pcm.metrics['previously_queued_frames_may_be_lost'])

    def test_busy_and_failed_transfers_are_not_retried(self):
        pcm, unused = self.fake([-errno.EBUSY])
        with self.assertRaisesRegex(ModemError, '-16'):
            pcm.write(bytes(4))
        self.assertEqual(pcm.metrics['write_calls'], 1)
        self.assertEqual(pcm.metrics['recoveries'], 0)

    def test_stalled_write_and_drain_are_bounded(self):
        pcm, unused = self.fake([])
        pcm.timeout = .01
        pcm.api.snd_pcm_writei.side_effect = lambda *args: -errno.EAGAIN
        start = time.monotonic()
        with self.assertRaisesRegex(ModemError, 'timeout'):
            pcm.write(bytes(4))
        self.assertLess(time.monotonic() - start, .3)
        pcm.api.snd_pcm_drain.return_value = -errno.EAGAIN
        pcm.api.snd_pcm_close.return_value = 0
        with self.assertRaisesRegex(ModemError, 'drain timeout'):
            pcm.close()
        self.assertTrue(pcm.metrics['closed'])
        self.assertFalse(pcm.handle)

    def test_failed_close_remains_an_error(self):
        pcm, unused = self.fake([])
        pcm.api.snd_pcm_close.return_value = -errno.EIO
        with self.assertRaisesRegex(ModemError, 'close failed'):
            pcm.close(abort=True)
        self.assertFalse(pcm.metrics['closed'])
        self.assertEqual(pcm.metrics['close_returncode'], -errno.EIO)
        self.assertFalse(pcm.handle)

    def test_nonblocking_drain_is_requested_once_then_observed(self):
        pcm, unused = self.fake([])
        pcm.api.snd_pcm_drain.return_value = -errno.EAGAIN
        pcm.api.snd_pcm_close.return_value = 0
        pcm.snapshot.side_effect = [
            {'state': 'RUNNING', 'delay_frames': 32},
            {'state': 'DRAINING', 'delay_frames': 16},
            {'state': 'SETUP', 'delay_frames': 0},
        ]
        result = pcm.close()
        self.assertTrue(result['drained'])
        self.assertTrue(result['closed'])
        self.assertEqual(result['drain_terminal']['state'], 'SETUP')
        pcm.api.snd_pcm_drain.assert_called_once()
        pcm.api.snd_pcm_drop.assert_not_called()

    def test_drain_rejects_bad_terminal_states_and_pending_frames(self):
        for state, delay in [('XRUN', 0), ('SUSPENDED', 0), ('DISCONNECTED', 0),
                             ('RUNNING', 16), ('SETUP', 16)]:
            with self.subTest(state=state):
                pcm, unused = self.fake([])
                pcm.api.snd_pcm_drain.return_value = -errno.EAGAIN
                pcm.api.snd_pcm_close.return_value = 0
                pcm.snapshot.return_value = {'state': state, 'delay_frames': delay}
                with self.assertRaises(ModemError):
                    pcm.close()
                self.assertFalse(pcm.metrics.get('drained', False))
                self.assertTrue(pcm.metrics['closed'])
                pcm.api.snd_pcm_drop.assert_called_once()


if __name__ == '__main__':
    unittest.main()
