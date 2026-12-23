#include "bench.hpp"
#include "decode_api.hpp"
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
Bytes checked(const Path &path, const std::string &hash, size_t bound) {
  auto data = load(path, bound);
  std::string actual;
  for (auto byte : digest(data)) {
    actual += "0123456789abcdef"[byte >> 4];
    actual += "0123456789abcdef"[byte & 15];
  }
  require(!data.empty() && actual == hash,
          "private inference artifact digest differs");
  return data;
}
struct Shared {
  void *handle = nullptr;
  void open(const Path &path, int visibility = RTLD_LOCAL) {
    require(!handle && path.is_absolute(), "expected an absolute library path");
    handle = dlopen(path.c_str(), RTLD_NOW | visibility);
    require(handle, "inference library could not be loaded");
  }
  template <class Function> Function symbol(const char *name) {
    auto fn = reinterpret_cast<Function>(dlsym(handle, name));
    require(fn, "incomplete inference ABI");
    return fn;
  }
  ~Shared() {
    if (handle)
      dlclose(handle);
  }
};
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
void status(vip_status_e result, const char *name) {
  if (result != 0)
    throw Error(std::string("VIPLite ") + name +
                " failed: " + std::to_string(result));
}
#define EA_VIP_FUNCTIONS(X)                                                    \
  X(get_version)                                                               \
  X(init) X(destroy) X(query_hardware) X(create_network) X(query_network)      \
      X(set_network) X(query_input) X(query_output) X(create_buffer)           \
          X(get_buffer_size) X(map_buffer) X(flush_buffer) X(set_input)        \
              X(set_output) X(prepare_network) X(run_network)                  \
                  X(finish_network) X(destroy_network) X(unmap_buffer)         \
                      X(destroy_buffer)
struct Vip {
  Shared hal, lib;
  Bytes nbg;
  vip_network net = nullptr;
  std::array<vip_buffer, 2> buffers{};
  std::array<void *, 2> maps{};
  bool initialized = false, prepared = false;
#define EA_DECLARE(name) decltype(&vip_##name) name = nullptr;
  EA_VIP_FUNCTIONS(EA_DECLARE)
#undef EA_DECLARE
  void activate(const Path &directory, const Path &candidate) {
    require(!initialized && !net && !lib.handle, "network already active");
    auto ready = getenv("EA_READY_FILE"), go = getenv("EA_GO_FILE");
    require(ready && go && std::filesystem::exists(ready) &&
                std::filesystem::exists(go),
            "independent guard has not released this worker");
    std::ifstream board("/proc/device-tree/model");
    std::string model;
    std::getline(board, model, '\0');
    require(model == "Radxa Cubie A7Z" && geteuid() != 0,
            "NPU activation requires the unprivileged Cubie worker");
    nbg = checked(candidate / "network.nb", network_hash, 6000000);
    auto hal_path = directory / "libVIPhal.so",
         lib_path = directory / "libNBGlinker.so";
    checked(hal_path,
            "3ed5357b26bd6c4fb68fbdc0b21d637227dda711d1fe67b9e28accdc48bb11f2",
            2000000);
    checked(lib_path,
            "82f049b0ed0065dd4d443e37eeb1edfcbef24457c9c24e36170d64d5b748ca66",
            2000000);
    hal.open(hal_path, RTLD_GLOBAL);
    lib.open(lib_path);
#define EA_RESOLVE(name) name = lib.symbol<decltype(name)>("vip_" #name);
    EA_VIP_FUNCTIONS(EA_RESOLVE)
#undef EA_RESOLVE
    require(get_version() == 0x20003, "unsupported VIPLite ABI");
    status(init(), "init");
    initialized = true;
    for (unsigned prop = 0; prop < 3; prop++) {
      uint32_t value = 0;
      status(query_hardware(static_cast<vip_query_hardware_property_e>(prop),
                            sizeof(value), &value),
             "hardware properties");
      require(value == (prop ? 1u : 0x1000003bu), "unexpected NPU target");
    }
    status(create_network(nbg.data(), nbg.size(),
                          VIP_CREATE_NETWORK_FROM_MEMORY, &net),
           "create network");
    for (auto prop :
         {VIP_NETWORK_PROP_INPUT_COUNT, VIP_NETWORK_PROP_OUTPUT_COUNT}) {
      uint32_t count = 0;
      status(query_network(net, prop, &count), "port count");
      require(count == 1, "unexpected NPU port count");
    }
    uint32_t timeout = 3000;
    status(set_network(net, VIP_NETWORK_PROP_SET_TIME_OUT, &timeout),
           "set timeout");
    for (int side : {0, 1}) {
      vip_buffer_create_params_t params{};
      auto query = side ? query_output : query_input;
      status(
          query(net, 0, VIP_BUFFER_PROP_NUM_OF_DIMENSION, &params.num_of_dims),
          "rank");
      require(params.num_of_dims == 4, "unexpected NPU tensor rank");
      status(query(net, 0, VIP_BUFFER_PROP_SIZES_OF_DIMENSION, params.sizes),
             "shape");
      status(query(net, 0, VIP_BUFFER_PROP_DATA_FORMAT, &params.data_format),
             "format");
      status(query(net, 0, VIP_BUFFER_PROP_QUANT_FORMAT, &params.quant_format),
             "quantization");
      std::array<uint32_t, 4> shape =
          side ? std::array<uint32_t, 4>{48000, 1, 2, 1}
               : std::array<uint32_t, 4>{150, 1, 512, 1};
      require(std::equal(shape.begin(), shape.end(), params.sizes) &&
                  params.data_format == (side ? VIP_BUFFER_FORMAT_INT16
                                              : VIP_BUFFER_FORMAT_FP16) &&
                  params.quant_format ==
                      (side ? VIP_BUFFER_QUANTIZE_DYNAMIC_FIXED_POINT
                            : VIP_BUFFER_QUANTIZE_NONE),
              "unexpected NPU port contract");
      if (side) {
        status(query(net, 0, VIP_BUFFER_PROP_FIXED_POINT_POS,
                     &params.quant_data.dfp.fixed_point_pos),
               "fractional bits");
        require(params.quant_data.dfp.fixed_point_pos == 13,
                "unexpected fixed-point position");
      }
      status(create_buffer(&params, sizeof(params), &buffers[side]),
             "allocate buffer");
      require(get_buffer_size(buffers[side]) >= (side ? 192000u : 153600u),
              "undersized VIPLite buffer");
      maps[side] = map_buffer(buffers[side]);
      require(maps[side], "cannot map NPU buffer");
    }
    status(prepare_network(net), "prepare");
    prepared = true;
    status(set_input(net, 0, buffers[0]), "bind input");
    status(set_output(net, 0, buffers[1]), "bind output");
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
  bool close() {
    bool ok = true;
    if (prepared) {
      ok &= !finish_network(net);
      prepared = false;
    }
    if (net) {
      ok &= !destroy_network(net);
      net = nullptr;
    }
    for (int side : {1, 0}) {
      if (maps[side]) {
        ok &= !unmap_buffer(buffers[side]);
        maps[side] = nullptr;
      }
      if (buffers[side]) {
        ok &= !destroy_buffer(buffers[side]);
        buffers[side] = nullptr;
      }
    }
    if (initialized) {
      ok &= !destroy();
      initialized = false;
    }
    return ok;
  }
  ~Vip() { close(); }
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
