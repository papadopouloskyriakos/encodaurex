"""File-only regression for checked-source indexing, missing groups and code order."""
import json
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from music import BODY, EXT_SHA, FRAME, Programme, RATE, STOCK_SHA, STRIDE, unpack


class StreamingMusicTests(unittest.TestCase):
    def test_wire_order(self):
        expected = [1023, 0, 1, 256]
        packed = sum(v << (10 * (3-i)) for i, v in enumerate(expected)).to_bytes(5, 'big')
        scale, codes = unpack(struct.pack('>f', .125) + packed * 5, 1)
        self.assertEqual(scale, .125)
        self.assertEqual(codes.ravel().tolist(), expected * 5)

    def test_missing_middle_resets_segment_coverage(self):
        edition, frames = 42, 7*STRIDE+20
        meta = dict(sample_rate=RATE, channels=2, hop=320, segment=FRAME, stride=STRIDE,
                    samples=frames, edition=edition, extension_sha256=EXT_SHA,
                    stock_weights_sha256=STOCK_SHA)
        meta_bytes = json.dumps(meta).encode()
        body = struct.pack('>8sIIQ', b'EAMOZ501', edition, len(meta_bytes), frames) + meta_bytes
        for start in range(0, frames, STRIDE):
            steps = (min(FRAME, frames-start)+319)//320
            body += struct.pack('>f', .125) + bytes(25*steps)
        total = (len(body)+17*BODY-1)//(17*BODY)
        body = body.ljust(total*17*BODY, b'\0')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assembler = Programme(edition)
            segments = []
            events = []
            for gid in range(total):
                first = 17 * gid
                event = dict(edition=edition, first_gid=gid, groups=1, first_row=first,
                             source_rows=17, complete=gid != 1, checked=20)
                if event['complete']:
                    event['file'] = f'{gid}.bin'
                    (root/event['file']).write_bytes(b''.join(
                        i.to_bytes(2, 'big') + body[i*BODY:(i+1)*BODY]
                        for i in range(first,first+17)))
                segments.extend(assembler.feed(event, root))
                events.append(event)
            self.assertEqual([j for j, _, _, _ in segments], list(range(8)))
            self.assertTrue(any(data is None for _, _, _, data in segments))
            self.assertIsNotNone(segments[-1][-1])
            self.assertEqual(sum(use for _, _, use, _ in segments), frames)
            with self.assertRaises(ValueError):
                list(assembler.feed(events[-1], root))
            path = root / events[0]['file']
            raw = bytearray(path.read_bytes())
            raw[1] = 1
            path.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, 'row index'):
                list(Programme(edition).feed(events[0], root))


if __name__ == '__main__':
    unittest.main()
