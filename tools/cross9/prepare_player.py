"""Prepare the private FP32 decoder bundle used by the five-lane player."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

import numpy as np

STOCK_SHA = '7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc0961'
EXT_SHA = '0ff3e601c6820f902ee146e6d121dede3c434f3782f1a959917575c1d9ef63bc'
GRAPH_SHA = '3bf157c82ca5001583e0e5b750746e81123ac94b055c3a14d8c1d9d01f718372'


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def main():
    import torch
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('stock', 'extension', 'graph', 'output'):
        p.add_argument(name, type=Path)
    a = p.parse_args()
    for path, digest in ((a.stock, STOCK_SHA), (a.extension, EXT_SHA), (a.graph, GRAPH_SHA)):
        if sha(path) != digest:
            p.error(f'incorrect model component {path.name}')
    state = torch.load(a.stock, map_location='cpu', weights_only=True)
    tables = [state[f'quantizer.vq.layers.{i}._codebook.embed'].numpy() for i in range(16)]
    tables.extend(np.load(a.extension, allow_pickle=False))
    tables = np.stack(tables)
    if tables.shape != (20, 1024, 128) or tables.dtype != np.float32 or not np.isfinite(tables).all():
        p.error('unexpected codebook layout')
    a.output.mkdir(mode=0o700)
    np.save(a.output/'books.npy', tables.astype('<f4', copy=False), allow_pickle=False)
    shutil.copyfile(a.graph, a.output/'decoder.onnx')
    info = dict(stock_sha256=STOCK_SHA, extension_sha256=EXT_SHA, graph_sha256=GRAPH_SHA,
                books_sha256=sha(a.output/'books.npy'))
    (a.output/'model.json').write_text(json.dumps(info, indent=2)+'\n')


if __name__ == '__main__':
    main()
