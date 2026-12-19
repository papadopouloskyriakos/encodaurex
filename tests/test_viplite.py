"""Exercise the binding contract without loading a vendor library or device."""

import argparse
import ctypes as C
import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from encodaurex.modem import ModemError
from encodaurex.viplite import BufferParams, Network, Profile, TARGET, check_nbg, checked_bytes

SPEC = importlib.util.spec_from_file_location("npu_guard", Path(__file__).parents[1] / "tools/guard_npu.py")
GUARD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARD)


class FakeLibrary:
    def __init__(self):
        self.memory = []
        self.calls = []
        self.bad_shape = False
        self.failed_run = False

    def vip_get_version(self):
        return 0x20003

    def vip_query_hardware(self, prop, size, value):
        value._obj.value = [TARGET, 1, 1][prop]
        return 0

    def vip_create_network(self, data, size, kind, output):
        output._obj.value = 1
        return 0

    def vip_query_network(self, handle, prop, output):
        if prop == 7:
            output._obj.inference_time = 10
            output._obj.total_cycle = 100
        else:
            output._obj.value = 1
        return 0

    def vip_query_input(self, handle, index, prop, output):
        if prop == 2:
            output[:4] = [5 if self.bad_shape else 4, 1, 1, 1]
        else:
            C.cast(output, C.POINTER(C.c_uint32))[0] = {0: 0, 1: 4, 3: 0}[prop]
        return 0

    vip_query_output = vip_query_input

    def vip_create_buffer(self, params, size, output):
        self.memory.append(C.create_string_buffer(16))
        output._obj.value = len(self.memory)
        return 0

    def vip_map_buffer(self, handle):
        return C.addressof(self.memory[handle.value - 1])

    def vip_get_buffer_size(self, handle):
        return 16

    def vip_run_network(self, handle):
        if self.failed_run:
            return -1
        values = struct.unpack("<4f", self.memory[0].raw)
        C.memmove(self.memory[1], struct.pack("<4f", *(max(0, v) for v in values)), 16)
        return 0

    def __getattr__(self, name):
        def call(*args):
            self.calls.append(name)
            return 0
        return call


