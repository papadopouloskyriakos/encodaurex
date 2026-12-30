"""Streaming EAMOZ501 parser and FP32 decoder. All audio clocks count stereo frames."""
import hashlib
import json
import math
from pathlib import Path
import struct

import numpy as np
from prepare_player import EXT_SHA, GRAPH_SHA, STOCK_SHA, sha

RATE, STRIDE, FRAME = 48000, 47520, 48000
ROW_BYTES, BODY = 368, 366
GROUPS, SOURCE_PER_GROUP = 1068, 17
BOOKS_SHA = 'c3c7d5db757d2a7ab4a74c34378ba2ed843ab9f55214a1b85be8fda00447d423'


def require(test, message):
    if not test:
        raise ValueError(message)


class Programme:
    """Consume ordered releases, keeping only a partial segment between releases."""
    def __init__(self, edition):
        self.edition = edition
        self.gid = 0
        self.samples = self.header_size = None
        self.segment = self.cursor = self.buffer_start = 0
        self.buf = bytearray()
        self.meta = None
        self.source_digest = hashlib.sha256()
        self.source_bytes = 0

    def feed(self, event, directory):
        gid, groups = event['first_gid'], event['groups']
        rows = SOURCE_PER_GROUP * groups
        require(event.get('edition', self.edition) == self.edition and
                type(gid) is int and gid == self.gid and type(groups) is int and
                1 <= groups <= 9 and gid + groups <= GROUPS and
                event['first_row'] == SOURCE_PER_GROUP * gid and event['source_rows'] == rows and
                type(event['complete']) is bool, 'invalid or out-of-order group')
        self.gid += groups
        end = self.gid * SOURCE_PER_GROUP * BODY
        if event['complete']:
            # An outer-repaired block may have fewer than 17 direct CRC rows in an
            # individual released group. The receiver has already verified that block.
            require(type(event['checked']) is int and 0 <= event['checked'] <= 180,
                    'invalid checked count')
            rel = Path(event['file'])
            require(not rel.is_absolute() and '..' not in rel.parts, 'invalid row path')
            path = (directory / rel).resolve()
            require(path.is_relative_to(directory) and path.stat().st_size == rows * ROW_BYTES,
                    'invalid row file')
            raw = path.read_bytes()
            require(len(raw) == rows * ROW_BYTES, 'short row file')
            for i in range(rows):
                begin = i * ROW_BYTES
                require(int.from_bytes(raw[begin:begin+2], 'big') == event['first_row'] + i,
                        'bad source row index')
                self.buf.extend(raw[begin+2:begin+ROW_BYTES])
            self.source_digest.update(raw)
            self.source_bytes += len(raw)
        else:
            require(not event.get('file'), 'unexpected payload for incomplete block')
            self.buf.clear()
            self.buffer_start = end
        if self.samples is None:
            require(self.buffer_start == 0, 'programme header unavailable')
            if len(self.buf) < 24:
                return
            magic, ed, meta_size, samples = struct.unpack_from('>8sIIQ', self.buf)
            require(magic == b'EAMOZ501' and ed == self.edition and
                    1 <= samples <= RATE * 1800 and 0 < meta_size <= 64 * 1024,
                    'invalid music header')
            self.samples, self.header_size = samples, 24 + meta_size
            self.cursor = self.header_size
        if self.meta is None:
            require(self.buffer_start == 0, 'programme metadata unavailable')
            if end < self.header_size:
                return
            self.meta = json.loads(self.buf[24:self.header_size])
            expected = {'sample_rate': RATE, 'channels': 2, 'hop': 320, 'segment': FRAME,
                        'stride': STRIDE, 'samples': self.samples, 'edition': self.edition,
                        'extension_sha256': EXT_SHA, 'stock_weights_sha256': STOCK_SHA}
            require(all(self.meta.get(key) == value for key, value in expected.items()),
                    'model or framing mismatch')
        while self.segment * STRIDE < self.samples:
            offset = self.segment * STRIDE
            steps = (min(FRAME, self.samples - offset) + 319) // 320
            size = 4 + 25 * steps
            if self.cursor + size > end:
                break
            use = min(STRIDE, self.samples - offset)
            data = None
            if self.cursor >= self.buffer_start:
                pos = self.cursor - self.buffer_start
                data = bytes(self.buf[pos:pos + size])
                require(len(data) == size, 'short segment')
            yield self.segment, steps, use, data
            self.segment += 1
            self.cursor += size
        drop = min(len(self.buf), max(0, self.cursor - self.buffer_start))
        del self.buf[:drop]
        self.buffer_start += drop
        # Random padding following the final segment can be discarded immediately.
        if self.segment * STRIDE >= self.samples:
            self.buf.clear()
            self.buffer_start = end


def unpack(data, steps):
    scale, = struct.unpack_from('>f', data)
    require(math.isfinite(scale) and scale > 0, 'invalid segment scale')
    raw = np.frombuffer(data, 'u1', offset=4).reshape(5, steps, 5).astype('u2')
    a, b, c, d, e = raw.transpose(2, 0, 1)
    words = np.stack(((a << 2) | (b >> 6), ((b & 63) << 4) | (c >> 4),
                      ((c & 15) << 6) | (d >> 2), ((d & 3) << 8) | e), axis=1)
    return np.float32(scale), words.reshape(20, steps)


class Decoder:
    def __init__(self, model, threads):
        import onnxruntime as ort
        config = json.loads((model / 'model.json').read_text())
        require(config == dict(stock_sha256=STOCK_SHA, extension_sha256=EXT_SHA,
                               graph_sha256=GRAPH_SHA, books_sha256=BOOKS_SHA) and
                sha(model/'decoder.onnx') == GRAPH_SHA and sha(model/'books.npy') == BOOKS_SHA,
                'unqualified decoder bundle')
        self.books = np.load(model/'books.npy', allow_pickle=False)
        opt = ort.SessionOptions()
        opt.intra_op_num_threads, opt.inter_op_num_threads = threads, 1
        opt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opt.add_session_config_entry('session.intra_op.allow_spinning', '0')
        opt.add_session_config_entry('session.inter_op.allow_spinning', '0')
        self.network = ort.InferenceSession(str(model/'decoder.onnx'), opt,
                                            providers=['CPUExecutionProvider'])
        self.version = ort.__version__
        self.weights = None
        self.reset()

    def reset(self):
        self.carry = np.empty((2, 0), 'f4')
        self.den = np.empty(0, 'f4')

    def render(self, data, steps, use, first_steps):
        scale, codes = unpack(data, steps)
        z = self.books[0, codes[0]].copy()
        for i in range(1, 20):
            np.add(z, self.books[i, codes[i]], out=z)
        audio, = self.network.run(['audio'], {'/Transpose_output_0': z.T[None].copy()})
        require(audio.shape == (1, 2, steps*320) and np.isfinite(audio).all(), 'invalid FP32 PCM')
        if self.weights is None:
            t = np.linspace(0, 1, first_steps*320+2, dtype='f4')[1:-1]
            self.weights = np.float32(.5) - abs(t - np.float32(.5))
        weights = self.weights[:steps*320]
        num = audio[0] * scale * weights
        den = weights.copy()
        overlap = min(num.shape[1], len(self.den))
        num[:, :overlap] += self.carry[:, :overlap]
        den[:overlap] += self.den[:overlap]
        out = (num[:, :use] / den[:use]).T
        self.carry, self.den = num[:, use:].copy(), den[use:].copy()
        return np.rint(out * 32768).clip(-32768, 32767).astype('<i2').tobytes()
