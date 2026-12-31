"""Queue and collect complete PCM writes from the native monotonic clock thread."""
import ctypes as c
import os


def checked(rc):
    if rc < 0:
        raise OSError(-rc, f'PCM writer: {os.strerror(-rc)}')
    return rc


class PeriodQueue:
    def __init__(self, library, fd, lead_ms=0, cpu=None, standby_cpu=None):
        self.lib = c.CDLL(os.fspath(library))
        handle = c.c_void_p
        pointer = c.POINTER(c.c_int64)
        self.lib.cross9_writer_open.argtypes = [c.c_int, c.c_int, c.POINTER(handle)]
        self.lib.cross9_writer_add_standby.argtypes = [handle]
        self.lib.cross9_writer_put.argtypes = [handle, c.c_uint64, c.c_int64, c.c_int64, c.c_char_p, c.c_uint]
        self.lib.cross9_writer_take.argtypes = [handle, c.c_uint64, pointer, pointer]
        self.lib.cross9_writer_close.argtypes = [handle]
        self.lib.cross9_writer_close.restype = c.c_int64
        self.handle = handle()
        self.standby_delay_ms = None
        self.standby_periods = 0
        original = os.sched_getaffinity(0) if cpu is not None or standby_cpu is not None else None
        try:
            if cpu is not None:
                os.sched_setaffinity(0, {cpu})
            # pthread_create inherits this affinity. The collector can return to its own CPUs.
            self.capacity = checked(self.lib.cross9_writer_open(fd, lead_ms, c.byref(self.handle)))
            if standby_cpu is not None:
                os.sched_setaffinity(0, {standby_cpu})
                self.standby_delay_ms = checked(self.lib.cross9_writer_add_standby(self.handle))
        except BaseException:
            self.close()
            raise
        finally:
            if original is not None:
                os.sched_setaffinity(0, original)
        self.queued = self.collected = 0

    def put(self, deadline, offset, pcm):
        checked(self.lib.cross9_writer_put(self.handle, self.queued, deadline, offset, pcm, len(pcm)))
        self.queued += 1

    def take(self):
        wake, accepted = c.c_int64(), c.c_int64()
        standby = checked(self.lib.cross9_writer_take(self.handle, self.collected, c.byref(wake), c.byref(accepted)))
        self.standby_periods += standby
        self.collected += 1
        return wake.value, accepted.value

    def close(self):
        if self.handle:
            seconds = self.lib.cross9_writer_close(self.handle) / 1e9
            self.handle = None
            return seconds
