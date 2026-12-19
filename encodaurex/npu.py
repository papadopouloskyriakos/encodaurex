"""Static NPU candidates and an explicitly CPU-only split decoder prototype."""

import argparse
import copy
import hashlib
import json
import math
import os
import shutil
import tempfile
import time
import wave
from pathlib import Path

from .codec import WEIGHT_SHA256, load_model
from .inference import Decoder, Reader, _unique_pairs, pcm_bytes, stream, unpack
from .modem import ModemError, _input, _output

CONTRACT = "encodaurex-static-split-v1"


def normalization_grid(elements: int) -> tuple:
    if type(elements) is not int or not 1 <= elements <= 2_000_000:
        raise ModemError("normalization extent outside the static decoder")
    height = math.isqrt(elements)
    while elements % height:
        height -= 1
    return height, elements // height


def padded_grid(elements: int) -> tuple:
    normalization_grid(elements)
    width = 1024
    height = (elements + width - 1) // width
    return height, width, height * width - elements


def session(graph):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    return ort.InferenceSession(graph, options, providers=["CPUExecutionProvider"])


def export(weights: Path, destination: Path, normalization: str = "hybrid",
           transpose: str = "native") -> dict:
    if os.path.lexists(destination):
        raise FileExistsError("split model output already exists")
    if normalization not in ("hybrid", "instance", "reduce"):
        raise ModemError("unknown normalization form")
    if transpose not in ("native", "conv"):
        raise ModemError("unknown upsampling form")
    import numpy as np
    import onnx
    import torch
    from torch import nn
    from torch.nn import functional as F
    from encodec.modules.conv import SConv1d, SConvTranspose1d

    model, _ = load_model(weights)

    class PhaseConv(nn.Module):
        def __init__(self, source):
            super().__init__()
            self.stride = source.stride[0]
            self.channels = source.out_channels
            if source.kernel_size != (2 * self.stride,) or source.output_padding != (0,):
                raise ModemError("unexpected phase convolution geometry")
            self.conv = nn.Conv2d(source.in_channels, self.channels * self.stride, (1, 2),
                                  bias=source.bias is not None)
            weights = source.weight.detach().reshape(source.in_channels, self.channels, 2, self.stride)
            self.conv.weight = nn.Parameter(weights.permute(1, 3, 0, 2).flip(-1).reshape_as(self.conv.weight))
            if source.bias is not None:
                self.conv.bias = nn.Parameter(source.bias.detach().repeat_interleave(self.stride))

        def forward(self, x):
            y = self.conv(F.pad(x, (1, 1, 0, 0)))
            return y.reshape(1, self.channels, self.stride, -1).transpose(2, 3).reshape(1, self.channels, 1, -1)

    class Norm(nn.Module):
        def __init__(self, source):
            super().__init__()
            if not isinstance(source, nn.GroupNorm) or source.num_groups != 1:
                raise ModemError("expected one-group normalization")
            self.weight = nn.Parameter(source.weight.detach().reshape(1, -1, 1, 1))
            self.bias = nn.Parameter(source.bias.detach().reshape(1, -1, 1, 1))
            self.epsilon = source.eps

        def forward(self, x):
            elements = int(x.shape[1]) * int(x.shape[-1])
            height, width = normalization_grid(elements)
            if normalization == "hybrid" and width > 16384:
                source_height, source_width = height, width
                height, width, extra = padded_grid(elements)
                if extra % source_height:
                    raise ModemError("padding must cover complete normalization rows")

                def mean(value):
                    flat = value.reshape(1, 1, source_height, source_width)
                    flat = F.pad(flat, (0, extra // source_height, 0, 0)).reshape(1, 1, height, width)
                    return flat.mean(3, keepdim=True).mean(2, keepdim=True) * ((elements + extra) / elements)

                centered = x - mean(x)
                variance = mean(centered * centered)
                return centered / torch.sqrt(variance + self.epsilon) * self.weight + self.bias
            if normalization in ("instance", "hybrid"):
                flat = x.reshape(1, 1, height, width)
                norm = F.instance_norm(flat, eps=self.epsilon).reshape_as(x)
                return norm * self.weight + self.bias
            centered = x - x.mean((1, 2, 3), keepdim=True)
            variance = (centered * centered).mean((1, 2, 3), keepdim=True)
            return centered / torch.sqrt(variance + self.epsilon) * self.weight + self.bias

    class Lifted(nn.Module):
        def __init__(self, source):
            super().__init__()
            self.transpose = isinstance(source, SConvTranspose1d)
            if source.causal:
                raise ModemError("expected noncausal stereo decoder")
            block = source.convtr if self.transpose else source.conv
            conv = block.convtr if self.transpose else block.conv
            if conv.groups != 1 or conv.dilation != (1,) or conv.padding != (0,):
                raise ModemError("unexpected convolution layout")
            if not self.transpose and (conv.stride != (1,) or source.pad_mode != "reflect"):
                raise ModemError("unexpected convolution padding")
            kind = nn.ConvTranspose2d if self.transpose else nn.Conv2d
            self.conv = kind(conv.in_channels, conv.out_channels, (1, conv.kernel_size[0]),
                             stride=(1, conv.stride[0]), bias=conv.bias is not None)
            self.conv.weight = nn.Parameter(conv.weight.detach().unsqueeze(2))
            if conv.bias is not None:
                self.conv.bias = nn.Parameter(conv.bias.detach())
            if self.transpose and transpose == "conv":
                self.conv = PhaseConv(conv)
            total = conv.kernel_size[0] - (conv.stride[0] if self.transpose else 1)
            self.right = total // 2
            self.left = total - self.right
            self.norm = Norm(block.norm)

        def forward(self, x):
            if self.transpose:
                y = self.norm(self.conv(x))
                return y[:, :, :, self.left:y.shape[-1] - self.right]
            if self.left:
                x = F.pad(x, (self.left, self.right, 0, 0), mode="reflect")
            return self.norm(self.conv(x))

    def lift(parent):
        for name, child in list(parent.named_children()):
            if isinstance(child, (SConv1d, SConvTranspose1d)):
                setattr(parent, name, Lifted(child))
            else:
                lift(child)

    class Front(nn.Module):
        def __init__(self):
            super().__init__()
            self.layers = copy.deepcopy(model.decoder.model[:2])
            self.books = nn.ParameterList([
                nn.Parameter(layer._codebook.embed.detach(), requires_grad=False)
                for layer in model.quantizer.vq.layers[:4]
            ])

        def forward(self, codes, use_four):
            x = F.embedding(codes[:, 0], self.books[0]) + F.embedding(codes[:, 1], self.books[1])
            for index in (2, 3):
                x = x + F.embedding(codes[:, index], self.books[index]) * use_four
            return self.layers(x.transpose(1, 2)).unsqueeze(2)

    front = Front().eval()
    back = copy.deepcopy(model.decoder.model[2:]).eval()
    lift(back)
    temporary = Path(tempfile.mkdtemp(prefix=".npu-export-", dir=destination.parent))
    try:
        specs = [("front.onnx", front, (torch.zeros(1, 4, 150, dtype=torch.int64), torch.ones(1)),
                  ["codes", "use_four"], "features"),
                 ("back.onnx", back, (torch.zeros(1, 512, 1, 150),), ["features"], "audio")]
        files = {}
        for name, module, inputs, input_names, output_name in specs:
            path = temporary / name
            with torch.inference_mode():
                torch.onnx.export(module, inputs, str(path), dynamo=False, opset_version=17,
                                  input_names=input_names, output_names=[output_name])
            graph = onnx.load(path)
            onnx.helper.set_model_props(graph, {"contract": CONTRACT, "checkpoint_sha256": WEIGHT_SHA256})
            onnx.checker.check_model(graph, full_check=True)
            onnx.save(graph, path)
            files[name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                           "bytes": path.stat().st_size}
        cpu = session((temporary / "front.onnx").read_bytes())
        candidate = session((temporary / "back.onnx").read_bytes())
        checks = []
        rng = np.random.default_rng(733)
        for books in (2, 4):
            codes = rng.integers(0, 1024, (1, 4, 150), dtype=np.int64)
            features = cpu.run(None, {"codes": codes, "use_four": np.array([books == 4], np.float32)})[0]
            actual = candidate.run(None, {"features": features})[0][:, :, 0]
            with torch.inference_mode():
                reference = model._decode_frame((torch.from_numpy(codes[:, :books]), None)).numpy()
            error = float(np.max(np.abs(actual - reference)))
            if actual.shape != reference.shape or not np.isfinite(actual).all() or error > .002:
                raise ModemError("static split failed reference parity")
            checks.append({"books": books, "max_float_error": error})
        result = {"contract": CONTRACT, "checkpoint_sha256": WEIGHT_SHA256,
                  "execution": "CPU proxy only, no vendor compilation or acceleration",
                  "tokens": 150, "normalization": normalization,
                  "transpose": transpose,
                  "input_shape": [1, 512, 1, 150], "output_shape": [1, 2, 1, 48000],
                  "transfer_fp32_bytes": {"input": 307200, "output": 384000},
                  "files": files, "parity": checks}
        (temporary / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
        destination.mkdir(mode=0o700)
        installed = []
        try:
            for path in temporary.iterdir():
                os.link(path, destination / path.name)
                installed.append(destination / path.name)
        except BaseException:
            for path in installed:
                path.unlink()
            destination.rmdir()
            raise
        return result
    finally:
        shutil.rmtree(temporary)


def read_split(model: Path) -> dict:
    """Return the same bounded, verified bytes that must reach the runtime."""
    try:
        with (model / "manifest.json").open("rb") as source:
            raw = source.read(16385)
        if len(raw) > 16384:
            raise ModemError("split manifest too large")
        meta = json.loads(raw, object_pairs_hook=_unique_pairs)
        expected = {"contract": CONTRACT, "checkpoint_sha256": WEIGHT_SHA256,
                    "tokens": 150, "input_shape": [1, 512, 1, 150],
                    "output_shape": [1, 2, 1, 48000]}
        if any(meta[key] != value for key, value in expected.items()):
            raise ValueError("wrong contract")
        graphs = {}
        if set(meta["files"]) != {"front.onnx", "back.onnx"}:
            raise ValueError("unexpected graph files")
        for name in ("front.onnx", "back.onnx"):
            entry = meta["files"][name]
            if type(entry["bytes"]) is not int or not 1 <= entry["bytes"] <= 100_000_000:
                raise ValueError("invalid size")
            with (model / name).open("rb") as source:
                data = source.read(entry["bytes"] + 1)
            if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError("mismatched graph")
            graphs[name] = data
        return graphs
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError, OSError) as error:
        raise ModemError("invalid static split artifact") from error


class ProxyDecoder:
    """Explicit host CPU proxy for the static split, with the original short-tail path."""

    def __init__(self, model: Path, fallback: Path):
        graphs = read_split(model)
        import numpy as np
        try:
            self.front = session(graphs["front.onnx"])
            self.back = session(graphs["back.onnx"])
        except Exception as error:
            raise ModemError("unable to load static split graphs") from error
        expected = [([("codes", "tensor(int64)", [1, 4, 150]), ("use_four", "tensor(float)", [1])],
                     [("features", "tensor(float)", [1, 512, 1, 150])]),
                    ([("features", "tensor(float)", [1, 512, 1, 150])],
                     [("audio", "tensor(float)", [1, 2, 1, 48000])])]
        for runtime, (inputs, outputs) in zip((self.front, self.back), expected):
            metadata = runtime.get_modelmeta().custom_metadata_map
            if metadata.get("contract") != CONTRACT or metadata.get("checkpoint_sha256") != WEIGHT_SHA256:
                raise ModemError("split graph metadata mismatch")
            observed = lambda items: [(x.name, x.type, x.shape) for x in items]
            if observed(runtime.get_inputs()) != inputs or observed(runtime.get_outputs()) != outputs:
                raise ModemError("split graph interface mismatch")
        self.fallback = Decoder(fallback)
        self.flags = {2: np.zeros(1, np.float32), 4: np.ones(1, np.float32)}
        self.observation = {}

    def decode(self, segment, books):
        import numpy as np
        if books not in (2, 4) or not 1 <= segment.tokens <= 150:
            raise ModemError("invalid split decoder dimensions")
        if segment.tokens != 150:
            self.observation = {"path": "original CPU short tail"}
            return self.fallback.decode(segment, books)
        start = time.perf_counter()
        features = self.front.run(None, {"codes": unpack(segment, books), "use_four": self.flags[books]})[0]
        if features.shape != (1, 512, 1, 150) or not np.isfinite(features).all():
            raise ModemError("invalid split features")
        middle = time.perf_counter()
        output = self.back.run(None, {"features": features})[0][0, :, 0]
        end = time.perf_counter()
        if output.shape != (2, 48000) or not np.isfinite(output).all():
            raise ModemError("invalid split decoder output")
        self.observation = {"path": "CPU proxy only", "front_seconds": middle - start,
                            "back_cpu_seconds": end - middle}
        return output * np.float32(segment.scale)


def decode(source: Path, destination: Path, model: Path, fallback: Path) -> dict:
    if os.path.lexists(destination):
        raise FileExistsError("prototype output already exists")
    with _input(source) as incoming:
        reader = Reader(incoming)
        decoder = ProxyDecoder(model, fallback)
        records = []
        start = time.perf_counter()
        with _output(destination) as out, wave.open(out, "wb") as writer:
            writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            result = stream(reader, decoder, lambda x: writer.writeframesraw(pcm_bytes(x)), records.append)
    return dict(result, execution="CPU proxy only", wall_seconds=time.perf_counter() - start,
                segments_detail=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("export")
    build.add_argument("output", type=Path)
    build.add_argument("--weights", type=Path, required=True)
    build.add_argument("--normalization", choices=("hybrid", "instance", "reduce"), default="hybrid")
    build.add_argument("--transpose", choices=("native", "conv"), default="native")
    run = commands.add_parser("proxy", help="CPU-only parity and split-cost measurement, never NPU")
    run.add_argument("input", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--model", type=Path, required=True)
    run.add_argument("--fallback", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = (export(args.weights, args.output, args.normalization, args.transpose) if args.command == "export"
                  else decode(args.input, args.output, args.model, args.fallback))
        print(json.dumps(result, sort_keys=True))
    except (ModemError, OSError, ImportError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
