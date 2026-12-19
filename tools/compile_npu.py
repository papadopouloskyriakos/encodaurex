"""Lower the static convolution candidate to a standalone TIM-VX compiler probe."""

import argparse
import hashlib
import json
import math
import os
import struct
import tempfile
from pathlib import Path

CPP_SAVE = '''#include <cerrno>
#include <fcntl.h>
#include <unistd.h>
void save_exclusive(const char* path, const char* data, size_t size) {
  int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (fd < 0) throw std::runtime_error("output exists or cannot be created");
  bool ok = true;
  size_t offset = 0;
  while (offset < size) {
    ssize_t count = write(fd, data + offset, size - offset);
    if (count < 0 && errno == EINTR) continue;
    if (count <= 0) { ok = false; break; }
    offset += size_t(count);
  }
  if (ok && fsync(fd)) ok = false;
  if (close(fd)) ok = false;
  if (!ok) { unlink(path); throw std::runtime_error("output write failed"); }
}
'''


def nbg_header(path: Path, expected_target: int = 0x1000003B) -> dict:
    with path.open("rb") as source:
        header = source.read(12)
    if len(header) != 12 or header[:4] != b"VPMN":
        raise ValueError("not a supported NBG header")
    version, target = struct.unpack_from("<II", header, 4)
    if target != expected_target:
        raise ValueError(f"NBG target mismatch, found {target:#x}, expected {expected_target:#x}")
    return {"nbg_version": hex(version), "target": hex(target), "bytes": path.stat().st_size,
            "scope": "header check only, use vendor nbinfo for operations and interface"}


def static_graph(raw):
    import onnx
    model = onnx.load_model_from_string(raw)
    if any(x.data_location == onnx.TensorProto.EXTERNAL for x in model.graph.initializer):
        raise ValueError("external tensor files are not supported")
    onnx.checker.check_model(model, full_check=True)
    if any(node.op_type == "Constant" for node in model.graph.node):
        import onnxruntime as ort
        with tempfile.TemporaryDirectory(prefix="npu-fold-") as temporary:
            output = Path(temporary) / "folded.onnx"
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
            options.optimized_model_filepath = str(output)
            ort.InferenceSession(raw, options, providers=["CPUExecutionProvider"])
            model = onnx.load(output)
    return onnx.shape_inference.infer_shapes(model, strict_mode=True)


def replay_source(dtype, input_shape, output_shape, input_bytes, output_bytes):
    def shape(values):
        return "{" + ",".join(map(str, reversed(values))) + "}"

    return '''#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>
#include "tim/vx/context.h"
#include "tim/vx/graph.h"
#include "tim/vx/tensor.h"
#include "tim/vx/ops/nbg.h"
''' + CPP_SAVE + '''
int main(int argc, char** argv) {
 try {
  if (argc < 3 || argc % 2 != 1) throw std::runtime_error("supply input/output pairs and NBG on stdin");
  std::vector<char> binary;
  char block[8192];
  while (std::cin.read(block, sizeof(block)) || std::cin.gcount()) {
    binary.insert(binary.end(), block, block + std::cin.gcount());
    if (binary.size() > 100000000) throw std::runtime_error("NBG too large");
  }
  if (!std::cin.eof() || binary.size() < 12 || std::string(binary.data(), 4) != "VPMN") throw std::runtime_error("invalid NBG input");
  uint32_t target = 0;
  for (int i = 0; i < 4; ++i) target |= uint32_t(uint8_t(binary[8+i])) << (8*i);
  if (target != 0x1000003B) throw std::runtime_error("NBG target mismatch");
  auto context = tim::vx::Context::Create();
  if (!context) throw std::runtime_error("context failed");
  auto graph = context->CreateGraph();
''' + f'''  auto input = graph->CreateTensor({{tim::vx::DataType::{dtype}, {shape(input_shape)}, tim::vx::TensorAttribute::INPUT}});
  auto output = graph->CreateTensor({{tim::vx::DataType::{dtype}, {shape(output_shape)}, tim::vx::TensorAttribute::OUTPUT}});
  graph->CreateOperation<tim::vx::ops::NBG>(binary.data(), 1, 1)->BindInputs({{input}}).BindOutputs({{output}});
  if (!graph->Compile()) throw std::runtime_error("NBG load failed");
  for (int pair = 1; pair < argc; pair += 2) {{
    std::ifstream source(argv[pair], std::ios::binary);
    std::vector<char> data({input_bytes});
    if (!source.read(data.data(), data.size()) || source.peek() != EOF) throw std::runtime_error("input size mismatch");
    if (!input->CopyDataToTensor(data.data()) || !graph->Run()) throw std::runtime_error("NBG execution failed");
    std::vector<char> result({output_bytes});
    if (!output->CopyDataFromTensor(result.data())) throw std::runtime_error("NBG output failed");
    save_exclusive(argv[pair + 1], result.data(), result.size());
    std::cout << "NBG_REPLAY_OUTPUT_BYTES " << result.size() << std::endl;
  }}
  return 0;
 }} catch (const std::exception& error) {{ std::cerr << error.what() << std::endl; return 1; }}
}}
'''


