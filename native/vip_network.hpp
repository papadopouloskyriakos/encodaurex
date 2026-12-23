#pragma once
#include "bench.hpp"
#include <chrono>
#include <dlfcn.h>
#include <fstream>
#include <unistd.h>
#include <vip_lite.h>

namespace ea::vip {
using Clock = std::chrono::steady_clock;
inline Bytes checked(const Path &path, const std::string &hash, size_t bound) {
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

using Shape = std::array<uint32_t, 4>;
struct PortContract {
  Shape input{150, 1, 512, 1}, output{48000, 1, 2, 1};
  vip_buffer_format_e format = VIP_BUFFER_FORMAT_FP16;
  bool dfp13 = true;
};
inline void check_header(const Bytes &data) {
  const std::array<uint8_t, 12> header{'V', 'P', 'M',  'N', 0, 0,
                                       2,   0,   0x3b, 0,   0, 0x10};
  require(data.size() >= header.size() &&
              std::equal(header.begin(), header.end(), data.begin()),
          "expected v2 NBG for target 0x1000003b");
}
inline size_t port_bytes(Shape dimensions, vip_buffer_format_e format) {
  size_t size = 1;
  for (auto dim : dimensions) {
    require(dim && dim <= 2000000 / size, "invalid NPU port dimensions");
    size *= dim;
  }
  return size * (format == VIP_BUFFER_FORMAT_FP32 ? 4 : 2);
}
inline void status(vip_status_e result, const char *name) {
  if (result != 0)
    throw Error(std::string("VIPLite ") + name +
                " failed: " + std::to_string(result));
}
#define EA_VIP_FUNCTIONS(X)                                                    \
  X(get_version)                                                               \
  X(init)                                                                      \
  X(destroy)                                                                   \
  X(query_hardware) X(create_network) X(query_network) X(set_network)          \
      X(query_input) X(query_output) X(create_buffer) X(get_buffer_size)       \
          X(map_buffer) X(flush_buffer) X(set_input) X(set_output)             \
              X(prepare_network) X(run_network) X(finish_network)              \
                  X(destroy_network) X(unmap_buffer) X(destroy_buffer)
struct Network {
  Shared hal, lib;
  Bytes nbg;
  vip_network net = nullptr;
  std::array<vip_buffer, 2> buffers{};
  std::array<void *, 2> maps{};
  bool initialized = false, prepared = false;
#define EA_DECLARE(name) decltype(&vip_##name) name = nullptr;
  EA_VIP_FUNCTIONS(EA_DECLARE)
#undef EA_DECLARE
  PortContract contract;
  std::array<size_t, 2> sizes{};
  static void require_worker() {
    auto ready = getenv("EA_READY_FILE"), go = getenv("EA_GO_FILE");
    require(ready && go && std::filesystem::exists(ready) &&
                std::filesystem::exists(go),
            "independent guard has not released this worker");
    std::ifstream board("/proc/device-tree/model");
    std::string model;
    std::getline(board, model, '\0');
    require(model == "Radxa Cubie A7Z" && geteuid() != 0,
            "NPU activation requires the unprivileged Cubie worker");
  }
  void open(const Path &directory, Bytes verified, PortContract selected) {
    require_worker();
    require(!initialized && !net && !lib.handle, "network already active");
    check_header(verified);
    nbg = std::move(verified);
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
    configure(selected);
  }
  void configure(PortContract selected) {
    contract = selected;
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
      auto shape = side ? contract.output : contract.input;
      auto format =
          side && contract.dfp13 ? VIP_BUFFER_FORMAT_INT16 : contract.format;
      auto quant = side && contract.dfp13
                       ? VIP_BUFFER_QUANTIZE_DYNAMIC_FIXED_POINT
                       : VIP_BUFFER_QUANTIZE_NONE;
      require(std::equal(shape.begin(), shape.end(), params.sizes) &&
                  params.data_format == format && params.quant_format == quant,
              "unexpected NPU port contract");
      sizes[side] = port_bytes(shape, format);
      if (quant == VIP_BUFFER_QUANTIZE_DYNAMIC_FIXED_POINT) {
        status(query(net, 0, VIP_BUFFER_PROP_FIXED_POINT_POS,
                     &params.quant_data.dfp.fixed_point_pos),
               "fractional bits");
        require(params.quant_data.dfp.fixed_point_pos == 13,
                "unexpected fixed-point position");
      }
      status(create_buffer(&params, sizeof(params), &buffers[side]),
             "allocate buffer");
      require(get_buffer_size(buffers[side]) >= sizes[side],
              "undersized VIPLite buffer");
      maps[side] = map_buffer(buffers[side]);
      require(maps[side], "cannot map NPU buffer");
    }
    status(prepare_network(net), "prepare");
    prepared = true;
    status(set_input(net, 0, buffers[0]), "bind input");
    status(set_output(net, 0, buffers[1]), "bind output");
  }
  Json run_raw(const Bytes &input, Bytes &result) {
    require(prepared && input.size() == sizes[0],
            "invalid NPU input length or closed network");
    result.resize(sizes[1]);
    auto start = Clock::now();
    memcpy(maps[0], input.data(), input.size());
    status(flush_buffer(buffers[0], VIP_BUFFER_OPER_TYPE_FLUSH), "flush input");
    auto begin = Clock::now();
    status(run_network(net), "run");
    auto ran = Clock::now();
    status(flush_buffer(buffers[1], VIP_BUFFER_OPER_TYPE_INVALIDATE),
           "invalidate output");
    memcpy(result.data(), maps[1], result.size());
    auto end = Clock::now();
    vip_inference_profile_t sample{};
    status(query_network(net, VIP_NETWORK_PROP_PROFILING, &sample), "profile");
    return {
        {"npu_seconds", std::chrono::duration<double>(ran - begin).count()},
        {"copy_in_seconds",
         std::chrono::duration<double>(begin - start).count()},
        {"copy_out_seconds", std::chrono::duration<double>(end - ran).count()},
        {"profile_us", sample.inference_time},
        {"profile_cycles", sample.total_cycle}};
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
  ~Network() { close(); }
};

#undef EA_VIP_FUNCTIONS
} // namespace ea::vip
