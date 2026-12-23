"""Optional nonblocking ALSA PCM output through the installed public C API."""

import array
import ctypes as C
import ctypes.util
import errno
import re
import sys
import time
from pathlib import Path

from .modem import ModemError


RW_INTERLEAVED = 3


def connection_evidence(drm=Path('/sys/class/drm'), asound=Path('/proc/asound'),
                        interrupts=Path('/proc/interrupts')):
    result = {'monotonic': time.monotonic(), 'connectors': {}, 'eld': {}, 'irq': {}}
    try:
        for path in sorted(drm.glob('card*-*/status')):
            result['connectors'][path.parent.name] = path.read_text().strip()
        for path in sorted(asound.glob('card*/eld*')):
            fields = {}
            for line in path.read_text().splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] in ('monitor_present', 'eld_valid', 'sad_count'):
                    fields[parts[0]] = int(parts[1])
            result['eld'][str(path.relative_to(asound))] = fields
        for line in interrupts.read_text().splitlines():
            words = line.split()
            if words and any(key in words[-1].lower() for key in ('hdmi', 'i2s', 'snd', 'audio')):
                counts = []
                for value in words[1:]:
                    if not value.isdecimal():
                        break
                    counts.append(int(value))
                result['irq'][words[-1]] = sum(counts)
    except (OSError, ValueError):
        result['incomplete'] = True
    return result


def attenuate(data, gain):
    if not 0 < gain <= .25 or len(data) % 4:
        raise ModemError('invalid quiet stereo output')
    values = array.array('h', data)
    if sys.byteorder != 'little':
        values.byteswap()
    values = array.array('h', (round(value * gain) for value in values))
    if sys.byteorder != 'little':
        values.byteswap()
    return values.tobytes()


