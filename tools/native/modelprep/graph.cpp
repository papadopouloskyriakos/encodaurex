#include "model.hpp"
#include <numeric>
#include <onnx/checker.h>

namespace ea::model {
namespace {
using Name = std::string;
using Names = std::vector<Name>;
using Tensor = onnx::TensorProto;
struct Builder {
  const Weights &weights;
  bool encoder, phase;
  onnx::ModelProto model;
  onnx::GraphProto *net;
  int sequence = 0;
  Builder(const Weights &data, bool encode, bool phased)
      : weights(data), encoder(encode), phase(phased),
        net(model.mutable_graph()) {
    model.set_ir_version(8);
    model.set_producer_name("EncodAurex");
    net->set_name(encoder ? "encoder" : "decoder");
    model.add_opset_import()->set_version(17);
    for (auto [key, value] :
         std::map<Name, Name>{{"contract", contract(encoder)},
                              {"checkpoint_sha256", checkpoint}}) {
      auto *field = model.add_metadata_props();
      field->set_key(key);
      field->set_value(value);
    }
  }
  Name unique() { return Name("v").append(std::to_string(++sequence)); }
  Name tensor(const Shape &shape, int type, std::string_view bytes) {
    auto name = unique();
    auto *value = net->add_initializer();
    value->set_name(name);
    value->set_data_type(type);
    for (auto dim : shape)
      value->add_dims(dim);
    value->set_raw_data(bytes.data(), bytes.size());
    return name;
  }
  Name weight(int index, const Shape &shape) {
    auto &bytes = weights.at(index);
    require(bytes.size() == 4 * std::accumulate(shape.begin(), shape.end(),
                                                size_t{1}, std::multiplies<>()),
            "wrong storage shape " + std::to_string(index));
    return tensor(shape, Tensor::FLOAT, bytes);
  }
  Name integer(int64_t value) {
    return tensor({}, Tensor::INT64,
                  {reinterpret_cast<char *>(&value), sizeof(value)});
  }
  Name dims(const Shape &values) {
    return tensor(
        {int64_t(values.size())}, Tensor::INT64,
        {reinterpret_cast<const char *>(values.data()), values.size() * 8});
  }
  Name real(float value) {
    return tensor({}, Tensor::FLOAT,
                  {reinterpret_cast<char *>(&value), sizeof(value)});
  }
  Name op(const Name &kind, const Names &inputs,
          const std::map<Name, int64_t> &ints = {},
          const std::map<Name, Shape> &lists = {}) {
    auto *node = net->add_node();
    node->set_op_type(kind);
    for (auto &input : inputs)
      node->add_input(input);
    for (auto &[key, value] : ints) {
      auto *field = node->add_attribute();
      field->set_name(key);
      field->set_type(onnx::AttributeProto::INT);
      field->set_i(value);
    }
    for (auto &[key, list] : lists) {
      auto *field = node->add_attribute();
      field->set_name(key);
      field->set_type(onnx::AttributeProto::INTS);
      for (auto value : list)
        field->add_ints(value);
    }
    auto name = unique();
    node->add_output(name);
    return name;
  }
  Name input(const Name &name, int type, const Shape &shape,
             bool output = false) {
    auto *value = output ? net->add_output() : net->add_input();
    value->set_name(name);
    auto *spec = value->mutable_type()->mutable_tensor_type();
    spec->set_elem_type(type);
    for (auto extent : shape) {
      auto *dim = spec->mutable_shape()->add_dim();
      if (extent > 0)
        dim->set_dim_value(extent);
      else
        dim->set_dim_param(extent == -1 ? "samples" : "tokens");
    }
    return name;
  }
  void output(const Name &value, const Name &name, int type,
              const Shape &shape) {
    auto *node = net->add_node();
    node->set_op_type("Identity");
    node->add_input(value);
    node->add_output(name);
    input(name, type, shape, true);
  }
  Name reshape(const Name &value, const Shape &shape) {
    return op("Reshape", {value, dims(shape)});
  }
  Name cast(const Name &value, int type) {
    return op("Cast", {value}, {{"to", type}});
  }
  Name transpose(const Name &value, const Shape &axes) {
    return op("Transpose", {value}, {}, {{"perm", axes}});
  }
  Name mean(const Name &value, const Shape &axes) {
    return op("ReduceMean", {value}, {}, {{"axes", axes}});
  }
  Name reflect(const Name &source, int kernel, int stride) {
    if (kernel == 1)
      return source;
    int right = (kernel - stride) / 2, left = kernel - stride - right;
    auto length = op("Gather", {op("Shape", {source}), integer(2)});
    auto stop = integer(right);
    if (stride > 1)
      stop =
          op("Add", {stop, op("Mod", {op("Neg", {length}), integer(stride)})});
    auto extended =
        op("Max",
           {length, op("Add", {op("Max", {integer(left), stop}), integer(1)})});
    auto pos = op(
        "Abs",
        {op("Range", {integer(-left), op("Add", {length, stop}), integer(1)})});
    auto reflected = op(
        "Where",
        {op("Less", {pos, extended}), pos,
         op("Sub", {op("Sub", {op("Mul", {integer(2), extended}), integer(2)}),
                    pos})});
    auto values =
        op("Gather",
           {source, op("Min", {reflected, op("Sub", {length, integer(1)})})},
           {{"axis", 2}});
    return op("Mul",
              {values, cast(op("Less", {reflected, length}), Tensor::FLOAT)});
  }
  Name norm(Name data, int start, int channels) {
    auto scale = weight(start, {1, channels, 1}),
         bias = weight(start + 1, {1, channels, 1});
    if (encoder) {
      data = cast(data, Tensor::DOUBLE);
      auto centered = op("Sub", {data, mean(data, {1, 2})});
      auto variance = mean(op("Mul", {centered, centered}), {1, 2});
      data = cast(
          op("Div",
             {centered,
              op("Sqrt",
                 {op("Add", {variance, cast(real(1e-5f), Tensor::DOUBLE)})})}),
          Tensor::FLOAT);
    } else {
      auto flat = reshape(data, {1, 1, -1});
      data = op("Reshape",
                {op("InstanceNormalization",
                    {flat, reshape(real(1), {1}), reshape(real(0), {1})}),
                 op("Shape", {data})});
    }
    return op("Add", {op("Mul", {data, scale}), bias});
  }
  Name conv(Name data, int start, int in, int out, int kernel, int stride = 1) {
    return norm(op("Conv",
                   {reflect(data, kernel, stride),
                    weight(start, {out, in, kernel}), weight(start + 1, {out})},
                   {}, {{"strides", {stride}}}),
                start + 2, out);
  }
  Name up(Name data, int start, int in, int out, int stride) {
    if (!phase)
      data = op("ConvTranspose",
                {data, weight(start, {in, out, 2 * stride}),
                 weight(start + 1, {out})},
                {}, {{"strides", {stride}}});
    else {
      auto filters =
          reshape(transpose(reshape(weight(start, {in, out, 2 * stride}),
                                    {in, out, 2, stride}),
                            {1, 3, 0, 2}),
                  {out * stride, in, 2});
      auto flipped = op("Gather", {filters, dims({1, 0})}, {{"axis", 2}});
      Shape repeated;
      for (int channel = 0; channel < out; ++channel)
        for (int copy = 0; copy < stride; ++copy)
          repeated.push_back(channel);
      auto bias = op("Gather", {weight(start + 1, {out}), dims(repeated)});
      auto result = op("Conv", {data, flipped, bias}, {}, {{"pads", {1, 1}}});
      data = reshape(
          transpose(reshape(result, {1, out, stride, -1}), {0, 1, 3, 2}),
          {1, out, -1});
    }
    return op("Slice", {norm(data, start + 2, out), dims({stride - stride / 2}),
                        dims({-stride / 2}), dims({2})});
  }
  Name residual(Name data, int start, int channels) {
    auto branch = conv(op("Elu", {data}), start, channels, channels / 2, 3);
    return op("Add", {conv(data, start + 8, channels, channels, 1),
                      conv(op("Elu", {branch}), start + 4, channels / 2,
                           channels, 1)});
  }
  Name recurrent(Name data, int start) {
    auto initial = transpose(data, {2, 0, 1}), current = initial;
    for (int layer = 0; layer < 2; ++layer) {
      auto reorder = [&](int offset, bool matrix) {
        auto source = weight(start + 4 * layer + offset,
                             matrix ? Shape{2048, 512} : Shape{2048});
        auto gates =
            reshape(source, matrix ? Shape{4, 512, 512} : Shape{4, 512});
        return reshape(op("Gather", {gates, dims({0, 3, 1, 2})}),
                       matrix ? Shape{1, 2048, 512} : Shape{1, 2048});
      };
      auto bias =
          op("Concat", {reorder(2, false), reorder(3, false)}, {{"axis", 1}});
      current =
          op("Squeeze",
             {op("LSTM", {current, reorder(0, true), reorder(1, true), bias},
                 {{"hidden_size", 512}}),
              dims({1})});
    }
    return transpose(op("Add", {current, initial}), {1, 2, 0});
  }
  void build_encoder() {
    auto audio = input("audio", Tensor::FLOAT, {1, 2, -1});
    auto mono = cast(mean(audio, {1}), Tensor::DOUBLE);
    auto scale =
        op("Add", {cast(op("Sqrt", {mean(op("Mul", {mono, mono}), {0, 1, 2})}),
                        Tensor::FLOAT),
                   real(1e-8f)});
    auto data = conv(op("Div", {audio, scale}), 0, 2, 32, 7);
    int channels = 32, start = 4;
    for (int stride : {2, 4, 5, 8}) {
      data = conv(op("Elu", {residual(data, start, channels)}), start + 12,
                  channels, 2 * channels, 2 * stride, stride);
      channels *= 2;
      start += 16;
    }
    data = transpose(
        reshape(conv(op("Elu", {recurrent(data, 68)}), 76, 512, 128, 7),
                {128, -1}),
        {1, 0});
    Names codes;
    for (int index : {82, 86, 90, 94}) {
      auto book = weight(index, {1024, 128}),
           centroids = cast(book, Tensor::DOUBLE),
           features = cast(data, Tensor::DOUBLE);
      auto dot = op("MatMul", {features, transpose(centroids, {1, 0})});
      auto squares = [&](const Name &value, int keep) {
        return op("ReduceSum", {op("Mul", {value, value}), dims({1})},
                  {{"keepdims", keep}});
      };
      auto dist = op(
          "Add", {op("Sub", {squares(features, 1),
                             op("Mul", {cast(real(2), Tensor::DOUBLE), dot})}),
                  squares(centroids, 0)});
      auto code = op("ArgMin", {dist}, {{"axis", 1}, {"keepdims", 0}});
      codes.push_back(reshape(code, {1, 1, -1}));
      if (index != 94)
        data = op("Sub", {data, op("Gather", {book, code})});
    }
    output(op("Concat", codes, {{"axis", 1}}), "codes", Tensor::INT64,
           {1, 4, -2});
    output(reshape(scale, {1}), "scale", Tensor::FLOAT, {1});
  }
  Name front(bool fixed) {
    auto codes = input("codes", Tensor::INT64, {1, 4, fixed ? 150 : -2}),
         use = input("use_four", Tensor::FLOAT, {1});
    Name data;
    for (int index = 0; index < 4; ++index) {
      auto part =
          op("Gather", {weight(82 + 4 * index, {1024, 128}),
                        op("Gather", {codes, integer(index)}, {{"axis", 1}})});
      if (index >= 2)
        part = op("Mul", {part, use});
      data = index ? op("Add", {data, part}) : part;
    }
    return recurrent(conv(transpose(data, {0, 2, 1}), 144, 128, 512, 7), 148);
  }
  void build_decoder() {
    auto data = front(false);
    int start = 156, channels = 512;
    for (int stride : {8, 5, 4, 2}) {
      data = up(op("Elu", {data}), start, channels, channels / 2, stride);
      channels /= 2;
      data = residual(data, start + 4, channels);
      start += 16;
    }
    output(conv(op("Elu", {data}), 220, 32, 2, 7), "audio", Tensor::FLOAT,
           {1, 2, -1});
  }
  Name pad(const Name &value, int left, int right, bool reflect) {
    auto result = op("Pad", {value, dims({0, 0, 0, left, 0, 0, 0, right})});
    if (reflect) {
      auto *attr = net->mutable_node(net->node_size() - 1)->add_attribute();
      attr->set_name("mode");
      attr->set_type(onnx::AttributeProto::STRING);
      attr->set_s("reflect");
    }
    return result;
  }
  Name norm4(Name data, int start, int channels, int length, const Name &mode) {
    int elements = channels * length, height = int(std::sqrt(elements));
    while (elements % height)
      --height;
    const int width = elements / height;
    auto apply_mean = [&](const Name &source) {
      if (mode != "hybrid" || width <= 16384)
        return mean(source, {1, 2, 3});
      int rows = (elements + 1023) / 1024, extra = 1024 * rows - elements;
      require(extra % height == 0, "unsupported normalization row padding");
      auto grid = reshape(
          pad(reshape(source, {1, 1, height, width}), 0, extra / height, false),
          {1, 1, rows, 1024});
      return op("Mul", {mean(mean(grid, {3}), {2}),
                        real(float(1024 * rows) / elements)});
    };
    if (mode == "instance" || (mode == "hybrid" && width <= 16384)) {
      auto flat = reshape(data, {1, 1, height, width});
      float unit = 1, zero = 0;
      auto affine = [&](float &value) {
        return tensor({1}, Tensor::FLOAT,
                      {reinterpret_cast<char *>(&value), 4});
      };
      data = reshape(
          op("InstanceNormalization", {flat, affine(unit), affine(zero)}),
          {1, channels, 1, length});
    } else {
      auto centered = op("Sub", {data, apply_mean(data)});
      data = op(
          "Div",
          {centered,
           op("Sqrt", {op("Add", {apply_mean(op("Mul", {centered, centered})),
                                  real(1e-5f)})})});
    }
    return op("Add", {op("Mul", {data, weight(start, {1, channels, 1, 1})}),
                      weight(start + 1, {1, channels, 1, 1})});
  }
  void build_back(const Name &mode) {
    int length = 150, channels = 512, start = 156;
    auto data = input("features", Tensor::FLOAT, {1, 512, 1, 150});
    auto convolution = [&](Name value, int offset, int in, int out,
                           int kernel) {
      if (kernel > 1)
        value = pad(value, kernel / 2, kernel / 2, true);
      return norm4(op("Conv",
                      {value, weight(offset, {out, in, 1, kernel}),
                       weight(offset + 1, {out})},
                      {}, {{"kernel_shape", {1, kernel}}}),
                   offset + 2, out, length, mode);
    };
    for (int stride : {8, 5, 4, 2}) {
      int out = channels / 2;
      data = op("Elu", {data});
      if (phase) {
        const auto &original = weights.at(start), &bias = weights.at(start + 1);
        std::string filters(original.size(), '\0'),
            biases(bias.size() * stride, '\0');
        for (int channel = 0; channel < out; ++channel)
          for (int part = 0; part < stride; ++part) {
            memcpy(biases.data() + 4 * (channel * stride + part),
                   bias.data() + 4 * channel, 4);
            for (int in = 0; in < channels; ++in)
              for (int tap = 0; tap < 2; ++tap) {
                int source =
                        ((in * out + channel) * 2 + (1 - tap)) * stride + part,
                    target =
                        ((channel * stride + part) * channels + in) * 2 + tap;
                memcpy(filters.data() + 4 * target,
                       original.data() + 4 * source, 4);
              }
          }
        data =
            op("Conv",
               {pad(data, 1, 1, false),
                tensor({out * stride, channels, 1, 2}, Tensor::FLOAT, filters),
                tensor({out * stride}, Tensor::FLOAT, biases)},
               {}, {{"kernel_shape", {1, 2}}});
        data = reshape(transpose(reshape(data, {1, out, stride, length + 1}),
                                 {0, 1, 3, 2}),
                       {1, out, 1, (length + 1) * stride});
      } else
        data = op(
            "ConvTranspose",
            {data, weight(start, {channels, out, 1, 2 * stride}),
             weight(start + 1, {out})},
            {}, {{"kernel_shape", {1, 2 * stride}}, {"strides", {1, stride}}});
      length *= stride;
      channels = out;
      data = op("Slice",
                {norm4(data, start + 2, out, length + stride, mode),
                 dims({stride - stride / 2}),
                 dims({length + stride - stride / 2}), dims({3}), dims({1})});
      auto layer = 3 + 3 * ((start - 156) / 16);
      data = "/" + std::to_string(layer) + "/Slice_output_0";
      net->mutable_node(net->node_size() - 1)->set_output(0, data);
      auto branch =
          convolution(op("Elu", {data}), start + 4, channels, channels / 2, 3);
      data = op("Add", {convolution(data, start + 12, channels, channels, 1),
                        convolution(op("Elu", {branch}), start + 8,
                                    channels / 2, channels, 1)});
      data = "/" + std::to_string(layer + 1) + "/Add_output_0";
      net->mutable_node(net->node_size() - 1)->set_output(0, data);
      start += 16;
    }
    convolution(op("Elu", {data}), 220, 32, 2, 7);
    net->mutable_node(net->node_size() - 1)->set_output(0, "audio");
    input("audio", Tensor::FLOAT, {1, 2, 1, 48000}, true);
  }
};
} // namespace
std::string graph(const Weights &weights, bool encoder, bool phase) {
  Builder builder(weights, encoder, phase);
  if (encoder)
    builder.build_encoder();
  else
    builder.build_decoder();
  onnx::checker::check_model(builder.model);
  return builder.model.SerializeAsString();
}
std::pair<std::string, std::string>
split_graphs(const Weights &weights, const std::string &mode, bool phase) {
  require(mode == "reduce" || mode == "instance" || mode == "hybrid",
          "unsupported split normalization");
  Builder front(weights, false, phase), back(weights, false, phase);
  front.output(front.reshape(front.front(true), {1, 512, 1, 150}), "features",
               Tensor::FLOAT, {1, 512, 1, 150});
  back.build_back(mode);
  for (auto *builder : {&front, &back}) {
    for (auto &entry : *builder->model.mutable_metadata_props())
      if (entry.key() == "contract")
        entry.set_value("encodaurex-static-split-v1");
    onnx::checker::check_model(builder->model);
  }
  return {front.model.SerializeAsString(), back.model.SerializeAsString()};
}
} // namespace ea::model