def lower(source: Path, destination: Path, precision: str = "float16",
          decompose_elu: bool = True, prefix: str = "", native_norm: bool = False) -> dict:
    import numpy as np
    import onnx
    from onnx import numpy_helper
    if os.path.lexists(destination):
        raise FileExistsError("compiler probe directory already exists")
    if precision not in ("float16", "float32"):
        raise ValueError("unsupported precision")
    with source.open("rb") as incoming:
        raw = incoming.read(100_000_001)
    if len(raw) > 100_000_000:
        raise ValueError("candidate graph too large")
    model = static_graph(raw)
    if len(model.graph.input) != 1 or len(model.graph.output) != 1:
        raise ValueError("expected one input and output")
    if prefix:
        outputs = {v.name: v for v in [*model.graph.value_info, *model.graph.output]}
        if prefix not in outputs:
            raise ValueError("unknown contiguous prefix output")
        nodes = []
        for node in model.graph.node:
            nodes.append(node)
            if prefix in node.output:
                break
        else:
            raise ValueError("prefix output has no producer")
        del model.graph.node[:]
        model.graph.node.extend(nodes)
        del model.graph.output[:]
        model.graph.output.append(outputs[prefix])
    fused = 0
    if native_norm:
        if __package__:
            from tools.npu_graph import fuse_normalization
        else:
            from npu_graph import fuse_normalization
        model, fused = fuse_normalization(model)
    shapes = {}
    for value in [*model.graph.input, *model.graph.value_info, *model.graph.output]:
        dims = [d.dim_value for d in value.type.tensor_type.shape.dim]
        if not dims or any(x <= 0 for x in dims):
            raise ValueError("compiler input needs fully static inferred shapes")
        shapes[value.name] = dims
    constants = {x.name: numpy_helper.to_array(x) for x in model.graph.initializer}
    names = {name: "t" + str(i) for i, name in enumerate(dict.fromkeys(
        [model.graph.input[0].name, *constants, *(n.output[0] for n in model.graph.node)]))}
    dtype = "FLOAT16" if precision == "float16" else "FLOAT32"
    numpy_type = "<f2" if precision == "float16" else "<f4"
    generated = []
    binaries = {}
    used = set()

    def values(items, kind="uint32_t"):
        return "std::vector<" + kind + ">{" + ",".join(map(str, items)) + "}"

    def array(items):
        return "std::array<uint32_t," + str(len(items)) + ">{" + ",".join(map(str, items)) + "}"

    def tensor(name, attribute="TRANSIENT", transpose=False, force_float32=False):
        if name in used:
            return names[name]
        used.add(name)
        variable = names[name]
        if name in constants:
            data = constants[name]
            if data.dtype.kind != "f":
                raise ValueError("nonfloating tensor reached compute graph")
            if transpose:
                data = data.transpose(1, 0, 2, 3)
            shape = list(data.shape) or [1]
            raw = data.astype("<f4" if force_float32 else numpy_type).tobytes()
            tensor_dtype = "FLOAT32" if force_float32 else dtype
            filename = variable + ".bin"
            binaries[filename] = raw
            generated.append(f'  auto {variable}_data = read_file("{filename}", {len(raw)});')
            generated.append(f'  auto {variable} = graph->CreateTensor({{tim::vx::DataType::{tensor_dtype}, '
                             f'{values(shape[::-1])}, tim::vx::TensorAttribute::CONSTANT}}, {variable}_data.data());')
        else:
            shape = shapes[name]
            generated.append(f'  auto {variable} = graph->CreateTensor({{tim::vx::DataType::{dtype}, '
                             f'{values(shape[::-1])}, tim::vx::TensorAttribute::{attribute}}});')
        return variable

    input_name = model.graph.input[0].name
    output_name = model.graph.output[0].name
    if shapes[input_name] != [1, 512, 1, 150] or (
            not prefix and shapes[output_name] != [1, 2, 1, 48000]):
        raise ValueError("expected the full static EnCodec suffix")
    tensor(input_name, "INPUT")
    for node in model.graph.node:
        if len(node.output) != 1:
            raise ValueError("multi-output nodes are not supported")
        attributes = {a.name: onnx.helper.get_attribute_value(a) for a in node.attribute}
        op = node.op_type
        arguments = ""
        inputs = list(node.input)
        if op in ("Conv", "ConvTranspose"):
            if attributes.get("group", 1) != 1 or attributes.get("dilations", [1, 1]) != [1, 1]:
                raise ValueError("unsupported convolution grouping")
            if any(attributes.get("pads", [0, 0, 0, 0])):
                raise ValueError("expected explicit padding")
            stride = attributes["strides"][::-1]
            kernel = attributes["kernel_shape"][::-1]
            if op == "ConvTranspose":
                op = "DeConv2d"
                arguments = f'{shapes[node.output[0]][1]}, tim::vx::PadType::VALID, {array(kernel)}, {array(stride)}, {array([0,0])}'
                tensor(inputs[1], transpose=True)
            else:
                op = "Conv2d"
                arguments = f'tim::vx::PadType::VALID, {array(stride)}, {array([1,1])}'
        elif op == "EAGroupNorm":
            arguments = str(float(attributes["epsilon"])) + "f"
            tensor(inputs[1], force_float32=True)
        elif op == "ReduceMean":
            rank = len(shapes[inputs[0]])
            axes = [rank - 1 - x for x in attributes["axes"]]
            arguments = values(axes, "int32_t") + ", true"
            if attributes.get("keepdims", 1) != 1:
                raise ValueError("expected preserved reduction dimensions")
        elif op == "InstanceNormalization":
            arguments = str(float(attributes.get("epsilon", 1e-5))) + "f"
            inputs = [inputs[0], inputs[2], inputs[1]]
        elif op == "Reshape":
            arguments = values(shapes[node.output[0]][::-1])
            inputs = inputs[:1]
        elif op == "Transpose":
            rank = len(shapes[inputs[0]])
            permutation = attributes.get("perm", list(reversed(range(rank))))
            if sorted(permutation) != list(range(rank)):
                raise ValueError("invalid tensor permutation")
            arguments = values([rank - 1 - axis for axis in reversed(permutation)])
        elif op == "Pad":
            mode = attributes.get("mode", b"constant")
            if mode not in (b"reflect", b"constant"):
                raise ValueError("unsupported padding")
            if mode == b"constant" and len(inputs) > 2 and inputs[2] and constants[inputs[2]].item() != 0:
                raise ValueError("expected zero padding")
            pads = constants[inputs[1]].tolist()
            n = len(pads) // 2
            arguments = values(pads[:n][::-1]) + ", " + values(pads[n:][::-1])
            arguments += ", 0, tim::vx::ops::Pad::PAD_MODE_" + ("REFLECT" if mode == b"reflect" else "CONSTANT")
            inputs = inputs[:1]
        elif op == "Slice":
            shape = shapes[inputs[0]]
            start = [0] * len(shape)
            for value, axis, step in zip(constants[inputs[1]], constants[inputs[3]], constants[inputs[4]]):
                if step != 1:
                    raise ValueError("nonunit slice step")
                start[int(axis)] = int(value)
            arguments = f'{len(shape)}, {values(start[::-1], "int32_t")}, {values(shapes[node.output[0]][::-1], "int32_t")}'
            inputs = inputs[:1]
        elif op == "Elu":
            if decompose_elu:
                if attributes.get("alpha", 1) != 1:
                    raise ValueError("expected unit ELU alpha")
                x = tensor(inputs[0])
                handles = []
                for suffix in ("positive", "negative", "exponent", "minus_one", "one"):
                    name = node.output[0] + "/elu/" + suffix
                    names[name] = "e" + str(len(names))
                    shapes[name] = shapes[node.output[0]]
                    if suffix == "one":
                        constants[name] = np.array([1.0], np.float32)
                    handles.append(tensor(name))
                pos, neg, exp, minus, one = handles
                out = tensor(node.output[0], "OUTPUT" if node.output[0] == output_name else "TRANSIENT")
                for kind, args, result in (("Relu", [x], pos), ("Sub", [x, pos], neg),
                                           ("Exp", [neg], exp), ("Sub", [exp, one], minus),
                                           ("Add", [pos, minus], out)):
                    generated.append(f'  graph->CreateOperation<tim::vx::ops::{kind}>()->BindInputs('
                                     + "{" + ",".join(args) + "}).BindOutputs({" + result + "});")
                continue
            arguments = str(float(attributes.get("alpha", 1))) + "f"
        elif op == "Mul":
            op, arguments = "Multiply", "1.0f"
        elif op in ("Sub", "Add", "Div", "Sqrt"):
            op = {"Sub": "Sub", "Add": "Add", "Div": "Div", "Sqrt": "Sqrt"}[op]
        else:
            raise ValueError("unsupported operator " + op)
        handles = [tensor(name) for name in inputs]
        out = tensor(node.output[0], "OUTPUT" if node.output[0] == output_name else "TRANSIENT")
        generated.append(f'  graph->CreateOperation<tim::vx::ops::{op}>({arguments})->BindInputs('
                         + "{" + ",".join(handles) + "}).BindOutputs({" + out + "});")
    element_bytes = np.dtype(numpy_type).itemsize
    input_bytes = math.prod(shapes[input_name]) * element_bytes
    output_bytes = math.prod(shapes[output_name]) * element_bytes
    headers = ["context", "graph", "tensor", "ops/activations", "ops/conv2d", "ops/deconv",
               "ops/reduce", "ops/pad", "ops/slice", "ops/elementwise", "ops/simple_operations",
               "ops/reshape", "ops/instancenormalization", "ops/transpose"]
    program = '#include <cstdint>\n#include <fstream>\n#include <iostream>\n#include <stdexcept>\n#include <vector>\n'
    program += "".join(f'#include "tim/vx/{h}.h"\n' for h in headers)
    if fused:
        program += '''#include "builtin_op_impl.h"
#include "vsi_nn_pub.h"
namespace tim { namespace vx { namespace ops {
class EAGroupNorm : public BuiltinOp {
  float epsilon_;
 public:
  EAGroupNorm(Graph* graph, float epsilon)
      : BuiltinOp(graph, VSI_NN_OP_GROUP_NORM, 3, 1, DataLayout::WHCN), epsilon_(epsilon) {
    impl()->node()->nn_param.groupnorm.eps = epsilon;
    impl()->node()->nn_param.groupnorm.group_num = 1;
  }
  std::shared_ptr<Operation> Clone(std::shared_ptr<Graph>& graph) const override {
    return graph->CreateOperation<EAGroupNorm>(epsilon_);
  }
};
}}}
'''
    program += CPP_SAVE
    program += '''
std::vector<char> read_file(const char* path, size_t size) {
  std::ifstream input(path, std::ios::binary);
  std::vector<char> data(size);
  if (!input.read(data.data(), size) || input.peek() != EOF) throw std::runtime_error("input size mismatch");
  return data;
}
int main(int argc, char** argv) {
 try {
  if (argc % 2 != 1) throw std::runtime_error("supply input/output pairs");
  auto context = tim::vx::Context::Create();
  if (!context) throw std::runtime_error("context failed");
  auto graph = context->CreateGraph();
'''
    program += "\n".join(generated) + "\n"
    program += '''  size_t size = 0;
  if (!graph->CompileToBinary(nullptr, &size) || !size || size > 100000000) throw std::runtime_error("vendor compile failed");
  std::vector<char> binary(size);
  if (!graph->CompileToBinary(binary.data(), &size)) throw std::runtime_error("binary export failed");
  if (size > binary.size()) throw std::runtime_error("binary grew after size query");
  save_exclusive("candidate.nb", binary.data(), size);
  std::cout << "VENDOR_COMPILED_BYTES " << size << std::endl;
  if (size < 12 || std::string(binary.data(), 4) != "VPMN") throw std::runtime_error("invalid NBG header");
  uint32_t target = 0;
  for (int i = 0; i < 4; ++i) target |= uint32_t(uint8_t(binary[8+i])) << (8*i);
  std::cout << "NBG_TARGET 0x" << std::hex << target << std::dec << std::endl;
  if (target != 0x1000003B) throw std::runtime_error("NBG is not the A733 target, simulator run refused");
'''
    program += f'''  for (int pair = 1; pair < argc; pair += 2) {{
    auto input = read_file(argv[pair], {input_bytes});
    if (!{names[input_name]}->CopyDataToTensor(input.data())) throw std::runtime_error("input copy failed");
    if (!graph->Run()) throw std::runtime_error("simulator run failed");
    std::vector<char> result({output_bytes});
    if (!{names[output_name]}->CopyDataFromTensor(result.data())) throw std::runtime_error("output copy failed");
    save_exclusive(argv[pair + 1], result.data(), result.size());
    std::cout << "SIMULATOR_OUTPUT_BYTES " << result.size() << std::endl;
  }}
  return 0;
 }} catch (const std::exception& error) {{ std::cerr << error.what() << std::endl; return 1; }}
}}
'''
    destination.mkdir(mode=0o700)
    for name, data in binaries.items():
        (destination / name).write_bytes(data)
    (destination / "candidate.cc").write_text(program)
    (destination / "replay.cc").write_text(replay_source(dtype, shapes[input_name], shapes[output_name],
                                                       input_bytes, output_bytes))
    result = {"precision": precision, "nodes": len(model.graph.node), "constants": len(binaries),
              "source_sha256": hashlib.sha256(raw).hexdigest(),
              "input_bytes": input_bytes, "output_bytes": output_bytes,
              "decompose_elu": decompose_elu, "prefix": prefix or None,
              "native_group_normalizations": fused,
              "input_shape": shapes[input_name], "output_shape": shapes[output_name],
              "status": "source generated, not compiled or hardware validated"}
    (destination / "lowering.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--precision", choices=("float16", "float32"), default="float16")
    parser.add_argument("--native-elu", action="store_true")
    parser.add_argument("--prefix", default="", help="stop at this exact inferred tensor name")
    parser.add_argument("--native-norm", action="store_true")
    args = parser.parse_args()
    print(json.dumps(lower(args.graph, args.output, args.precision, not args.native_elu, args.prefix, args.native_norm)))
