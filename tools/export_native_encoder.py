"""Prepare an optional native encoder graph from a verified local checkpoint."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

import numpy as np
import onnxruntime as ort
import torch
from torch import nn
from encodec.modules.conv import SConv1d

from encodaurex.codec import WEIGHT_SHA256, load_audio, load_model, music_file


class DynamicPadding(nn.Module):
    def __init__(self, source):
        super().__init__()
        if source.causal or source.pad_mode != 'reflect':
            raise ValueError('unexpected encoder convolution')
        self.conv = source.conv
        kernel = self.conv.conv
        self.stride = kernel.stride[0]
        padding = (kernel.kernel_size[0]-1)*kernel.dilation[0] - (self.stride-1)
        self.right = padding//2
        self.left = padding - self.right

    def forward(self, audio):
        length = torch._shape_as_tensor(audio)[2]
        extra = (-length) % self.stride
        right = self.right + extra
        left = torch.full_like(right, self.left)
        extended = torch.maximum(length, torch.maximum(left, right) + 1)
        positions = torch.arange(-self.left, length + right)
        reflected = torch.abs(positions)
        reflected = torch.where(reflected < extended, reflected, 2*extended-2-reflected)
        return self.conv(audio.index_select(2, torch.minimum(reflected, length-1)) * (reflected < length))


class PopulationNorm(nn.Module):
    def __init__(self, source):
        super().__init__()
        if source.num_groups != 1:
            raise ValueError('unexpected encoder group normalization')
        self.weight = source.weight
        self.bias = source.bias
        self.eps = source.eps

    def forward(self, features):
        precise = features.double()
        centered = precise - precise.mean(dim=(1, 2), keepdim=True)
        variance = centered.square().mean(dim=(1, 2), keepdim=True)
        normalized = (centered / (variance + self.eps).sqrt()).float()
        return normalized * self.weight[None, :, None] + self.bias[None, :, None]


def replace_padding(module):
    for name, child in tuple(module.named_children()):
        if isinstance(child, SConv1d):
            replacement = DynamicPadding(child)
            replace_padding(replacement)
            setattr(module, name, replacement)
        elif isinstance(child, nn.GroupNorm):
            setattr(module, name, PopulationNorm(child))
        else:
            replace_padding(child)


class Encoder(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.encoder = model.encoder
        self.books = nn.ParameterList([nn.Parameter(layer._codebook.embed.detach(), requires_grad=False)
                                       for layer in model.quantizer.vq.layers[:4]])
        replace_padding(self.encoder)

    def forward(self, audio):
        scale = audio.mean(dim=1, keepdim=True).double().square().mean().sqrt().float() + 1e-8
        residual = self.encoder(audio / scale)[0].transpose(0, 1)
        codes = []
        for book in self.books:
            precise = residual.double()
            centroids = book.double()
            distances = precise.square().sum(1, keepdim=True) - 2*precise @ centroids.t() + centroids.square().sum(1)
            code = distances.argmin(dim=1)
            codes.append(code)
            residual = residual - book.index_select(0, code)
        return torch.stack(codes).unsqueeze(0), scale.reshape(1)


def export(weights, destination):
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    reference, _ = load_model(weights)
    reference.set_target_bandwidth(6)
    for module in reference.modules():
        if hasattr(module, 'weight_g'):
            torch.nn.utils.remove_weight_norm(module)
    cases = []
    rng = torch.Generator().manual_seed(48)
    with torch.inference_mode():
        for length in (1, 19, 319, 320, 481, 1937, 47520, 48000):
            audio = torch.randn(1, 2, length, generator=rng)*.08
            codes, scale = reference._encode_frame(audio)
            cases.append((audio, codes.numpy(), scale.numpy()))
        with tempfile.TemporaryDirectory() as fixture_dir:
            fixture = Path(fixture_dir) / 'music.wav'
            music_file(fixture, 1)
            audio = load_audio(fixture)[None]
            codes, scale = reference._encode_frame(audio)
            cases.append((audio, codes.numpy(), scale.numpy()))
        wrapper = Encoder(reference).eval()
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            path = Path(tmp)/'encoder.onnx'
            torch.onnx.export(wrapper, (cases[-1][0],), str(path), dynamo=False, opset_version=17,
                              input_names=['audio'], output_names=['codes','scale'],
                              dynamic_axes={'audio':{2:'samples'},'codes':{2:'tokens'}})
            options = ort.SessionOptions();options.intra_op_num_threads=1;options.inter_op_num_threads=1
            session=ort.InferenceSession(str(path), sess_options=options, providers=['CPUExecutionProvider'])
            for audio,codes,scale in cases:
                actual,level=session.run(None,{'audio':audio.numpy()})
                if not np.array_equal(actual,codes) or not np.allclose(level.ravel(),scale.ravel(),rtol=2e-5):
                    raise ValueError(f'encoder parity failed for {audio.shape[-1]} samples')
            manifest={'contract':'encodaurex-48khz-encoder-fp32-v1','checkpoint_sha256':WEIGHT_SHA256,
                      'graph_bytes':path.stat().st_size,'graph_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                      'parity_samples':[item[0].shape[-1] for item in cases],
                      'music_regression_verified':True}
            (Path(tmp)/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
            destination.mkdir(mode=0o700)
            for name in ('encoder.onnx','manifest.json'):
                os.link(Path(tmp)/name,destination/name)
            print(json.dumps(manifest))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('weights',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args();export(args.weights,args.output)
