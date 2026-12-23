#include "benchmark.hpp"
#include "reference.hpp"
#include <ATen/Parallel.h>
#include <c10/core/InferenceMode.h>
namespace ea::benchmark {
namespace {
struct Codec final : Engine {
  model::Weights weights;
  model::Reference reference;
  explicit Codec(const Path &path)
      : weights(model::read_weights(path)), reference{weights} {
    settings = {{"backend", "ATen CPU"},
                {"checkpoint_sha256", model::checkpoint},
                {"threads", 1}};
  }
  std::vector<float> decode(const Bytes &data, const Part &part,
                            size_t books) override {
    c10::InferenceMode inference;
    auto unpacked = unpack_codes(data, part, books);
    auto codes =
        at::from_blob(unpacked.data(), {1, 4, int64_t(part.tokens)}, at::kLong);
    auto audio = reference.decode(codes, books);
    require(audio.numel() == int64_t(640 * part.tokens), "invalid ATen output");
    auto samples = audio.data_ptr<float>();
    return {samples, samples + audio.numel()};
  }
};
} // namespace
std::unique_ptr<Engine> codec_engine(const Options &opts) {
  at::set_num_threads(1);
  at::set_num_interop_threads(1);
  return std::make_unique<Codec>(opts.model);
}
} // namespace ea::benchmark