class VIPTests(unittest.TestCase):
    def test_explicit_int16_output_checks_fractional_bits(self):
        class Fixed(FakeLibrary):
            fraction = 13
            def vip_query_input(self, handle, index, prop, output):
                if prop == 3:
                    C.cast(output, C.POINTER(C.c_uint32))[0] = 1
                    return 0
                return super().vip_query_input(handle, index, prop, output)
            def vip_query_output(self, handle, index, prop, output):
                if prop in (0, 3, 4):
                    C.cast(output, C.POINTER(C.c_int32))[0] = {0: 1, 3: 5, 4: self.fraction}[prop]
                    return 0
                return super().vip_query_input(handle, index, prop, output)
            def vip_create_buffer(self, params, size, output):
                if self.memory:
                    self.output_fraction = params._obj.quant_data.fixed_point_pos
                return super().vip_create_buffer(params, size, output)
            def vip_run_network(self, handle):
                C.memmove(self.memory[1], struct.pack("<4h", -32768, -1, 0, 32767), 8)
                return 0
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "fixed.nb"
            data = b"VPMN" + struct.pack("<II", 0x20000, TARGET)
            path.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            for fraction in (13, 12):
                fake = Fixed()
                fake.fraction = fraction
                with patch("encodaurex.viplite.load_library", return_value=fake):
                    if fraction == 12:
                        with self.assertRaisesRegex(ModemError, "fixed-point"):
                            Network(root, path, digest, (4, 1, 1, 1), (4, 1, 1, 1), output_dfp=13)
                    else:
                        with Network(root, path, digest, (4, 1, 1, 1), (4, 1, 1, 1), output_dfp=13) as net:
                            self.assertEqual(net.run(bytes(8)), struct.pack("<4h", -32768, -1, 0, 32767))
                            self.assertEqual(fake.output_fraction, 13)
            for bad in (12, True, 13.0):
                with patch("encodaurex.viplite.load_library") as load:
                    with self.assertRaises(ModemError):
                        Network(root, path, digest, output_dfp=bad)
                    load.assert_not_called()

    def test_exact_v2_abi_and_magic(self):
        self.assertEqual(C.sizeof(BufferParams), 48)
        self.assertEqual(C.sizeof(Profile), 8)
        self.assertEqual([getattr(BufferParams, f).offset for f in
                          ("num_of_dims", "sizes", "data_format", "quant_format", "quant_data", "memory_type")],
                         [0, 4, 28, 32, 36, 44])
        check_nbg(b"VPMN" + struct.pack("<II", 0x20000, TARGET))
        for data in (b"", b"VBNN" + struct.pack("<II", 0x20000, TARGET),
                     b"VPMN" + struct.pack("<II", 0x20000, 0x10000020)):
            with self.assertRaises(ModemError):
                check_nbg(data)

    def test_hashed_bytes_and_reused_buffers(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "test.nb"
            data = b"VPMN" + struct.pack("<II", 0x20000, TARGET)
            path.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            self.assertEqual(checked_bytes(path, digest), data)
            with self.assertRaises(ModemError):
                checked_bytes(path, "0" * 64)
            fake = FakeLibrary()
            with patch("encodaurex.viplite.load_library", return_value=fake):
                with Network(Path(temporary), path, digest, (4, 1, 1, 1), (4, 1, 1, 1), 0) as net:
                    for values in ((-2, 0, 1, 3), (2, -3, 5, -4)):
                        self.assertEqual(struct.unpack("<4f", net.run(struct.pack("<4f", *values))),
                                         tuple(max(0, v) for v in values))
                    self.assertEqual(len(fake.memory), 2)
                    self.assertEqual(net.observation["profile_cycles"], 100)
                    with self.assertRaises(ModemError):
                        net.run(b"bad")
                    fake.failed_run = True
                    with self.assertRaisesRegex(ModemError, "status -1"):
                        net.run(bytes(16))
                self.assertIn("vip_destroy", fake.calls)
                self.assertEqual(fake.calls.count("vip_destroy_buffer"), 2)
            fake = FakeLibrary()
            fake.bad_shape = True
            with patch("encodaurex.viplite.load_library", return_value=fake):
                with self.assertRaisesRegex(ModemError, "shape"):
                    Network(Path(temporary), path, digest, (4, 1, 1, 1), (4, 1, 1, 1), 0)
            self.assertIn("vip_destroy_network", fake.calls)
            self.assertIn("vip_destroy", fake.calls)
            fake = FakeLibrary()
            fake.vip_get_version = lambda: 0x11300
            with patch("encodaurex.viplite.load_library", return_value=fake):
                with self.assertRaisesRegex(ModemError, "API version"):
                    Network(Path(temporary), path, digest, (4, 1, 1, 1), (4, 1, 1, 1), 0)
            self.assertNotIn("vip_init", fake.calls)

    def test_guard_does_not_launch_without_sensors(self):
        with patch.object(GUARD, "sensors", side_effect=OSError("missing")), \
                patch.object(GUARD.subprocess, "Popen") as launch:
            with self.assertRaises(OSError):
                GUARD.guarded(argparse.Namespace())
            launch.assert_not_called()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "through tools/guard_npu.py"):
                GUARD.ready()
        with patch.object(GUARD, "sensors", return_value={"cpu": 60}), \
                patch.object(GUARD.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(RuntimeError, "eight"):
                GUARD.guarded(argparse.Namespace())
            launch.assert_not_called()

    def test_guard_kills_worker_on_sensor_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            args = argparse.Namespace(output=Path(temporary) / "guard", start=62, stop=68,
                                      cooldown=1, timeout=1,
                                      command=[sys.executable, "-c", "import time; time.sleep(20)"])
            launched = []
            original = subprocess.Popen
            def launch(*args, **kwargs):
                proc = original(*args, **kwargs)
                launched.append(proc)
                return proc
            count = 0
            def sensor():
                nonlocal count
                count += 1
                if count > 4:
                    raise OSError("sensor lost")
                return {f"zone{i}": 60 for i in range(8)}
            with patch.object(GUARD, "sensors", side_effect=sensor), \
                    patch.object(GUARD.time, "sleep"), \
                    patch.object(GUARD, "clocks", return_value={}), \
                    patch.object(GUARD, "irq", return_value=0), \
                    patch.object(GUARD.subprocess, "Popen", side_effect=launch):
                self.assertEqual(GUARD.guarded(args), 1)
            self.assertIsNotNone(launched[0].poll())
            self.assertEqual(json.loads((args.output / "result.json").read_text())["reason"], "sensor lost")


if __name__ == "__main__":
    unittest.main()
