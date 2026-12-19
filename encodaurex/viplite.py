"""Narrow VIPLite v2 binding for explicitly verified, single-input NBGs.

Run this module only inside an independent thermal and timeout guard.
No CPU fallback, power controls or driver configuration are exposed here.
"""

import ctypes as C
import hashlib
import math
import os
import platform
import struct
import time
from contextlib import contextmanager
from pathlib import Path

from .modem import ModemError

TARGET = 0x1000003B
LIBRARIES = {
    "libVIPhal.so": "3ed5357b26bd6c4fb68fbdc0b21d637227dda711d1fe67b9e28accdc48bb11f2",
    "libNBGlinker.so": "82f049b0ed0065dd4d443e37eeb1edfcbef24457c9c24e36170d64d5b748ca66",
}
FULL_SHA256 = "37f2ef224030336a19328b4c642ba79c0b6e184243310e1498886ed09364937b"


class Quantization(C.Union):
    _fields_ = [("words", C.c_uint32 * 2), ("fixed_point_pos", C.c_int32)]


class BufferParams(C.Structure):
    _fields_ = [("num_of_dims", C.c_uint32), ("sizes", C.c_uint32 * 6),
                ("data_format", C.c_int32), ("quant_format", C.c_int32),
                ("quant_data", Quantization), ("memory_type", C.c_uint32)]


class Profile(C.Structure):
    _fields_ = [("inference_time", C.c_uint32), ("total_cycle", C.c_uint32)]


def checked_bytes(path: Path, digest: str, limit: int = 100_000_000) -> bytes:
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if not 1 <= len(data) <= limit or hashlib.sha256(data).hexdigest() != digest:
        raise ModemError("artifact size or SHA-256 mismatch")
    return data


def check_nbg(data: bytes):
    if len(data) < 12 or struct.unpack("<III", data[:12]) != (0x4E4D5056, 0x20000, TARGET):
        raise ModemError("expected VIPLite v2 NBG for target 0x1000003b")


@contextmanager
def native_messages():
    """Keep vendor diagnostics off a possible raw PCM stdout stream."""
    saved = os.dup(1)
    libc = C.CDLL(None)
    try:
        libc.fflush(None)
        os.dup2(2, 1)
        yield
    finally:
        libc.fflush(None)
        os.dup2(saved, 1)
        os.close(saved)


def load_library(directory: Path):
    if platform.machine() != "aarch64":
        raise ModemError("VIPLite hardware runtime requires aarch64")
    for name, digest in LIBRARIES.items():
        checked_bytes(directory / name, digest, 2_000_000)
    C.CDLL(str((directory / "libVIPhal.so").resolve()), mode=C.RTLD_GLOBAL)
    lib = C.CDLL(str((directory / "libNBGlinker.so").resolve()))
    pointer = C.c_void_p
    u32 = C.c_uint32
    signatures = {
        "vip_get_version": ([], u32), "vip_init": ([], C.c_int),
        "vip_destroy": ([], C.c_int),
        "vip_query_hardware": ([C.c_int, u32, pointer], C.c_int),
        "vip_create_network": ([pointer, u32, C.c_int, pointer], C.c_int),
        "vip_query_network": ([pointer, C.c_int, pointer], C.c_int),
        "vip_set_network": ([pointer, C.c_int, pointer], C.c_int),
        "vip_query_input": ([pointer, u32, C.c_int, pointer], C.c_int),
        "vip_query_output": ([pointer, u32, C.c_int, pointer], C.c_int),
        "vip_create_buffer": ([pointer, u32, pointer], C.c_int),
        "vip_get_buffer_size": ([pointer], u32),
        "vip_map_buffer": ([pointer], pointer),
        "vip_flush_buffer": ([pointer, C.c_int], C.c_int),
        "vip_set_input": ([pointer, u32, pointer], C.c_int),
        "vip_set_output": ([pointer, u32, pointer], C.c_int),
    }
    for name in ("prepare_network", "run_network", "finish_network", "destroy_network",
                 "unmap_buffer", "destroy_buffer"):
        signatures["vip_" + name] = ([pointer], C.c_int)
    for name, (arguments, result) in signatures.items():
        function = getattr(lib, name)
        function.argtypes, function.restype = arguments, result
    return lib


