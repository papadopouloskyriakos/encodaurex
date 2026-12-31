"""Queue absolute, kernel-timed writes into the player's bounded PCM memory file."""
import ctypes as c
import os


def checked(rc):
    if rc < 0:
        raise OSError(-rc, f'kernel PCM clock: {os.strerror(-rc)}')
    return rc


class PeriodQueue:
    def __init__(self, library, fd):
        self.lib = c.CDLL(os.fspath(library))
        handle = c.c_void_p
        pointer = c.POINTER(c.c_int64)
        self.lib.cross9_clock_open.argtypes = [c.c_int, c.POINTER(handle)]
        self.lib.cross9_clock_put.argtypes = [handle, c.c_uint64, c.c_int64, c.c_int64, c.c_char_p, c.c_uint]
        self.lib.cross9_clock_take.argtypes = [handle, c.c_uint64, pointer, pointer]
        self.lib.cross9_clock_close.argtypes = [handle]
        self.lib.cross9_clock_close.restype = None
        self.handle = handle()
        self.capacity = checked(self.lib.cross9_clock_open(fd, c.byref(self.handle)))
        self.queued = self.collected = 0
        self.used_observation = False

    def put(self, deadline, offset, pcm):
        checked(self.lib.cross9_clock_put(self.handle, self.queued, deadline, offset, pcm, len(pcm)))
        self.queued += 1

    def take(self):
        wake = c.c_int64()
        accepted = c.c_int64()
        mode = checked(self.lib.cross9_clock_take(self.handle, self.collected, c.byref(wake), c.byref(accepted)))
        self.used_observation = mode == 1
        self.collected += 1
        return wake.value, accepted.value

    def close(self):
        if self.handle:
            self.lib.cross9_clock_close(self.handle)
            self.handle = None
