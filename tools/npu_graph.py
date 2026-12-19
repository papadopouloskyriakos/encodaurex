"""Checked graph transformations for private static decoder experiments."""

import copy
import argparse
import hashlib
import json
import math
import shutil
from pathlib import Path

STAGES = {"stage2": "/7/Add_output_0", "stage3": "/10/Add_output_0"}


def fuse_normalization(model):
    """Replace exact one-group reshape/instance/affine patterns for lowering."""
    import numpy as np
    import onnx
    from onnx import numpy_helper
    result = copy.deepcopy(model)
    constants = {v.name: numpy_helper.to_array(v) for v in result.graph.initializer}
    shapes = {v.name: [d.dim_value for d in v.type.tensor_type.shape.dim]
              for v in [*result.graph.input, *result.graph.value_info, *result.graph.output]}
    users = {}
    for node in result.graph.node:
        for name in node.input:
            users[name] = users.get(name, 0) + 1
    nodes = list(result.graph.node)
    rebuilt = []
    count = index = 0
    while index < len(nodes):
        group = nodes[index:index + 5]
        if [n.op_type for n in group] != ["Reshape", "InstanceNormalization", "Reshape", "Mul", "Add"]:
            rebuilt.append(nodes[index])
            index += 1
            continue
        first, norm, restore, mul, add = group
        original = shapes[first.input[0]]
        shape = shapes[add.output[0]]
        valid = (len(shape) == 4 and shape[0] == 1 and shape[2] == 1
                 and len(original) == 4 and original[:2] == shape[:2]
                 and original[2] * original[3] == shape[3]
                 and all(n.input[0] == p.output[0] for p, n in zip(group, group[1:]))
                 and all(users[n.output[0]] == 1 for n in group[:-1])
                 and shapes[norm.input[0]][:2] == [1, 1]
                 and len(shapes[norm.input[0]]) == 4
                 and math.prod(shapes[norm.input[0]]) == math.prod(shape)
                 and shapes[add.output[0]] == shape
                 and np.all(constants[norm.input[1]] == 1)
                 and np.all(constants[norm.input[2]] == 0)
                 and constants[mul.input[1]].shape == (1, shape[1], 1, 1)
                 and constants[add.input[1]].shape == (1, shape[1], 1, 1))
        if not valid:
            raise ValueError("normalization fusion contract mismatch")
        attributes = {a.name: onnx.helper.get_attribute_value(a) for a in norm.attribute}
        parameters = []
        for label, source in (("bias", add.input[1]), ("scale", mul.input[1])):
            name = add.output[0] + "/fused_" + label
            if name in constants:
                raise ValueError("fused tensor name collision")
            result.graph.initializer.append(numpy_helper.from_array(constants[source].reshape(-1), name))
            parameters.append(name)
        source = first.input[0]
        if original != shape:
            source = add.output[0] + "/fused_input"
            target = source + "/shape"
            result.graph.initializer.append(numpy_helper.from_array(np.array(shape, np.int64), target))
            result.graph.value_info.append(onnx.helper.make_tensor_value_info(source, onnx.TensorProto.FLOAT, shape))
            rebuilt.append(onnx.helper.make_node("Reshape", [first.input[0], target], [source]))
        rebuilt.append(onnx.helper.make_node("EAGroupNorm", [source, *parameters],
                                            [add.output[0]], name=norm.name + "/fused",
                                            epsilon=float(attributes.get("epsilon", 1e-5))))
        count += 1
        index += 5
    del result.graph.node[:]
    result.graph.node.extend(rebuilt)
    if not count:
        raise ValueError("no exact normalization patterns found")
    return result, count


