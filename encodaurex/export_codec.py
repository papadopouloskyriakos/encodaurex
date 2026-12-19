"""Export the verified optional reference decoder without changing its weights."""

import hashlib
import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

from .codec import WEIGHT_SHA256, load_model
from .modem import ModemError

CONTRACT = "encodaurex-48khz-fp32-v1"


def export_model(weights: Path, destination: Path, transpose: str = "native") -> dict:
    if os.path.lexists(destination):
        raise FileExistsError("model directory already exists")
    if transpose not in ("native", "conv"):
        raise ModemError("unknown transpose convolution implementation")
    try:
        import numpy as np
        import onnx
        import onnxruntime as ort
        import torch
        from torch import nn
        from torch.nn import functional as functional
        from encodec.modules.conv import SConv1d
    except ImportError as error:
        raise ModemError("export requires optional torch, encodec, onnx and onnxruntime packages") from error

    model, _ = load_model(weights)

    class PhaseConv(nn.Module):
        def __init__(self, source):
            super().__init__()
            stride = source.stride[0]
            if (source.kernel_size != (2 * stride,) or source.padding != (0,)
                    or source.output_padding != (0,) or source.dilation != (1,) or source.groups != 1):
                raise ModemError("unexpected transpose convolution")
            self.stride = source.stride
            self.kernel_size = source.kernel_size
            self.channels = source.out_channels
            self.conv = nn.Conv1d(source.in_channels, source.out_channels * stride, 2,
                                  padding=1, bias=source.bias is not None)
            weights = source.weight.detach().reshape(source.in_channels, source.out_channels, 2, stride)
            self.conv.weight = nn.Parameter(weights.permute(1, 3, 0, 2).flip(-1).reshape_as(self.conv.weight))
            if source.bias is not None:
                self.conv.bias = nn.Parameter(source.bias.detach().repeat_interleave(stride))

        def forward(self, x):
            y = self.conv(x)
            return y.reshape(1, self.channels, self.stride[0], -1).transpose(2, 3).reshape(1, self.channels, -1)

    class PaddedConv(nn.Module):
        def __init__(self, source, short_input=False):
            super().__init__()
            if source.causal or source.conv.conv.stride != (1,) or source.pad_mode != "reflect":
                raise ModemError("unexpected reference convolution")
            self.conv = source.conv
            self.padding = (source.conv.conv.kernel_size[0] - 1) * source.conv.conv.dilation[0] // 2
            self.short_input = short_input

        def forward(self, x):
            length = x.shape[-1]
            pad = self.padding
            if pad == 0:
                return self.conv(x)
            if not self.short_input:
                return self.conv(functional.pad(x, (pad, pad), mode="reflect"))
            positions = torch.arange(-pad, length + pad, device=x.device).abs()
            extended = torch.maximum(torch._shape_as_tensor(x)[-1], torch.tensor(pad + 1, device=x.device))
            positions = torch.where(positions >= extended, 2 * extended - 2 - positions, positions)
            valid = positions < length
            padded = x[:, :, positions.clamp(max=length - 1)] * valid.to(x.dtype)
            return self.conv(padded)

    def replace_padding(module, first):
        for name, child in list(module.named_children()):
            if isinstance(child, SConv1d):
                setattr(module, name, PaddedConv(child, child is first))
            elif isinstance(child, nn.ConvTranspose1d) and transpose == "conv":
                setattr(module, name, PhaseConv(child))
            else:
                replace_padding(child, first)

    class Decoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.decoder = copy.deepcopy(model.decoder)
            replace_padding(self.decoder, self.decoder.model[0])
            self.books = nn.ParameterList([
                nn.Parameter(layer._codebook.embed.detach(), requires_grad=False)
                for layer in model.quantizer.vq.layers[:4]
            ])

        def forward(self, codes, use_four):
            embedding = functional.embedding(codes[:, 0], self.books[0])
            embedding = embedding + functional.embedding(codes[:, 1], self.books[1])
            for index in (2, 3):
                embedding = embedding + functional.embedding(codes[:, index], self.books[index]) * use_four
            return self.decoder(embedding.transpose(1, 2))

    wrapper = Decoder().eval()
    temporary = Path(tempfile.mkdtemp(prefix=".encodec-export-", dir=destination.parent))
    try:
        graph = temporary / "decoder.onnx"
        codes = torch.zeros((1, 4, 150), dtype=torch.long)
        with torch.inference_mode():
            torch.onnx.export(wrapper, (codes, torch.ones(1)), str(graph), dynamo=False,
                              opset_version=17, input_names=["codes", "use_four"],
                              output_names=["audio"],
                              dynamic_axes={"codes": {2: "tokens"}, "audio": {2: "samples"}})
        exported = onnx.load(str(graph))
        onnx.helper.set_model_props(exported, {"contract": CONTRACT, "checkpoint_sha256": WEIGHT_SHA256})
        onnx.checker.check_model(exported, full_check=True)
        onnx.save(exported, str(graph))
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        session = ort.InferenceSession(str(graph), options, providers=["CPUExecutionProvider"])
        rng = np.random.default_rng(216)
        checks = []
        for tokens in (1, 2, 3, 7, 149, 150):
            for books in (2, 4):
                values = rng.integers(0, 1024, (1, 4, tokens), dtype=np.int64)
                with torch.inference_mode():
                    reference = model._decode_frame((torch.from_numpy(values[:, :books]), None)).numpy()
                actual = session.run(None, {"codes": values, "use_four": np.array([books == 4], np.float32)})[0]
                error = float(np.max(np.abs(reference - actual)))
                if actual.shape != reference.shape or not np.isfinite(actual).all() or error > .002:
                    raise ModemError("ONNX export failed reference parity")
                checks.append({"tokens": tokens, "books": books, "max_float_error": error})
        result = {"contract": CONTRACT, "checkpoint_sha256": WEIGHT_SHA256,
                  "graph_sha256": hashlib.sha256(graph.read_bytes()).hexdigest(),
                  "graph_bytes": graph.stat().st_size, "sample_rate": 48000, "channels": 2,
                  "codebooks": [2, 4], "tokens": [1, 150], "dtype": "float32",
                  "transpose": transpose, "torch": torch.__version__, "onnx": onnx.__version__,
                  "onnxruntime": ort.__version__, "parity": checks}
        (temporary / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
        destination.mkdir(mode=0o700)
        installed = []
        try:
            for name in ("decoder.onnx", "manifest.json"):
                os.link(temporary / name, destination / name)
                installed.append(destination / name)
        except BaseException:
            for path in installed:
                path.unlink()
            destination.rmdir()
            raise
        return result
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
