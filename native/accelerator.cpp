#include "bench.hpp"
#include "decode_api.hpp"
#include "vip_network.hpp"
#include <chrono>
#include <dlfcn.h>
#include <fstream>
#include <sched.h>
#include <unistd.h>
#include <vip_lite.h>
#define ORT_API_MANUAL_INIT
#include <onnxruntime_cxx_api.h>

namespace {
using namespace ea;
using Clock = std::chrono::steady_clock;
constexpr auto checkpoint =
    "7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc0961";
constexpr auto network_hash =
    "1c2e380cc218b8e9784702d20be3cd1f871e5735cb53566cd9c49d5187f8d684";
constexpr auto front_hash =
    "b39776f9bbfdc73ce810d94a77d558065ebe08ea22e424f5cf88c1034c598ff7";
thread_local std::string message;
using vip::checked;
using vip::Shared;
using vip::status;
struct Graphs {
  Shared library;
  std::unique_ptr<Ort::Env> env;
  std::unique_ptr<Ort::Session> front, tail;
  Graphs(const Path &runtime, const Path &split, const Path &fallback) {
    auto manifest = Json::parse(load(fallback / "manifest.json", 16384));
    require(manifest.at("checkpoint_sha256") == checkpoint &&
                manifest.at("contract") == "encodaurex-48khz-fp32-v1",
            "incorrect CPU tail manifest");
    auto full = checked(split / "front.onnx", front_hash, 22000000);
    auto short_graph = checked(fallback / "decoder.onnx",
                               manifest.at("graph_sha256"), 100000000);
    library.open(runtime);
    auto api =
        library.symbol<decltype(&OrtGetApiBase)>("OrtGetApiBase")()->GetApi(
            ORT_API_VERSION);
    require(api, "unsupported ONNX Runtime ABI");
    Ort::InitApi(api);
    env = std::make_unique<Ort::Env>(ORT_LOGGING_LEVEL_WARNING,
                                     "encodaurex-playback");
    Ort::SessionOptions options;
    options.SetIntraOpNumThreads(1);
    options.SetInterOpNumThreads(1);
    options.SetExecutionMode(ORT_SEQUENTIAL);
    options.AddConfigEntry("session.intra_op.allow_spinning", "0");
    options.AddConfigEntry("session.inter_op.allow_spinning", "0");
    front =
        std::make_unique<Ort::Session>(*env, full.data(), full.size(), options);
    tail = std::make_unique<Ort::Session>(*env, short_graph.data(),
                                          short_graph.size(), options);
  }
};
struct Vip : vip::Network {
  void activate(const Path &directory, const Path &candidate) {
    require_worker();
    open(directory, checked(candidate / "network.nb", network_hash, 6000000),
         {});
  }
  void run(const float *features, float *audio, float scale,
           unsigned *profile) {
    require(prepared, "NPU is not active");
    auto in = static_cast<uint16_t *>(maps[0]);
    for (size_t index = 0; index < 76800; index++) {
      require(std::isfinite(features[index]) &&
                  std::abs(features[index]) <= 65504,
              "invalid FP16 boundary value");
      in[index] = Ort::Float16_t(features[index]).val;
    }
    status(flush_buffer(buffers[0], VIP_BUFFER_OPER_TYPE_FLUSH), "flush input");
    status(run_network(net), "run");
    status(flush_buffer(buffers[1], VIP_BUFFER_OPER_TYPE_INVALIDATE),
           "invalidate output");
    auto out = static_cast<const int16_t *>(maps[1]);
    for (size_t index = 0; index < 96000; index++)
      audio[index] = float(out[index]) / 8192.f * scale;
    vip_inference_profile_t sample{};
    status(query_network(net, VIP_NETWORK_PROP_PROFILING, &sample), "profile");
    *profile = sample.inference_time;
  }
};
struct Decoder {
  Graphs graphs;
  Vip vip;
  Decoder(const Path &runtime, const Path &split, const Path &fallback)
      : graphs(runtime, split, fallback) {}
  void decode(const uint8_t *packed, size_t bytes, int books, size_t tokens,
              float scale, float *output, size_t capacity, unsigned *profile) {
    require(packed && output && profile && tokens >= 1 && tokens <= 150 &&
                (books == 2 || books == 4) &&
                bytes == (tokens * books * 10 + 7) / 8 &&
                capacity == tokens * 640 && std::isfinite(scale) && scale >= 0,
            "invalid native decoder segment");
    std::vector<int64_t> codes(4 * tokens);
    size_t bit = 0;
    for (size_t token = 0; token < tokens; token++)
      for (int book = 0; book < books; book++) {
        unsigned value = 0;
        for (int part = 0; part < 10; part++, bit++)
          value |= ((packed[bit / 8] >> (bit % 8)) & 1u) << part;
        codes[book * tokens + token] = value;
      }
    auto memory =
        Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    int64_t shape[] = {1, 4, int64_t(tokens)}, one[] = {1};
    float flag = books == 4;
    std::array<Ort::Value, 2> inputs{
        Ort::Value::CreateTensor<int64_t>(memory, codes.data(), codes.size(),
                                          shape, 3),
        Ort::Value::CreateTensor<float>(memory, &flag, 1, one, 1)};
    auto full = tokens == 150;
    auto &session = full ? graphs.front : graphs.tail;
    const char *names[] = {"codes", "use_four"},
               *name = full ? "features" : "audio";
    auto values = session->Run(Ort::RunOptions{nullptr}, names, inputs.data(),
                               2, &name, 1);
    auto spec = values[0].GetTensorTypeAndShapeInfo();
    require(spec.GetElementType() == ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT &&
                spec.GetShape() ==
                    (full ? std::vector<int64_t>{1, 512, 1, 150}
                          : std::vector<int64_t>{1, 2, int64_t(tokens * 320)}),
            "incorrect native decoder output");
    auto data = values[0].GetTensorData<float>();
    *profile = 0;
    if (full)
      vip.run(data, output, scale, profile);
    else
      for (size_t index = 0; index < capacity; index++)
        output[index] = data[index] * scale;
    require(std::all_of(output, output + capacity,
                        [](float value) { return std::isfinite(value); }),
            "nonfinite native decoder output");
  }
};
template <class Function> int boundary(Function call) {
  try {
    message.clear();
    call();
    return 0;
  } catch (const std::exception &error) {
    message = error.what();
  } catch (...) {
    message = "unknown native failure";
  }
  return -1;
}
} // namespace
extern "C" {
const char *ea_decode_error() { return message.c_str(); }
int ea_decode_create(void **handle, const char *runtime, const char *split,
                     const char *fallback) {
  return boundary([&] {
    ea::require(handle && !*handle && runtime && split && fallback,
                "invalid decoder configuration");
    *handle = new Decoder(runtime, split, fallback);
  });
}
int ea_decode_activate(void *handle, const char *directory,
                       const char *candidate) {
  return boundary([&] {
    ea::require(handle && directory && candidate, "invalid NPU configuration");
    static_cast<Decoder *>(handle)->vip.activate(directory, candidate);
  });
}
int ea_decode_segment(void *handle, const uint8_t *packed, size_t bytes,
                      int books, size_t tokens, float scale, float *output,
                      size_t capacity, unsigned *profile) {
  return boundary([&] {
    ea::require(handle, "no decoder");
    static_cast<Decoder *>(handle)->decode(packed, bytes, books, tokens, scale,
                                           output, capacity, profile);
  });
}
int ea_decode_destroy(void *handle) {
  return boundary([&] {
    std::unique_ptr<Decoder> decoder(static_cast<Decoder *>(handle));
    ea::require(!decoder || decoder->vip.close(), "VIPLite cleanup failed");
  });
}
}