class AlsaPcm:
    def __init__(self, device, software_test=False, timeout=2.0):
        if (not isinstance(device, str) or not re.fullmatch(r'hw:[A-Za-z0-9_]+,[0-9]+', device)):
            if device != 'null' or not software_test:
                raise ModemError('ALSA requires an explicit hw PCM or labelled null test')
        if not 0 < timeout <= 5:
            raise ModemError('invalid ALSA timeout')
        name = ctypes.util.find_library('asound')
        if not name:
            raise ModemError('installed libasound is unavailable')
        self.api = C.CDLL(name)
        self.handle = C.c_void_p()
        self.timeout = timeout
        self.proc_status = None
        self.next_status = 0.0
        self.metrics = {'device': device, 'software_test': device == 'null', 'input_format': 'S16_LE',
                        'frames_written': 0, 'write_calls': 0, 'partial_writes': 0,
                        'eagain': 0, 'xruns': 0, 'suspends': 0, 'recoveries': 0,
                        'wait_seconds': 0.0, 'drained': False, 'status': [],
                        'downstream_audibility_verified': False}
        if device != 'null':
            self.metrics['connection_before'] = connection_evidence()
        self._bind()
        try:
            self._check(self.api.snd_pcm_open(C.byref(self.handle), device.encode(), 0, 1), 'open')
            kind = self.api.snd_pcm_type_name(self.api.snd_pcm_type(self.handle)).decode()
            if kind != ('NULL' if device == 'null' else 'HW'):
                raise ModemError('ALSA endpoint is not the selected direct type')
            self.metrics['pcm_type'] = kind
            self.pcm_format, fmt = self._native_format()
            self._check(self.api.snd_pcm_set_params(self.handle, fmt, RW_INTERLEAVED, 2, 48000, 0, 200000), 'parameters')
            self._parameters(fmt)
            self.snapshot()
        except BaseException as error:
            try:
                self.close(abort=True)
            finally:
                error.alsa_metrics = dict(self.metrics)
            raise

    def _bind(self):
        pointer = C.c_void_p
        declarations = {
            'snd_pcm_open': (C.c_int, [C.POINTER(pointer), C.c_char_p, C.c_int, C.c_int]),
            'snd_pcm_set_params': (C.c_int, [pointer, C.c_int, C.c_int, C.c_uint, C.c_uint, C.c_int, C.c_uint]),
            'snd_pcm_format_value': (C.c_int, [C.c_char_p]),
            'snd_pcm_writei': (C.c_long, [pointer, pointer, C.c_ulong]),
            'snd_pcm_wait': (C.c_int, [pointer, C.c_int]),
            'snd_pcm_avail_update': (C.c_long, [pointer]),
            'snd_pcm_delay': (C.c_int, [pointer, C.POINTER(C.c_long)]),
            'snd_pcm_get_params': (C.c_int, [pointer, C.POINTER(C.c_ulong), C.POINTER(C.c_ulong)]),
            'snd_pcm_state': (C.c_int, [pointer]),
            'snd_pcm_state_name': (C.c_char_p, [C.c_int]),
            'snd_pcm_type': (C.c_int, [pointer]),
            'snd_pcm_type_name': (C.c_char_p, [C.c_int]),
            'snd_strerror': (C.c_char_p, [C.c_int]),
        }
        for action in ('prepare', 'resume', 'drain', 'drop', 'close'):
            declarations['snd_pcm_' + action] = (C.c_int, [pointer])
        for kind in ('hw_params', 'info'):
            declarations['snd_pcm_' + kind + '_malloc'] = (C.c_int, [C.POINTER(pointer)])
            declarations['snd_pcm_' + kind + '_free'] = (None, [pointer])
        declarations.update({
            'snd_pcm_hw_params_any': (C.c_int, [pointer, pointer]),
            'snd_pcm_hw_params_set_access': (C.c_int, [pointer, pointer, C.c_int]),
            'snd_pcm_hw_params_set_channels': (C.c_int, [pointer, pointer, C.c_uint]),
            'snd_pcm_hw_params_set_rate': (C.c_int, [pointer, pointer, C.c_uint, C.c_int]),
            'snd_pcm_hw_params_test_format': (C.c_int, [pointer, pointer, C.c_int]),
            'snd_pcm_hw_params_current': (C.c_int, [pointer, pointer]),
            'snd_pcm_hw_params_get_rate': (C.c_int, [pointer, C.POINTER(C.c_uint), C.POINTER(C.c_int)]),
            'snd_pcm_hw_params_get_channels': (C.c_int, [pointer, C.POINTER(C.c_uint)]),
            'snd_pcm_hw_params_get_format': (C.c_int, [pointer, C.POINTER(C.c_int)]),
            'snd_pcm_info': (C.c_int, [pointer, pointer]),
            'snd_pcm_info_get_card': (C.c_int, [pointer]),
            'snd_pcm_info_get_device': (C.c_uint, [pointer]),
            'snd_pcm_info_get_subdevice': (C.c_uint, [pointer]),
        })
        for name, (result, arguments) in declarations.items():
            function = getattr(self.api, name)
            function.restype, function.argtypes = result, arguments

    def _check(self, result, operation):
        if result < 0:
            message = self.api.snd_strerror(result).decode()
            raise ModemError(f'ALSA {operation} failed ({result}) {message}')
        return result

    def _native_format(self):
        params = C.c_void_p()
        self._check(self.api.snd_pcm_hw_params_malloc(C.byref(params)), 'allocate format probe')
        try:
            self._check(self.api.snd_pcm_hw_params_any(self.handle, params), 'probe parameters')
            self._check(self.api.snd_pcm_hw_params_set_access(self.handle, params, RW_INTERLEAVED), 'probe access')
            self._check(self.api.snd_pcm_hw_params_set_channels(self.handle, params, 2), 'probe stereo')
            self._check(self.api.snd_pcm_hw_params_set_rate(self.handle, params, 48000, 0), 'probe rate')
            for name in ('S16_LE', 'S32_LE'):
                fmt = self._check(self.api.snd_pcm_format_value(name.encode()), 'format lookup')
                result = self.api.snd_pcm_hw_params_test_format(self.handle, params, fmt)
                if result != -errno.EINVAL:
                    self._check(result, 'probe ' + name)
                    return name, fmt
            raise ModemError('ALSA device supports neither S16_LE nor S32_LE at 48 kHz stereo')
        finally:
            self.api.snd_pcm_hw_params_free(params)

    def _parameters(self, expected_format):
        params, info = C.c_void_p(), C.c_void_p()
        try:
            self._check(self.api.snd_pcm_hw_params_malloc(C.byref(params)), 'allocate parameters')
            self._check(self.api.snd_pcm_hw_params_current(self.handle, params), 'read parameters')
            rate, channels, fmt, direction = C.c_uint(), C.c_uint(), C.c_int(), C.c_int()
            self._check(self.api.snd_pcm_hw_params_get_rate(params, C.byref(rate), C.byref(direction)), 'rate')
            self._check(self.api.snd_pcm_hw_params_get_channels(params, C.byref(channels)), 'channels')
            self._check(self.api.snd_pcm_hw_params_get_format(params, C.byref(fmt)), 'format')
            if (rate.value, channels.value, fmt.value) != (48000, 2, expected_format) or direction.value:
                raise ModemError(f'ALSA did not negotiate exact 48 kHz stereo {self.pcm_format}')
            buffer, period = C.c_ulong(), C.c_ulong()
            self._check(self.api.snd_pcm_get_params(self.handle, C.byref(buffer), C.byref(period)), 'buffer')
            if not 0 < period.value <= buffer.value <= 48000:
                raise ModemError('ALSA hardware buffer exceeds one second')
            self.metrics['parameters'] = {'rate': rate.value, 'channels': channels.value,
                                          'format': self.pcm_format, 'buffer_frames': buffer.value,
                                          'period_frames': period.value}
            self._check(self.api.snd_pcm_info_malloc(C.byref(info)), 'allocate info')
            self._check(self.api.snd_pcm_info(self.handle, info), 'info')
            card = self.api.snd_pcm_info_get_card(info)
            device = self.api.snd_pcm_info_get_device(info)
            sub = self.api.snd_pcm_info_get_subdevice(info)
            if card >= 0:
                self.proc_status = Path(f'/proc/asound/card{card}/pcm{device}p/sub{sub}/status')
        finally:
            if params:
                self.api.snd_pcm_hw_params_free(params)
            if info:
                self.api.snd_pcm_info_free(info)

    def snapshot(self):
        delay = C.c_long()
        delay_error = self.api.snd_pcm_delay(self.handle, C.byref(delay))
        record = {'monotonic': time.monotonic(), 'written_frames': self.metrics['frames_written'],
                  'state': self.api.snd_pcm_state_name(self.api.snd_pcm_state(self.handle)).decode(),
                  'delay_frames': delay.value if delay_error >= 0 else None,
                  'delay_error': delay_error, 'avail_frames': self.api.snd_pcm_avail_update(self.handle)}
        if self.proc_status is not None:
            try:
                lines = self.proc_status.read_text().splitlines()
                record['kernel'] = {a.strip(): b.strip() for line in lines if ':' in line
                                    for a, b in [line.split(':', 1)]
                                    if a.strip() in ('state', 'hw_ptr', 'appl_ptr', 'delay', 'avail', 'avail_max')}
            except OSError:
                record['kernel_status_unavailable'] = True
        self.metrics['status'].append(record)
        self.metrics['status'] = self.metrics['status'][-128:]
        return record

    def _recover(self, error):
        if error not in (-errno.EPIPE, -errno.ESTRPIPE):
            self._check(error, 'transfer')
            return
        key = 'xruns' if error == -errno.EPIPE else 'suspends'
        self.metrics[key] += 1
        if self.metrics['recoveries'] >= 8:
            raise ModemError('ALSA recovery limit reached')
        self.snapshot()
        self._check(self.api.snd_pcm_prepare(self.handle), 'recover prepare')
        self.metrics['recoveries'] += 1
        self.metrics['previously_queued_frames_may_be_lost'] = True

    def write(self, data):
        if not self.handle or not data or len(data) % 4 or len(data) > 47520 * 4:
            raise ModemError('invalid ALSA stereo block or closed endpoint')
        if self.pcm_format == 'S32_LE':
            wide = bytearray(len(data) * 2)
            wide[2::4] = data[::2]
            wide[3::4] = data[1::2]
            raw = (C.c_char * len(wide)).from_buffer(wide)
            frame_bytes = 8
        else:
            raw = C.create_string_buffer(data)
            frame_bytes = 4
        total_frames = len(data) // 4
        offset = 0
        deadline = time.monotonic() + self.timeout
        while offset < total_frames:
            if time.monotonic() >= deadline:
                raise ModemError('ALSA write timeout')
            frames = total_frames - offset
            count = self.api.snd_pcm_writei(self.handle, C.byref(raw, offset * frame_bytes), frames)
            self.metrics['write_calls'] += 1
            if 0 < count <= frames:
                self.metrics['partial_writes'] += count < frames
                offset += count
                self.metrics['frames_written'] += count
            elif count in (0, -errno.EAGAIN):
                self.metrics['eagain'] += 1
                begin = time.monotonic()
                ready = self.api.snd_pcm_wait(self.handle, 50)
                self.metrics['wait_seconds'] += time.monotonic() - begin
                if ready < 0 and ready != -errno.EINTR:
                    self._recover(ready)
            elif count < 0:
                if count != -errno.EINTR:
                    self._recover(count)
            else:
                raise ModemError('ALSA returned an impossible frame count')
        if time.monotonic() >= self.next_status:
            self.next_status = time.monotonic() + .5
            self.snapshot()

    def close(self, abort=False):
        if not self.handle:
            return self.metrics
        begin = time.monotonic()
        try:
            if not abort:
                self.metrics['drain_before'] = self.snapshot()
                status = self.api.snd_pcm_drain(self.handle)
                self.metrics['drain_returncode'] = status
                self.metrics['drain_progress'] = []
                if status not in (0, -errno.EAGAIN):
                    if status == -errno.EPIPE:
                        self.metrics['xruns'] += 1
                    self._check(status, 'drain')
                while True:
                    record = self.snapshot()
                    self.metrics['drain_progress'].append(record)
                    state = record['state']
                    if state == 'SETUP':
                        if record['delay_frames'] not in (None, 0):
                            raise ModemError('ALSA drain ended with pending frames')
                        self.metrics['drain_terminal'] = record
                        self.metrics['drained'] = True
                        break
                    if state != 'DRAINING':
                        if state == 'XRUN':
                            self.metrics['xruns'] += 1
                        if state == 'SUSPENDED':
                            self.metrics['suspends'] += 1
                        raise ModemError(f'ALSA drain entered {state}')
                    if time.monotonic() - begin > self.timeout:
                        raise ModemError('ALSA drain timeout')
                    time.sleep(.01)
            return self.metrics
        finally:
            self.metrics['drain_seconds'] = time.monotonic() - begin
            if not self.metrics.get('drained', False):
                self.metrics['drop_returncode'] = self.api.snd_pcm_drop(self.handle)
            code = self.api.snd_pcm_close(self.handle)
            self.handle = C.c_void_p()
            self.metrics['closed'] = code == 0
            self.metrics['close_returncode'] = code
            if not self.metrics.get('software_test', True):
                self.metrics['connection_after'] = connection_evidence()
            self._check(code, 'close')
