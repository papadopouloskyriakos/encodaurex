#include "benchmark.hpp"
#include "decode_api.hpp"
#include <iostream>
namespace {
using namespace ea;
struct Handle {
  void *value = nullptr;
  ~Handle() {
    if (value)
      ea_decode_destroy(value);
  }
};
void run(const Path &runtime, const Path &split, const Path &fallback,
         const Path &fixtures) {
  require(!getenv("EA_GO_FILE") && !getenv("EA_READY_FILE"),
          "offline gate refuses a released hardware worker");
  benchmark::Options options;
  options.model = fallback;
  auto cpu = benchmark::inference_engine(options);
  Handle handle;
  require(!ea_decode_create(&handle.value, runtime.c_str(), split.c_str(),
                            fallback.c_str()),
          "cannot create verified decoder");
  require(ea_decode_activate(handle.value, "/unused", "/unused") &&
              std::string_view(ea_decode_error()).find("guard") !=
                  std::string_view::npos,
          "expected guard refusal before artifact access");
  for (auto name : {"input-3k.ecdc", "input-6k.ecdc"}) {
    auto data = load(fixtures / name, limit);
    auto music = inspect(data);
    bool tail = false, full = false;
    for (const auto &part : music.frames) {
      auto size = part.end - part.begin - 4;
      std::vector<float> output(part.tokens * 640);
      unsigned profile = 99;
      auto decode = [&](size_t bytes) {
        return ea_decode_segment(handle.value, data.data() + part.begin + 4,
                                 bytes, music.books, part.tokens, part.scale,
                                 output.data(), output.size(), &profile);
      };
      require(decode(0) != 0, "empty segment accepted");
      if (part.tokens == 150) {
        full = true;
        require(decode(size) != 0 &&
                    std::string_view(ea_decode_error()).find("not active") !=
                        std::string_view::npos,
                "inactive NPU silently fell back");
      } else {
        tail = true;
        require(!decode(size) && !profile, "CPU tail failed");
        auto reference = cpu->decode(data, part, music.books);
        for (size_t index = 0; index < output.size(); ++index) {
          double expected = reference[index] * part.scale;
          require(std::abs(output[index] - expected) <=
                      1e-7 + 1e-6 * std::abs(expected),
                  "CPU tail sample mismatch");
        }
      }
    }
    require(full && tail,
            "independent fixture needs both full and tail segments");
  }
  int status = ea_decode_destroy(handle.value);
  handle.value = nullptr;
  require(!status, "native release failed");
}
} // namespace
int main(int argc, char **argv) {
  try {
    ea::require(argc == 5, "expected runtime, split, fallback and fixtures");
    run(argv[1], argv[2], argv[3], argv[4]);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
