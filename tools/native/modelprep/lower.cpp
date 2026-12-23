#include "lower.hpp"
#include "probe.hpp"
#include <fcntl.h>
#include <numeric>
#include <onnxruntime_float16.h>
#include <set>
#include <sstream>
#include <unistd.h>

namespace ea::model {
namespace {
using Tensor = onnx::TensorProto;
using Node = onnx::NodeProto;
using Name = std::string;
using Names = std::vector<Name>;
using Attributes = std::map<Name, onnx::AttributeProto>;
Shape reverse(Shape values) {
  std::reverse(values.begin(), values.end());
  return values;
}
size_t count(const Shape &shape) {
  size_t size = 1;
  for (auto extent : shape) {
    require(extent > 0 && extent <= 100'000'000 &&
                size <= 100'000'000 / size_t(extent),
            "tensor exceeds probe limit");
    size *= extent;
  }
  return size;
}
Name list(const Shape &values, const Name &type = "") {
  std::ostringstream result;
  result << type << "{";
  for (size_t index = 0; index < values.size(); ++index) {
    if (index)
      result << ',';
    result << values[index];
  }
  result << "}";
  return result.str();
}
Name vector(const Shape &values, bool signed_cells = false) {
  return list(values,
              signed_cells ? "std::vector<int32_t>" : "std::vector<uint32_t>");
}
std::string identifier(const Bytes &data) {
  std::string value;
  for (auto byte : digest(data)) {
    value += "0123456789abcdef"[byte >> 4];
    value += "0123456789abcdef"[byte & 15];
  }
  return value;
}
template <typename Value> void write(const Path &path, const Value &data) {
  Output file(path);
  file.write(data.data(), data.size() * sizeof(data[0]));
  file.commit();
}
void save_string(std::string &data, const void *value, size_t size) {
  data.append(static_cast<const char *>(value), size);
}
struct Half : onnxruntime_float16::Float16Impl<Half> {
  explicit Half(float value) { val = ToUint16Impl(value); }
};
template <typename Value> std::vector<Value> tensor_data(const Tensor &tensor) {
  auto elements = count({tensor.dims().begin(), tensor.dims().end()});
  std::vector<Value> result;
  require(tensor.data_type() ==
              (std::is_same_v<Value, float> ? Tensor::FLOAT : Tensor::INT64),
          "unexpected constant data type");
  if (!tensor.raw_data().empty()) {
    require(tensor.raw_data().size() == elements * sizeof(Value),
            "invalid constant size");
    result.resize(elements);
    memcpy(result.data(), tensor.raw_data().data(), tensor.raw_data().size());
  } else if constexpr (std::is_same_v<Value, float>)
    result.assign(tensor.float_data().begin(), tensor.float_data().end());
  else
    result.assign(tensor.int64_data().begin(), tensor.int64_data().end());
  require(result.size() == elements, "wrong constant element count");
  return result;
}
Name literal(float value) {
  require(std::isfinite(value), "unsupported nonfinite scalar");
  std::ostringstream out;
  out << std::scientific << std::setprecision(9) << value << 'f';
  return out.str();
}
struct Source {
  std::map<Name, Shape> shapes;
  std::map<Name, Tensor> constants;
  std::map<Name, Name> variables;
  std::map<Name, Name> files;
  Name dtype;
  std::ostringstream code;
  std::string input, output;
  Source(bool half, const Name &first, const Name &last)
      : dtype(half ? "FLOAT16" : "FLOAT32"), input(first), output(last) {}
  Name declare(const Name &label, bool transposed = false, bool f32 = false) {
    if (variables.contains(label))
      return variables.at(label);
    auto id = Name("t").append(std::to_string(variables.size()));
    variables[label] = id;
    auto dims = shapes.at(label);
    Name attribute = label == input    ? "INPUT"
                     : label == output ? "OUTPUT"
                                       : "TRANSIENT",
         format = dtype, arg;
    if (constants.contains(label)) {
      auto &source = constants.at(label);
      auto values = tensor_data<float>(source);
      if (dims.empty())
        dims = {1};
      if (transposed) {
        require(dims.size() == 4, "expected transpose filters");
        auto reordered = values;
        size_t step = dims[2] * dims[3];
        for (int64_t row = 0; row < dims[0]; ++row)
          for (int64_t column = 0; column < dims[1]; ++column)
            std::copy_n(values.begin() + (row * dims[1] + column) * step, step,
                        reordered.begin() + (column * dims[0] + row) * step);
        values = std::move(reordered);
        std::swap(dims[0], dims[1]);
      }
      auto &buffer = files[id + ".bin"];
      if (f32 || dtype == "FLOAT32") {
        save_string(buffer, values.data(), values.size() * 4);
        format = "FLOAT32";
      } else {
        buffer.reserve(values.size() * 2);
        for (auto number : values) {
          uint16_t narrowed = Half(number).val;
          save_string(buffer, &narrowed, 2);
        }
      }
      attribute = "CONSTANT";
      code << "auto " << id << "_data=read_file(\"" << id << ".bin\","
           << buffer.size() << ");\n";
      arg = "," + id + "_data.data()";
    }
    code << "auto " << id << "=graph->CreateTensor({DataType::" << format << ","
         << vector(reverse(dims)) << ",TensorAttribute::" << attribute << "}"
         << arg << ");\n";
    return id;
  }
  void bind(const Name &type, const Name &args, const Names &inputs,
            const Name &out) {
    Names vars;
    for (const auto &name : inputs)
      vars.push_back(declare(name));
    auto dest = declare(out);
    code << "graph->CreateOperation<ops::" << type << ">(" << args
         << ")->BindInputs({";
    for (size_t index = 0; index < vars.size(); ++index) {
      if (index)
        code << ',';
      code << vars[index];
    }
    code << "}).BindOutputs({" << dest << "});\n";
  }
  void constant(const Name &name, Shape dims, std::vector<float> values) {
    require(!shapes.contains(name) && count(dims) == values.size(),
            "constant name collision or bad shape");
    auto &tensor = constants[name];
    for (auto dim : dims)
      tensor.add_dims(dim);
    tensor.set_data_type(Tensor::FLOAT);
    tensor.set_raw_data(values.data(), values.size() * 4);
    shapes[name] = dims;
  }
  void operation(const Node &node, bool native_elu) {
    auto type = node.op_type();
    require(node.domain().empty() && node.output_size() == 1,
            "unsupported operator domain or output count");
    Name args, out = node.output(0);
    Names inputs{node.input().begin(), node.input().end()};
    Attributes attrs;
    for (const auto &attr : node.attribute())
      attrs.emplace(attr.name(), attr);
    auto ints = [&](Name key, Shape fallback) {
      if (!attrs.contains(key))
        return fallback;
      auto &values = attrs.at(key).ints();
      return Shape(values.begin(), values.end());
    };
    auto integer = [&](Name key, int64_t fallback) {
      return attrs.contains(key) ? attrs.at(key).i() : fallback;
    };
    auto real = [&](Name key, float fallback) {
      return attrs.contains(key) ? attrs.at(key).f() : fallback;
    };
    auto data = [&](size_t index) {
      return tensor_data<int64_t>(constants.at(inputs.at(index)));
    };
    auto axes = [&](Shape values, int rank) {
      for (auto &axis : values) {
        if (axis < 0)
          axis += rank;
        require(axis >= 0 && axis < rank, "invalid axis");
        axis = rank - 1 - axis;
      }
      return values;
    };
    int rank = shapes.at(inputs.at(0)).size();
    if (type == "Conv" || type == "ConvTranspose") {
      auto strides = reverse(ints("strides", {1, 1}));
      auto kernel = reverse(ints("kernel_shape", {}));
      require(integer("group", 1) == 1 &&
                  ints("dilations", {1, 1}) == Shape{1, 1} &&
                  ints("pads", {0, 0, 0, 0}) == Shape{0, 0, 0, 0} &&
                  strides.size() == 2 && kernel.size() == 2,
              "unsupported convolution");
      if (type == "ConvTranspose") {
        type = "DeConv2d";
        args = std::to_string(shapes.at(out).at(1)) + ",PadType::VALID," +
               list(kernel, "std::array<uint32_t,2>") + "," +
               list(strides, "std::array<uint32_t,2>") +
               ",std::array<uint32_t,2>{0,0}";
        declare(inputs.at(1), true);
      } else {
        type = "Conv2d";
        args = "PadType::VALID," + list(strides, "std::array<uint32_t,2>") +
               ",std::array<uint32_t,2>{1,1}";
      }
    } else if (type == "ReduceMean") {
      require(integer("keepdims", 1) == 1,
              "expected preserved reduction dimensions");
      args = vector(axes(ints("axes", {}), rank), true) + ",true";
    } else if (type == "InstanceNormalization") {
      args = literal(real("epsilon", 1e-5f));
      require(inputs.size() == 3, "invalid normalization");
      std::swap(inputs[1], inputs[2]);
    } else if (type == "Reshape") {
      args = vector(reverse(shapes.at(out)));
      inputs.resize(1);
    } else if (type == "Transpose") {
      Shape perm(rank);
      std::iota(perm.rbegin(), perm.rend(), 0);
      perm = ints("perm", perm);
      require(int(perm.size()) == rank &&
                  std::set<int64_t>(perm.begin(), perm.end()).size() ==
                      perm.size(),
              "invalid permutation");
      args = vector(axes(reverse(perm), rank));
    } else if (type == "Pad") {
      auto pads = data(1);
      auto mode = attrs.contains("mode") ? attrs.at("mode").s() : "constant";
      require((mode == "constant" || mode == "reflect") &&
                  pads.size() == size_t(2 * rank) &&
                  std::all_of(pads.begin(), pads.end(),
                              [](auto item) { return item >= 0; }),
              "unsupported padding");
      if (inputs.size() > 2 && !inputs[2].empty())
        require(tensor_data<float>(constants.at(inputs[2])) ==
                    std::vector<float>{0.f},
                "expected zero fill");
      args = vector(reverse({pads.begin(), pads.begin() + rank})) + "," +
             vector(reverse({pads.begin() + rank, pads.end()})) +
             ",0,ops::Pad::PAD_MODE_" +
             (mode == "reflect" ? "REFLECT" : "CONSTANT");
      inputs.resize(1);
    } else if (type == "Slice") {
      auto starts = data(1), slice_axes = data(3), steps = data(4);
      require(starts.size() == slice_axes.size() &&
                  starts.size() == steps.size(),
              "invalid crop");
      Shape offset(rank);
      for (size_t index = 0; index < starts.size(); ++index) {
        require(steps[index] == 1 && starts[index] >= 0 &&
                    slice_axes[index] >= 0 && slice_axes[index] < rank,
                "invalid slice step or offset");
        offset[slice_axes[index]] = starts[index];
      }
      args = std::to_string(rank) + "," + vector(reverse(offset), true) + "," +
             vector(reverse(shapes.at(out)), true);
      inputs.resize(1);
    } else if (type == "Elu") {
      auto alpha = real("alpha", 1);
      if (!native_elu) {
        require(alpha == 1.f, "expected unit ELU alpha");
        Names names;
        for (auto suffix : {"pos", "neg", "exp", "minus", "one"}) {
          Name name = out + "/ea/" + suffix;
          require(!shapes.contains(name), "ELU tensor name collision");
          if (std::string_view(suffix) == "one")
            constant(name, {1}, {1});
          else
            shapes[name] = shapes.at(out);
          names.push_back(name);
        }
        bind("Relu", "", inputs, names[0]);
        bind("Sub", "", {inputs[0], names[0]}, names[1]);
        bind("Exp", "", {names[1]}, names[2]);
        bind("Sub", "", {names[2], names[4]}, names[3]);
        bind("Add", "", {names[0], names[3]}, out);
        return;
      }
      args = literal(alpha);
    } else if (type == "Mul") {
      type = "Multiply";
      args = "1.0f";
    } else
      require(type == "Sub" || type == "Add" || type == "Div" || type == "Sqrt",
              "unsupported operator " + type);
    bind(type, args, inputs, out);
  }
  bool fuse(const onnx::GraphProto &net, int first, int end,
            const std::map<Name, int> &users) {
    if (first + 5 > end)
      return false;
    std::array<Name, 5> types = {"Reshape", "InstanceNormalization", "Reshape",
                                 "Mul", "Add"};
    for (int index = 0; index < 5; ++index)
      if (net.node(first + index).op_type() != types[index])
        return false;
    for (int index = 0; index < 5; ++index) {
      const auto &node = net.node(first + index);
      require(node.output_size() == 1 &&
                  node.input_size() == (index == 1 ? 3 : 2),
              "wrong normalization arity");
      if (index)
        require(node.input(0) == net.node(first + index - 1).output(0),
                "not a normalization chain");
      if (index != 4)
        require(users.at(node.output(0)) == 1,
                "shared activation in normalization");
    }
    const auto &norm = net.node(first + 1), &mul = net.node(first + 3),
               &add = net.node(first + 4);
    auto input = net.node(first).input(0), out = add.output(0);
    auto original = shapes.at(input), dims = shapes.at(out),
         flat = shapes.at(norm.input(0));
    require(dims.size() == 4 && dims[0] == 1 && dims[2] == 1 &&
                original.size() == 4 && original[0] == 1 &&
                original[1] == dims[1] && count(original) == count(dims) &&
                flat.size() == 4 && flat[0] == 1 && flat[1] == 1 &&
                count(flat) == count(dims),
            "normalization fusion shape mismatch");
    require(tensor_data<float>(constants.at(norm.input(1))) ==
                    std::vector<float>{1.f} &&
                tensor_data<float>(constants.at(norm.input(2))) ==
                    std::vector<float>{0.f},
            "normalization expected unit scale and zero bias");
    require(shapes.at(mul.input(1)) == Shape{1, dims[1], 1, 1} &&
                shapes.at(add.input(1)) == Shape{1, dims[1], 1, 1},
            "unexpected affine parameters");
    Name bias = out + "/fused_bias", scale = out + "/fused_scale";
    constant(bias, {dims[1]}, tensor_data<float>(constants.at(add.input(1))));
    constant(scale, {dims[1]}, tensor_data<float>(constants.at(mul.input(1))));
    declare(bias, false, true);
    if (dims != original) {
      Name reshaped = out + "/fused_input";
      require(!shapes.contains(reshaped), "fused name collision");
      shapes[reshaped] = dims;
      bind("Reshape", vector(reverse(dims)), {input}, reshaped);
      input = reshaped;
    }
    float epsilon = 1e-5f;
    for (auto &attr : norm.attribute())
      if (attr.name() == "epsilon")
        epsilon = attr.f();
    bind("EAGroupNorm", literal(epsilon), {input, bias, scale}, out);
    return true;
  }
};
} // namespace
Json lower(int argc, char **argv) {
  require(argc >= 3,
          "usage: encodaurex-partition lower GRAPH NEW_DIRECTORY [--precision "
          "float16|float32] [--prefix NAME] [--native-elu] [--native-norm]");
  Path destination = argv[2];
  require(std::filesystem::symlink_status(destination).type() ==
              std::filesystem::file_type::not_found,
          "output already exists");
  Name precision = "float16", prefix;
  bool native_elu = false, native_norm = false;
  std::set<Name> seen;
  for (int index = 3; index < argc; ++index) {
    Name key = argv[index];
    require(seen.insert(key).second, "duplicate lowering option");
    if (key == "--native-elu")
      native_elu = true;
    else if (key == "--native-norm")
      native_norm = true;
    else if (key == "--prefix" && index + 1 < argc)
      prefix = argv[++index];
    else if (key == "--precision" && index + 1 < argc)
      precision = argv[++index];
    else
      throw Error("unsupported lowering option");
  }
  require(precision == "float16" || precision == "float32",
          "unknown precision");
  auto data = load(argv[1], 100'000'000);
  auto model = static_model(data);
  auto &net = model.graph();
  require(net.input_size() == 1 && net.output_size() == 1,
          "expected single I/O graph");
  auto input = net.input(0).name(),
       output = prefix.empty() ? net.output(0).name() : prefix;
  Source source(precision == "float16", input, output);
  auto info = [&](const onnx::ValueInfoProto &value) {
    Shape dims;
    for (auto &dim : value.type().tensor_type().shape().dim()) {
      require(dim.has_dim_value() && dim.dim_value() > 0,
              "dynamic tensor cannot be lowered");
      dims.push_back(dim.dim_value());
    }
    count(dims);
    source.shapes[value.name()] = dims;
  };
  for (auto &value : net.input())
    info(value);
  for (auto &value : net.value_info())
    info(value);
  for (auto &value : net.output())
    info(value);
  for (auto &value : net.initializer()) {
    source.shapes[value.name()] = {value.dims().begin(), value.dims().end()};
    source.constants[value.name()] = value;
  }
  auto in_shape = source.shapes.at(input), out_shape = source.shapes.at(output);
  require(in_shape == Shape{1, 512, 1, 150} &&
              (!prefix.empty() || out_shape == Shape{1, 2, 1, 48000}),
          "unexpected probe interface");
  auto in = source.declare(input);
  int end = 0, nodes = 0, fused = 0;
  bool terminal = false;
  std::map<Name, int> users;
  for (auto &node : net.node()) {
    require(node.output_size() == 1, "multi-output node unsupported");
    ++end;
    for (auto &input : node.input())
      ++users[input];
    if (node.output(0) == output) {
      terminal = true;
      break;
    }
  }
  require(terminal, "no producer for prefix");
  for (int index = 0; index < end; ++index) {
    if (native_norm && source.fuse(net, index, end, users)) {
      index += 4;
      ++fused;
    } else
      source.operation(net.node(index), native_elu);
    ++nodes;
  }
  require(!native_norm || fused, "no exact normalization patterns found");
  auto out = source.declare(output);
  size_t width = precision == "float16" ? 2 : 4,
         in_bytes = count(in_shape) * width,
         out_bytes = count(out_shape) * width;
  auto port = [&](const Name &label, const Shape &shape, const Name &kind) {
    return "auto " + label + "=graph->CreateTensor({DataType::" + source.dtype +
           "," + vector(reverse(shape)) + ",TensorAttribute::" + kind + "});\n";
  };
  auto candidate = probe_preamble() + (fused ? probe_norm() : "") +
                   probe_begin() + source.code.str() + "auto input=" + in +
                   ",output=" + out + ";\n" + probe_compile() +
                   probe_run(in_bytes, out_bytes);
  auto replay = probe_preamble() + probe_begin() +
                port("input", in_shape, "INPUT") +
                port("output", out_shape, "OUTPUT") + probe_replay() +
                probe_run(in_bytes, out_bytes);
  Json result = {
      {"precision", precision},
      {"nodes", nodes},
      {"constants", source.files.size()},
      {"source_sha256", identifier(data)},
      {"input_bytes", in_bytes},
      {"output_bytes", out_bytes},
      {"decompose_elu", !native_elu},
      {"prefix", prefix.empty() ? Json(nullptr) : Json(prefix)},
      {"native_group_normalizations", 0},
      {"input_shape", in_shape},
      {"output_shape", out_shape},
      {"status", "source generated, not compiled or hardware validated"}};
  result["native_group_normalizations"] = fused;
  auto pattern = (destination.parent_path() / ".ea-lower-XXXXXX").string();
  require(mkdtemp(pattern.data()), "cannot stage compiler sources");
  struct Cleanup {
    Path path;
    ~Cleanup() {
      std::error_code error;
      std::filesystem::remove_all(path, error);
    }
  } temp{pattern};
  for (auto &[name, buffer] : source.files)
    write(temp.path / name, buffer);
  write(temp.path / "candidate.cc", candidate);
  write(temp.path / "replay.cc", replay);
  write(temp.path / "lowering.json", result.dump(2) + "\n");
  require(renameat2(AT_FDCWD, temp.path.c_str(), AT_FDCWD, destination.c_str(),
                    RENAME_NOREPLACE) == 0,
          "cannot publish compilation sources");
  return result;
}
} // namespace ea::model
