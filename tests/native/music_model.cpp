#include "container.hpp"
#include "reference.hpp"
#include "system.hpp"
#include <ATen/Parallel.h>
#include <c10/core/InferenceMode.h>
namespace {
using namespace ea;
using namespace ea::safety;
namespace fs = std::filesystem;
void run(const Path &root, const Path &weights, const Path &encoder,
         const Path &decoder) {
  c10::InferenceMode mode;
  at::set_num_threads(1);
  auto storage = model::read_weights(weights);
  model::Reference reference{storage};
  auto full = root / "full.wav";
  effects({"music", full, "--seconds", "1"});
  Wave source(full);
  check(source.bits == 16 && source.signal.frames == 48000,
        "invalid music stimulus");
  for (int count : {1, 319, 320, 481, 47520, 47681, 47840, 48000}) {
    auto clip = root / ("input-" + std::to_string(count) + ".wav");
    {
      Output out(clip);
      Writer writer(out);
      writer.pcm(reinterpret_cast<const int16_t *>(source.pcm().data()), count);
      writer.finish();
    }
    for (int bandwidth : {3, 6}) {
      auto stem = std::to_string(count) + "-" + std::to_string(bandwidth);
      auto encoded = root / (stem + ".ecdc"), wav = root / (stem + ".wav");
      music_command({"codec", "encode", clip, encoded, "--model", encoder,
                     "--bandwidth", std::to_string(bandwidth)});
      auto bytes = load(encoded, limit);
      auto music = inspect(bytes);
      check(music.samples == size_t(count) &&
                music.books == size_t(bandwidth * 2 / 3),
            "wrong encoded layout");
      auto numerator = at::zeros({2, count}), denominator = at::zeros({count});
      auto width = int64_t(music.frames.front().tokens * 320);
      auto weight =
          .5f -
          (at::arange(1, width + 1, at::kFloat) / (width + 1) - .5f).abs();
      for (auto &part : music.frames) {
        auto audio = at::empty({1, 2, int64_t(part.count)}, at::kFloat);
        float *samples = audio.data_ptr<float>();
        for (size_t index = 0; index < part.count; ++index) {
          auto sample = source.signal.sample(part.offset + index);
          for (size_t channel : {0u, 1u})
            samples[channel * part.count + index] =
                float(sample[channel] / 32768.);
        }
        auto [wanted, scale] = reference.encode(audio);
        auto codes = unpack_codes(bytes, part, music.books);
        check(std::abs(part.scale - scale) <= 1e-10 + 2e-5 * std::abs(scale),
              "normalization scale differs");
        auto selected = wanted.narrow(1, 0, music.books).contiguous();
        check(std::equal(codes.begin(),
                         codes.begin() + part.tokens * music.books,
                         selected.data_ptr<int64_t>()),
              "codebook indices differ");
        auto decoded = reference.decode(wanted, int(music.books))[0].narrow(
                           1, 0, part.count) *
                       scale;
        auto window = weight.narrow(0, 0, part.count);
        numerator.narrow(1, part.offset, part.count) += decoded * window;
        denominator.narrow(0, part.offset, part.count) += window;
      }
      auto expected = ((numerator / denominator).t() * 32768)
                          .round()
                          .clamp(-32768, 32767)
                          .to(at::kShort)
                          .contiguous();
      music_command({"cpu", "decode", encoded, wav, "--model", decoder});
      Wave result(wav);
      check(result.bits == 16 && result.signal.frames == size_t(count),
            "wrong PCM frame count");
      for (int index = 0; index < count; ++index) {
        auto frame = result.signal.sample(index);
        for (int channel : {0, 1})
          check(std::abs(frame[channel] -
                         expected.data_ptr<int16_t>()[2 * index + channel]) <=
                    1,
                "native PCM differs from checkpoint");
      }
    }
  }
}
} // namespace
int main(int argc, char **argv) {
  try {
    check(argc == 4, "expected weights, encoder and decoder");
    char pattern[] = "/tmp/ea-music-gate-XXXXXX";
    check(mkdtemp(pattern), "fixture directory");
    struct Temp {
      Path path;
      ~Temp() {
        std::error_code error;
        fs::remove_all(path, error);
      }
    } root{pattern};
    run(root.path, argv[1], argv[2], argv[3]);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