def partition(model, boundary):
    """Split at one tensor only when it is the entire live activation boundary."""
    import onnx
    nodes = list(model.graph.node)
    split = next((i + 1 for i, n in enumerate(nodes) if boundary in n.output), None)
    if split is None or split == len(nodes):
        raise ValueError("unknown or terminal split boundary")
    constants = {v.name for v in model.graph.initializer}
    before = {name for n in nodes[:split] for name in n.output} | {v.name for v in model.graph.input}
    needed = {name for n in nodes[split:] for name in n.input}
    if (before & needed) - constants != {boundary}:
        raise ValueError("partition crosses additional live activations")
    info = {v.name: v for v in [*model.graph.value_info, *model.graph.input, *model.graph.output]}
    if boundary not in info:
        raise ValueError("split boundary lacks static shape")
    outputs = []
    for chosen, inputs, ends in ((nodes[:split], list(model.graph.input), [info[boundary]]),
                                (nodes[split:], [info[boundary]], list(model.graph.output))):
        result = copy.deepcopy(model)
        required = {name for n in chosen for name in n.input}
        tensors = [v for v in model.graph.initializer if v.name in required]
        for field, values in (("node", chosen), ("input", inputs), ("output", ends), ("initializer", tensors)):
            del getattr(result.graph, field)[:]
            getattr(result.graph, field).extend(values)
        onnx.checker.check_model(result, full_check=True)
        outputs.append(result)
    return tuple(outputs)


def export(split: Path, stage: str, destination: Path, nbg: Path = None, dfp13: bool = False):
    """Export a single-cut partition or a hash-bound private runtime bundle."""
    from encodaurex.accelerator import BOUNDARIES, CONTRACT, read_candidate
    from encodaurex.codec import WEIGHT_SHA256
    from encodaurex.npu import read_split
    from encodaurex.viplite import check_nbg
    from tools.compile_npu import static_graph
    raw = read_split(split)["back.onnx"]
    if stage == "full":
        if nbg is None or not dfp13:
            raise ValueError("full candidate requires an explicitly selected DFP13 binary")
        shape = BOUNDARIES[stage]
        payloads = {}
    else:
        if dfp13:
            raise ValueError("DFP13 is supported only at the full output")
        front, back = partition(static_graph(raw), STAGES[stage])
        shape = [d.dim_value for d in back.graph.input[0].type.tensor_type.shape.dim]
        payloads = {"prefix.onnx": front.SerializeToString(), "remainder.onnx": back.SerializeToString()}
    if shape != BOUNDARIES[stage]:
        raise ValueError("unexpected split interface")
    if nbg is not None:
        with nbg.open("rb") as source:
            binary = source.read(100_000_001)
        if len(binary) > 100_000_000:
            raise ValueError("NBG is too large")
        check_nbg(binary)
        payloads.pop("prefix.onnx", None)
        payloads["network.nb"] = binary
    meta = {"contract": CONTRACT, "stage": stage, "source_sha256": hashlib.sha256(raw).hexdigest(),
            "checkpoint_sha256": WEIGHT_SHA256, "input_shape": [1, 512, 1, 150],
            "output_shape": shape, "interface_dtype": "float16-to-dfp13" if dfp13 else "float16", "target": "0x1000003b",
            "files": {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                      for name, data in payloads.items()}}
    if dfp13:
        meta["output_fractional_bits"] = 13
    destination.mkdir(mode=0o700)
    try:
        for name, data in payloads.items():
            with (destination / name).open("xb") as output:
                output.write(data)
        with (destination / "manifest.json").open("x") as output:
            output.write(json.dumps(meta, indent=2) + "\n")
        if nbg is not None:
            read_candidate(destination, raw)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", type=Path)
    parser.add_argument("stage", choices=(*STAGES, "full"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--nbg", type=Path, help="package a previously validated compiled partition")
    parser.add_argument("--dfp13", action="store_true", help="explicit full-output INT16 with 13 fractional bits")
    args = parser.parse_args()
    print(json.dumps(export(args.split, args.stage, args.output, args.nbg, args.dfp13)))


if __name__ == "__main__":
    main()