class Network:
    """One network and two reused mapped buffers, used by one calling thread."""

    def __init__(self, library: Path, nbg: Path, digest: str,
                 input_shape=(150, 1, 512, 1), output_shape=(48000, 1, 2, 1),
                 data_format: int = 1, timeout_ms: int = 3000, output_dfp: int = None):
        data = checked_bytes(nbg, digest)
        check_nbg(data)
        if (data_format not in (0, 1) or not 1 <= timeout_ms <= 5000
                or (output_dfp is not None and (type(output_dfp) is not int or output_dfp != 13 or data_format != 1))
                or any(len(s) != 4 or any(type(n) is not int or n < 1 for n in s)
                       or math.prod(s) > 2_000_000 for s in (input_shape, output_shape))):
            raise ModemError("invalid bounded VIPLite interface")
        self.net = C.c_void_p()
        self.buffers = []
        self.initialized = self.prepared = False
        self.library = load_library(library)
        self.binary = C.create_string_buffer(data)
        self.observation = {}
        begin = time.perf_counter()
        try:
            version = int(self.library.vip_get_version())
            if version != 0x00020003:
                raise ModemError("unsupported VIPLite API version")
            self.call("init")
            self.initialized = True
            caps = []
            for prop in (0, 1, 2):
                value = C.c_uint32()
                self.call("query_hardware", prop, C.sizeof(value), C.byref(value))
                caps.append(value.value)
                if prop == 1 and value.value != 1:
                    raise ModemError("expected one NPU device")
            if caps != [TARGET, 1, 1]:
                raise ModemError("NPU hardware does not match the validated target")
            self.call("create_network", self.binary, len(data), 2, C.byref(self.net))
            for prop in (1, 2):
                count = C.c_uint32()
                self.call("query_network", self.net, prop, C.byref(count))
                if count.value != 1:
                    raise ModemError("expected one NPU input and output")
            timeout = C.c_uint32(timeout_ms)
            self.call("set_network", self.net, 68, C.byref(timeout))
            for kind, shape in (("input", input_shape), ("output", output_shape)):
                dfp = output_dfp if kind == "output" else None
                expected_format = 5 if dfp is not None else data_format
                expected_quant = 1 if dfp is not None else 0
                params = BufferParams()
                for prop, field in ((1, "num_of_dims"), (3, "data_format"), (0, "quant_format")):
                    self.call("query_" + kind, self.net, 0, prop,
                              C.byref(params, getattr(BufferParams, field).offset))
                if params.num_of_dims != 4:
                    raise ModemError("unexpected NPU tensor rank")
                self.call("query_" + kind, self.net, 0, 2, params.sizes)
                if (tuple(params.sizes[:4]) != tuple(shape) or params.data_format != expected_format
                        or params.quant_format != expected_quant):
                    raise ModemError("unexpected NPU tensor shape, type or quantization")
                if dfp is not None:
                    self.call("query_" + kind, self.net, 0, 4,
                              C.byref(params, BufferParams.quant_data.offset))
                    if params.quant_data.fixed_point_pos != dfp:
                        raise ModemError("unexpected NPU fixed-point position")
                handle = C.c_void_p()
                self.call("create_buffer", C.byref(params), C.sizeof(params), C.byref(handle))
                entry = [handle, None, math.prod(shape) * (4 if expected_format == 0 else 2)]
                self.buffers.append(entry)
                if self.library.vip_get_buffer_size(handle) < entry[2]:
                    raise ModemError("NPU buffer is undersized")
                entry[1] = self.library.vip_map_buffer(handle)
                if not entry[1]:
                    raise ModemError("unable to map NPU buffer")
            self.call("prepare_network", self.net)
            self.prepared = True
            self.call("set_input", self.net, 0, self.buffers[0][0])
            self.call("set_output", self.net, 0, self.buffers[1][0])
            self.settings = {"api_version": hex(version), "target": hex(caps[0]),
                             "nbg_sha256": digest, "input_shape_whcn": list(input_shape),
                             "output_shape_whcn": list(output_shape), "format": data_format,
                             "output_dfp": output_dfp,
                             "setup_seconds": time.perf_counter() - begin, "cpu_fallback": False}
        except BaseException:
            self.close()
            raise

    def call(self, name, *args):
        with native_messages():
            status = getattr(self.library, "vip_" + name)(*args)
        if status != 0:
            raise ModemError(f"VIPLite {name} failed with status {status}")

    def run(self, data: bytes) -> bytes:
        if not self.prepared or len(data) != self.buffers[0][2]:
            raise ModemError("invalid NPU input length or closed network")
        start = time.perf_counter()
        C.memmove(self.buffers[0][1], data, len(data))
        self.call("flush_buffer", self.buffers[0][0], 1)
        begin = time.perf_counter()
        self.call("run_network", self.net)
        ran = time.perf_counter()
        self.call("flush_buffer", self.buffers[1][0], 2)
        result = C.string_at(self.buffers[1][1], self.buffers[1][2])
        end = time.perf_counter()
        profile = Profile()
        self.call("query_network", self.net, 7, C.byref(profile))
        self.observation = {"npu_seconds": ran - begin, "copy_in_seconds": begin - start,
                            "copy_out_seconds": end - ran, "profile_us": profile.inference_time,
                            "profile_cycles": profile.total_cycle}
        return result

    def close(self):
        errors = []
        def release(name, *args):
            try:
                self.call(name, *args)
            except ModemError as error:
                errors.append(str(error))
        if self.prepared:
            release("finish_network", self.net)
            self.prepared = False
        if self.net.value:
            release("destroy_network", self.net)
            self.net = C.c_void_p()
        for handle, mapped, size in reversed(self.buffers):
            if mapped:
                release("unmap_buffer", handle)
            release("destroy_buffer", handle)
        self.buffers.clear()
        if self.initialized:
            release("destroy")
            self.initialized = False
        self.cleanup_errors = errors

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        if not exc[0] and self.cleanup_errors:
            raise ModemError("VIPLite cleanup failed")
