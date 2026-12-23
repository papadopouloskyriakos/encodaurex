#pragma once
#include "container.hpp"
#include <dlfcn.h>
#define ORT_API_MANUAL_INIT
#include <onnxruntime_cxx_api.h>
namespace ea {
class OrtRuntime {
  struct Unload {
    void operator()(void *handle) const noexcept { dlclose(handle); }
  };
  std::unique_ptr<void, Unload> library;
  std::string release;

public:
  OrtRuntime() {
    const char *configured = getenv("ENCODAUREX_ORT_LIBRARY");
    Path name = configured ? Path(configured)
                           : std::filesystem::canonical("/proc/self/exe")
                                     .parent_path()
                                     .parent_path() /
                                 "runtime/libonnxruntime.so.1.32.0";
    require(name.is_absolute(),
            "set ENCODAUREX_ORT_LIBRARY to the trusted runtime library");
    library.reset(dlopen(name.c_str(), RTLD_NOW | RTLD_LOCAL));
    require(bool(library), "cannot load ONNX Runtime");
    auto base = reinterpret_cast<decltype(&OrtGetApiBase)>(
        dlsym(library.get(), "OrtGetApiBase"));
    require(base && base()->GetApi(ORT_API_VERSION),
            "incompatible ONNX runtime");
    Ort::InitApi(base()->GetApi(ORT_API_VERSION));
    release = base()->GetVersionString();
  }
  const std::string &version() const { return release; }
};

struct CpuSession {
  static Bytes verified(const Path &model, std::string &hash) {
    auto manifest_data = load(model / "manifest.json", 16384),
         graph = load(model / "decoder.onnx", 100000000);
    std::set<std::string> keys;
    auto manifest = Json::parse(
        manifest_data, [&](int depth, Json::parse_event_t event, Json &value) {
          if (depth == 1 && event == Json::parse_event_t::key)
            require(keys.insert(value.get<std::string>()).second,
                    "duplicate decoder manifest field");
          return true;
        });
    require(
        manifest["contract"] == "encodaurex-48khz-fp32-v1" &&
            manifest["checkpoint_sha256"] ==
                "7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc"
                "0961" &&
            manifest["sample_rate"] == 48000 && manifest["channels"] == 2 &&
            manifest["codebooks"] == Json::array({2, 4}) &&
            manifest["tokens"] == Json::array({1, 150}) &&
            manifest["dtype"] == "float32" &&
            manifest["graph_sha256"] == digest_hex(graph) &&
            manifest["graph_bytes"] == graph.size(),
        "CPU model manifest mismatch");

    hash = manifest.at("graph_sha256");
    return graph;
  }
  std::string graph_hash;
  Bytes graph;
  OrtRuntime runtime;
  Ort::Env env{ORT_LOGGING_LEVEL_WARNING, "encodaurex"};
  Ort::Session session{nullptr};
  Ort::MemoryInfo memory =
      Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
  CpuSession(const Path &model, int threads)
      : graph(verified(model, graph_hash)) {
    Ort::SessionOptions options;
    options.SetIntraOpNumThreads(threads);
    options.SetInterOpNumThreads(1);
    options.SetExecutionMode(ORT_SEQUENTIAL);
    options.AddConfigEntry("session.intra_op.allow_spinning", "0");
    options.AddConfigEntry("session.inter_op.allow_spinning", "0");
    session = Ort::Session(env, graph.data(), graph.size(), options);
    Bytes{}.swap(graph);

    require(session.GetInputCount() == 2 && session.GetOutputCount() == 1,
            "incorrect CPU model interfaces");
    Ort::AllocatorWithDefaultOptions allocator;
    auto metadata = session.GetModelMetadata();
    for (auto [key, expected] :
         {std::pair{"contract", "encodaurex-48khz-fp32-v1"},
          std::pair{"checkpoint_sha256", "7e698e3eb4399126705ace95fd10d59cfdfdf"
                                         "c92e741787b0d6af0da81bc0961"}}) {
      auto field = metadata.LookupCustomMetadataMapAllocated(key, allocator);
      require(field && std::string_view(field.get()) == expected,
              "decoder graph metadata mismatch");
    }
    for (size_t index : {0u, 1u}) {
      auto name = session.GetInputNameAllocated(index, allocator);
      auto info = session.GetInputTypeInfo(index);
      auto tensor = info.GetTensorTypeAndShapeInfo();
      require(name &&
                  std::string_view(name.get()) ==
                      (index ? "use_four" : "codes") &&
                  tensor.GetElementType() ==
                      (index ? ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT
                             : ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64) &&
                  tensor.GetShape() == (index ? std::vector<int64_t>{1}
                                              : std::vector<int64_t>{1, 4, -1}),
              "incorrect CPU model input contract");
    }
  }
  Ort::Value segment(const Bytes &data, const Part &part, size_t books) {
    auto codes = unpack_codes(data, part, books);
    int64_t shape[] = {1, 4, int64_t(part.tokens)}, flag_shape[] = {1};
    float flag = books == 4 ? 1 : 0;
    std::array<Ort::Value, 2> inputs{
        Ort::Value::CreateTensor<int64_t>(memory, codes.data(), codes.size(),
                                          shape, 3),
        Ort::Value::CreateTensor<float>(memory, &flag, 1, flag_shape, 1)};
    const char *names[] = {"codes", "use_four"}, *outname = "audio";
    auto values = session.Run(Ort::RunOptions{nullptr}, names, inputs.data(), 2,
                              &outname, 1);
    auto check = values[0].GetTensorTypeAndShapeInfo();
    size_t length = part.tokens * 320;
    require(check.GetElementType() == ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT &&
                check.GetShape() == std::vector<int64_t>{1, 2, int64_t(length)},
            "invalid decoder shape");

    return std::move(values[0]);
  }
};
} // namespace ea
