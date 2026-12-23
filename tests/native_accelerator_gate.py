"""Exercise the C++ CPU tail and fail-closed accelerator boundary without a device."""

import argparse
import ctypes as c
import os
from pathlib import Path

import numpy as np

from encodaurex.inference import Decoder, Reader


def run(args):
    assert 'EA_GO_FILE' not in os.environ and 'EA_READY_FILE' not in os.environ
    library = c.CDLL(str(args.library.resolve()))
    pointer, text, size = c.c_void_p, c.c_char_p, c.c_size_t
    library.ea_decode_create.argtypes = [c.POINTER(pointer), text, text, text]
    library.ea_decode_activate.argtypes = [pointer, text, text]
    library.ea_decode_segment.argtypes = [pointer, text, size, c.c_int, size, c.c_float, pointer, size, c.POINTER(c.c_uint)]
    library.ea_decode_destroy.argtypes = [pointer]
    library.ea_decode_error.restype = text
    handle = pointer()
    assert library.ea_decode_create(c.byref(handle), os.fsencode(args.runtime), os.fsencode(args.split), os.fsencode(args.fallback)) == 0
    reference = Decoder(args.fallback)
    count = 0
    try:
        assert library.ea_decode_activate(handle, b'/unused', b'/unused') != 0
        assert b'guard' in library.ea_decode_error()
        for source in args.files:
            with source.open('rb') as stream:
                reader = Reader(stream)
                for segment in reader:
                    output = np.empty((2, segment.tokens * 320), dtype=np.float32)
                    profile = c.c_uint()
                    def decode(length):
                        return library.ea_decode_segment(handle, segment.packed, length, reader.books,
                                                         segment.tokens, segment.scale, output.ctypes.data,
                                                         output.size, c.byref(profile))
                    assert decode(0) != 0
                    if segment.tokens == 150:
                        assert decode(len(segment.packed)) != 0 and b'not active' in library.ea_decode_error()
                    else:
                        assert decode(len(segment.packed)) == 0 and not profile.value
                        np.testing.assert_allclose(output, reference.decode(segment, reader.books), rtol=1e-6, atol=1e-7)
                        count += 1
        assert count >= 2
    finally:
        assert library.ea_decode_destroy(handle) == 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for name in ('library', 'runtime', 'split', 'fallback'):
        parser.add_argument(name, type=Path)
    parser.add_argument('files', type=Path, nargs='+')
    run(parser.parse_args())
    print('Native tail parity, invalid input, inactive NPU and missing guard tests passed.')
