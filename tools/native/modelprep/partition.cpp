#include "lower.hpp"
#include "model.hpp"
#include <cstdlib>
#include <dlfcn.h>
#include <fcntl.h>
#include <iostream>
#include <onnx/checker.h>
#include <onnx/shape_inference/implementation.h>
#include <set>
#include <unistd.h>
#define ORT_API_MANUAL_INIT
#include <onnxruntime_cxx_api.h>

namespace ea::model {
namespace {
namespace fs = std::filesystem;
using Model = onnx::ModelProto;
using Names = std::set<std::string>;
std::string hash(const Bytes &bytes) {
  std::string text;
  for (auto byte : digest(bytes)) {
    text += "0123456789abcdef"[byte >> 4];
    text += "0123456789abcdef"[byte & 15];
  }
  return text;
}
void put(const Path &path, const Bytes &bytes) {
  Output file(path);
  file.write(bytes.data(), bytes.size());
  file.commit();
}
Bytes bytes(const std::string &data) { return {data.begin(), data.end()}; }
uint32_t word(const Bytes &data, size_t offset) {
  uint32_t value = 0;
  for (unsigned index = 0; index < 4; ++index)
    value |= uint32_t(data.at(offset + index)) << (8 * index);
  return value;
}
void nbg(const Bytes &data) {
  require(data.size() >= 12 && word(data, 0) == 0x4e4d5056 &&
              word(data, 4) == 0x20000 && word(data, 8) == 0x1000003b,
          "expected VIPLite v2 NBG for A733");
}
Json json(const Bytes &data) {
  std::vector<Names> keys;
  auto unique = [&](int, Json::parse_event_t event, Json &value) {
    if (event == Json::parse_event_t::object_start)
      keys.emplace_back();
    if (event == Json::parse_event_t::key)
      require(keys.back().insert(value.get<std::string>()).second,
              "duplicate manifest key");
    if (event == Json::parse_event_t::object_end)
      keys.pop_back();
    return true;
  };
  return Json::parse(data, unique);
}
Bytes suffix(const Path &path) {
  auto meta = json(load(path / "manifest.json", 16384));
  require(meta.at("checkpoint_sha256") == checkpoint &&
              meta.at("contract") == "encodaurex-static-split-v1" &&
              meta.at("tokens") == 150 &&
              meta.at("input_shape") == Shape{1, 512, 1, 150} &&
              meta.at("output_shape") == Shape{1, 2, 1, 48000} &&
              meta.at("files").size() == 2,
          "incorrect split manifest");
  Bytes result;
  for (auto name : {"front.onnx", "back.onnx"}) {
    auto data = load(path / name, 100'000'000);
    auto &entry = meta.at("files").at(name);
    require(!data.empty() && entry.at("bytes").is_number_unsigned() &&
                entry.at("bytes") == data.size() &&
                entry.at("sha256") == hash(data),
            "split graph does not match manifest");
    if (std::string_view(name) == "back.onnx")
      result = std::move(data);
  }
  return result;
}
Shape shape(const onnx::ValueInfoProto &info) {
  Shape result;
  require(info.type().has_tensor_type() &&
              info.type().tensor_type().elem_type() == onnx::TensorProto::FLOAT,
          "expected floating activation");
  for (const auto &dim : info.type().tensor_type().shape().dim()) {
    require(dim.has_dim_value() && dim.dim_value() > 0,
            "expected static shape");
    result.push_back(dim.dim_value());
  }
  return result;
}
void fold(Model &model, const Bytes &data) {
  auto path = std::getenv("ENCODAUREX_ORT_LIBRARY");
  require(path && Path(path).is_absolute(),
          "legacy graph folding requires the trusted absolute "
          "ENCODAUREX_ORT_LIBRARY");
  auto close = [](void *handle) { dlclose(handle); };
  std::unique_ptr<void, decltype(close)> library(
      dlopen(path, RTLD_LOCAL | RTLD_NOW), close);
  require(bool(library), "cannot load ONNX Runtime");
  auto base = reinterpret_cast<decltype(&OrtGetApiBase)>(
      dlsym(library.get(), "OrtGetApiBase"));
  require(base && base()->GetApi(ORT_API_VERSION), "incompatible ONNX Runtime");
  Ort::InitApi(base()->GetApi(ORT_API_VERSION));
  char pattern[] = "/tmp/ea-fold-XXXXXX";
  require(mkdtemp(pattern), "cannot stage folded graph");
  struct Cleanup {
    Path path;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(path, error);
    }
  } temp{pattern};
  auto file = temp.path / "folded.onnx";
  Ort::Env env(ORT_LOGGING_LEVEL_WARNING, "partition");
  Ort::SessionOptions options;
  options.SetIntraOpNumThreads(1);
  options.SetInterOpNumThreads(1);
  options.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_BASIC);
  options.SetOptimizedModelFilePath(file.c_str());
  Ort::Session session(env, data.data(), data.size(), options);
  auto folded = load(file, 100'000'000);
  require(model.ParseFromArray(folded.data(), int(folded.size())),
          "invalid folded graph");
}
} // namespace
onnx::ModelProto static_model(const Bytes &data) {
  Model original;
  require(original.ParseFromArray(data.data(), int(data.size())),
          "invalid ONNX source");
  for (const auto &weight : original.graph().initializer())
    require(weight.data_location() != onnx::TensorProto::EXTERNAL,
            "external tensor not supported");
  onnx::checker::check_model(original);
  if (std::any_of(
          original.graph().node().begin(), original.graph().node().end(),
          [](const auto &node) { return node.op_type() == "Constant"; }))
    fold(original, data);
  onnx::shape_inference::InferShapes(
      original, onnx::OpSchemaRegistry::Instance(),
      onnx::ShapeInferenceOptions(true, 1, true));
  return original;
}
namespace {
std::pair<Model, Model> split(const Bytes &data, const std::string &boundary,
                              const Shape &expected) {
  auto original = static_model(data);
  const auto &net = original.graph();
  require(net.input_size() == 1 && net.output_size() == 1 &&
              shape(net.input(0)) == Shape{1, 512, 1, 150} &&
              shape(net.output(0)) == Shape{1, 2, 1, 48000},
          "unexpected suffix interface");
  int cut = -1;
  Names constants, before, after;
  before.insert(net.input(0).name());
  for (const auto &value : net.initializer())
    constants.insert(value.name());
  for (int index = 0; index < net.node_size(); ++index) {
    const auto &node = net.node(index);
    if (cut < 0) {
      before.insert(node.output().begin(), node.output().end());
      if (std::find(node.output().begin(), node.output().end(), boundary) !=
          node.output().end())
        cut = index + 1;
    } else
      after.insert(node.input().begin(), node.input().end());
  }
  Names crossing;
  for (const auto &name : before)
    if (after.contains(name) && !constants.contains(name))
      crossing.insert(name);
  require(cut > 0 && cut < net.node_size() && crossing == Names{boundary},
          "unknown split or additional live activation");
  const onnx::ValueInfoProto *port = nullptr;
  for (const auto &value : net.value_info())
    if (value.name() == boundary)
      port = &value;
  require(port && shape(*port) == expected,
          "incorrect partition boundary shape");
  auto select = [&](bool head) {
    Model result(original);
    auto *section = result.mutable_graph();
    section->clear_node();
    section->clear_initializer();
    section->clear_value_info();
    if (head) {
      section->clear_output();
      *section->add_output() = *port;
    } else {
      section->clear_input();
      *section->add_input() = *port;
    }
    Names used, outputs;
    for (int index = head ? 0 : cut; index < (head ? cut : net.node_size());
         ++index) {
      const auto &node = net.node(index);
      *section->add_node() = node;
      used.insert(node.input().begin(), node.input().end());
      outputs.insert(node.output().begin(), node.output().end());
    }
    for (const auto &value : net.initializer())
      if (used.contains(value.name()))
        *section->add_initializer() = value;
    for (const auto &value : net.value_info())
      if (value.name() != boundary && outputs.contains(value.name()))
        *section->add_value_info() = value;
    onnx::checker::check_model(result);
    return result;
  };
  return {select(true), select(false)};
}
Json execute(int argc, char **argv) {
  require(argc >= 4, "usage: encodaurex-partition SPLIT stage2|stage3|full "
                     "NEW_DIRECTORY [--nbg FILE] [--dfp13]");
  Path source = argv[1], destination = argv[3], binary;
  std::string stage = argv[2];
  bool fixed = false;
  for (int index = 4; index < argc; ++index) {
    std::string option = argv[index];
    if (option == "--nbg" && binary.empty() && index + 1 < argc)
      binary = argv[++index];
    else if (option == "--dfp13" && !fixed)
      fixed = true;
    else
      throw Error("invalid partition options");
  }
  require(fs::symlink_status(destination).type() == fs::file_type::not_found,
          "output already exists");
  require(stage == "stage2" || stage == "stage3" || stage == "full",
          "unknown split stage");
  require((stage == "full") == fixed && (!fixed || !binary.empty()),
          "only the full binary supports DFP13");
  auto data = suffix(source);
  auto dims = stage == "stage2"   ? Shape{1, 128, 1, 6000}
              : stage == "stage3" ? Shape{1, 64, 1, 24000}
                                  : Shape{1, 2, 1, 48000};
  std::map<std::string, Bytes> files;
  if (stage != "full") {
    auto [head, rest] = split(
        data, stage == "stage2" ? "/7/Add_output_0" : "/10/Add_output_0", dims);
    if (binary.empty())
      files["prefix.onnx"] = bytes(head.SerializeAsString());
    files["remainder.onnx"] = bytes(rest.SerializeAsString());
  }
  if (!binary.empty()) {
    auto payload = load(binary, 100'000'000);
    nbg(payload);
    files["network.nb"] = std::move(payload);
  }
  Json meta = {{"contract", "encodaurex-npu-partition-v1"},
               {"checkpoint_sha256", checkpoint},
               {"source_sha256", hash(data)},
               {"target", "0x1000003b"},
               {"stage", stage},
               {"interface_dtype", fixed ? "float16-to-dfp13" : "float16"},
               {"input_shape", {1, 512, 1, 150}},
               {"output_shape", dims}};
  if (fixed)
    meta["output_fractional_bits"] = 13;
  auto pattern = (destination.parent_path() / ".ea-partition-XXXXXX").string();
  require(mkdtemp(pattern.data()), "cannot stage partition");
  struct Cleanup {
    Path path;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(path, error);
    }
  } work{pattern};
  for (const auto &[name, payload] : files) {
    put(work.path / name, payload);
    meta["files"][name] = {{"bytes", payload.size()},
                           {"sha256", hash(payload)}};
  }
  put(work.path / "manifest.json", bytes(meta.dump(2) + "\n"));
  require(renameat2(AT_FDCWD, work.path.c_str(), AT_FDCWD, destination.c_str(),
                    RENAME_NOREPLACE) == 0,
          "cannot publish partition");
  return meta;
}
} // namespace
} // namespace ea::model
int main(int argc, char **argv) {
  try {
    auto result = argc > 1 && std::string_view(argv[1]) == "lower"
                      ? ea::model::lower(argc - 1, argv + 1)
                      : ea::model::execute(argc, argv);
    std::cout << result.dump() << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
