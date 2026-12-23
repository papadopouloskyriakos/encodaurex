#include "vip_network.hpp"
#include <iostream>
namespace {
using namespace ea;
using namespace ea::vip;
constexpr auto ok = vip_status_e(0), failed = vip_status_e(-1);
struct Fixture {
  PortContract contract;
  std::string failure;
  unsigned allocated = 0, unmapped = 0, freed = 0, destroyed = 0, finished = 0,
           inits = 0;
  std::array<Bytes, 2> memory;
};
Fixture fixture;
template <class Op> void rejects(Op op) {
  bool refused = false;
  try {
    op();
  } catch (const Error &) {
    refused = true;
  }
  require(refused, "invalid VIPLite call accepted");
}
vip_status_e port(bool output, vip_enum property, void *target) {
  auto shape = output ? fixture.contract.output : fixture.contract.input;
  auto &value = *static_cast<uint32_t *>(target);
  if (property == VIP_BUFFER_PROP_NUM_OF_DIMENSION)
    value = 4;
  else if (property == VIP_BUFFER_PROP_SIZES_OF_DIMENSION) {
    if (fixture.failure == "shape")
      ++shape[0];
    memcpy(target, shape.data(), sizeof(shape));
  } else if (property == VIP_BUFFER_PROP_DATA_FORMAT)
    value = output && fixture.contract.dfp13 ? VIP_BUFFER_FORMAT_INT16
                                             : fixture.contract.format;
  else if (property == VIP_BUFFER_PROP_QUANT_FORMAT)
    value = output && fixture.contract.dfp13
                ? VIP_BUFFER_QUANTIZE_DYNAMIC_FIXED_POINT
                : VIP_BUFFER_QUANTIZE_NONE;
  else if (property == VIP_BUFFER_PROP_FIXED_POINT_POS)
    value = fixture.failure == "dfp" ? 12 : 13;
  else
    return failed;
  return ok;
}
void bind(Network &net) {
  net.get_version = []() -> vip_uint32_t {
    return fixture.failure == "version" ? 0 : 0x20003;
  };
  net.init = []() {
    ++fixture.inits;
    return ok;
  };
  net.destroy = []() {
    ++fixture.destroyed;
    return ok;
  };
  net.query_hardware = [](vip_query_hardware_property_e prop, vip_uint32_t,
                          void *target) {
    *static_cast<uint32_t *>(target) = prop ? 1 : 0x1000003b;
    return ok;
  };
  net.create_network = [](const void *, vip_uint32_t, vip_create_network_type_e,
                          vip_network *handle) {
    *handle = reinterpret_cast<vip_network>(&fixture);
    return ok;
  };
  net.query_network = [](vip_network, vip_enum prop, void *target) {
    if (prop == VIP_NETWORK_PROP_PROFILING)
      *static_cast<vip_inference_profile_t *>(target) = {12, 81};
    else
      *static_cast<unsigned *>(target) = 1;
    return ok;
  };
  net.set_network = [](vip_network, vip_enum, void *value) {
    return *static_cast<unsigned *>(value) == 3000 ? ok : failed;
  };
  net.query_input = [](vip_network, vip_uint32_t, vip_enum prop, void *target) {
    return port(false, prop, target);
  };
  net.query_output = [](vip_network, vip_uint32_t, vip_enum prop,
                        void *target) { return port(true, prop, target); };
  net.create_buffer = [](vip_buffer_create_params_t *params, vip_uint32_t,
                         vip_buffer *out) {
    auto &buf = fixture.memory.at(fixture.allocated++);
    Shape shape{};
    std::copy_n(params->sizes, 4, shape.begin());
    buf.resize(port_bytes(
        shape, static_cast<vip_buffer_format_e>(params->data_format)));
    *out = reinterpret_cast<vip_buffer>(&buf);
    return ok;
  };
  net.get_buffer_size = [](vip_buffer buf) -> vip_uint32_t {
    return fixture.failure == "size" ? 1
                                     : reinterpret_cast<Bytes *>(buf)->size();
  };
  net.map_buffer = [](vip_buffer buf) -> void * {
    return reinterpret_cast<Bytes *>(buf)->data();
  };
  net.flush_buffer = [](vip_buffer, vip_buffer_operation_type_e) { return ok; };
  net.prepare_network = [](vip_network) { return ok; };
  net.set_input =
      net.set_output = [](vip_network, vip_uint32_t, vip_buffer) { return ok; };
  net.run_network = [](vip_network) {
    if (fixture.failure == "run")
      return failed;
    if (fixture.contract.format == VIP_BUFFER_FORMAT_FP32) {
      std::array<float, 4> values;
      memcpy(values.data(), fixture.memory[0].data(), sizeof(values));
      for (auto &val : values)
        val = std::max(0.f, val);
      memcpy(fixture.memory[1].data(), values.data(), sizeof(values));
    }
    return ok;
  };
  net.finish_network = [](vip_network) {
    ++fixture.finished;
    return ok;
  };
  net.destroy_network = [](vip_network) { return ok; };
  net.unmap_buffer = [](vip_buffer) {
    ++fixture.unmapped;
    return ok;
  };
  net.destroy_buffer = [](vip_buffer) {
    ++fixture.freed;
    return fixture.failure == "release" ? failed : ok;
  };
}
void test(const std::string &scenario) {
  Network net;
  bind(net);
  fixture.failure = scenario;
  if (scenario == "header") {
    Bytes header{'V', 'P', 'M', 'N', 0, 0, 2, 0, 0x3b, 0, 0, 0x10};
    check_header(header);
    header[8] = 0x20;
    rejects([&] { check_header(header); });
    rejects([&] { check_header({}); });
    return;
  }
  if (scenario == "control") {
    fixture.contract = {
        {4, 1, 1, 1}, {4, 1, 1, 1}, VIP_BUFFER_FORMAT_FP32, false};
  }
  if (scenario == "stage2" || scenario == "stage3") {
    fixture.contract.dfp13 = false;
    fixture.contract.output =
        scenario == "stage2" ? Shape{6000, 1, 128, 1} : Shape{24000, 1, 64, 1};
  }
  if (scenario == "version" || scenario == "dfp" || scenario == "shape" ||
      scenario == "size") {
    rejects([&] { net.configure(fixture.contract); });
    require(net.close() && fixture.destroyed == fixture.inits &&
                fixture.freed == fixture.allocated &&
                (scenario != "version" || !fixture.inits),
            "failed setup leaked resources");
    return;
  }
  net.configure(fixture.contract);
  auto sizes = net.sizes;
  Bytes input(sizes[0]), output;
  rejects([&] { net.run_raw({}, output); });
  if (scenario == "run")
    rejects([&] { net.run_raw(input, output); });
  else
    for (float first : {-2.f, 7.f}) {
      if (scenario == "control")
        memcpy(input.data(), &first, 4);
      auto report = net.run_raw(input, output);
      require(output.size() == sizes[1] && report.at("profile_us") == 12 &&
                  report.at("profile_cycles") == 81,
              "invalid raw result");
      if (scenario == "control") {
        float value;
        memcpy(&value, output.data(), 4);
        require(value == std::max(0.f, first), "control bytes changed");
      }
    }
  require(net.close() == (scenario != "release") && fixture.allocated == 2 &&
              fixture.freed == 2 && fixture.unmapped == 2 &&
              fixture.finished == 1 && fixture.destroyed == 1,
          "network teardown mismatch");
}
} // namespace
int main(int argc, char **argv) {
  try {
    require(argc == 2, "scenario required");
    test(argv[1]);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
