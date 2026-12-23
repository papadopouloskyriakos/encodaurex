#include "reference.hpp"
#include <ATen/ATen.h>
#include <ATen/Parallel.h>
#include <c10/core/InferenceMode.h>
#include <dlfcn.h>
#define ORT_API_MANUAL_INIT
#include <onnxruntime_cxx_api.h>
#include <random>

namespace ea::model {
namespace {
using at::Tensor;
template <typename Scalar>
Ort::Value value(Ort::MemoryInfo &memory, Tensor &tensor) {
  require(tensor.is_contiguous(), "invalid verification tensor layout");
  auto dims = tensor.sizes();
  return Ort::Value::CreateTensor<Scalar>(memory, tensor.data_ptr<Scalar>(),
                                          tensor.numel(), dims.data(),
                                          dims.size());
}
Json check_encoder(Ort::Session &session, const Reference &reference,
                   const Path &work) {
  auto memory =
      Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
  Json cases = Json::array();
  const char *inputs[] = {"audio"}, *outputs[] = {"codes", "scale"};
  std::mt19937 random(48);
  for (int length : {1, 19, 319, 320, 481, 1937, 47520, 48000, -1}) {
    bool music = length < 0;
    if (music)
      length = 48000;
    auto audio = at::empty({1, 2, length});
    if (music) {
      auto path = work / "regression.wav";
      effects({"music", path, "--seconds", "1"});
      Wave wav(path);
      for (int index = 0; index < length; ++index) {
        auto pair = wav.signal.sample(index);
        audio.data_ptr<float>()[index] = pair[0] / 32768.f;
        audio.data_ptr<float>()[length + index] = pair[1] / 32768.f;
      }
      std::filesystem::remove(path);
    } else {
      for (int index = 0; index < 2 * length; ++index)
        audio.data_ptr<float>()[index] =
            (int(random() % 65536) - 32768) / 262144.f;
    }
    auto [expected, scale] = reference.encode(audio);
    auto input = value<float>(memory, audio);
    auto actual =
        session.Run(Ort::RunOptions{nullptr}, inputs, &input, 1, outputs, 2);
    require(actual[0].GetTensorTypeAndShapeInfo().GetShape() ==
                    expected.sizes().vec() &&
                actual[1].GetTensorTypeAndShapeInfo().GetShape() == Shape{1},
            "wrong exported encoder shape");
    int64_t count = expected.numel();
    require(std::equal(expected.data_ptr<int64_t>(),
                       expected.data_ptr<int64_t>() + count,
                       actual[0].GetTensorData<int64_t>()),
            "encoder codes differ at " + std::to_string(length) +
                (music ? " music" : " noise"));
    double delta = std::abs(*actual[1].GetTensorData<float>() - scale);
    require(delta <= 1e-10 + 2e-5 * scale, "encoder scale differs");
    cases.push_back({{"samples", length},
                     {"signal", music ? "music" : "noise"},
                     {"exact_codes", count},
                     {"scale_error", delta}});
  }
  return cases;
}
Json check_decoder(Ort::Session &session, const Reference &reference,
                   Ort::Session *back = nullptr) {
  auto memory =
      Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
  Json cases = Json::array();
  std::mt19937 random(216);
  const char *inputs[] = {"codes", "use_four"}, *outputs[] = {"audio"};
  for (int tokens : back ? Shape{150} : Shape{1, 2, 3, 7, 149, 150})
    for (int books : {2, 4}) {
      auto codes = at::empty({1, 4, tokens}, at::kLong);
      for (int index = 0; index < 4 * tokens; ++index)
        codes.data_ptr<int64_t>()[index] = random() % 1024;
      auto rate = at::full({1}, float(books == 4));
      std::array args = {value<int64_t>(memory, codes),
                         value<float>(memory, rate)};
      const char *features[] = {"features"};
      auto actual = session.Run(Ort::RunOptions{nullptr}, inputs, args.data(),
                                2, back ? features : outputs, 1);
      auto expected = reference.decode(codes, books);
      if (back) {
        require(actual[0].GetTensorTypeAndShapeInfo().GetShape() ==
                    Shape{1, 512, 1, 150},
                "wrong split boundary");
        actual = back->Run(Ort::RunOptions{nullptr}, features, actual.data(), 1,
                           outputs, 1);
        expected = expected.unsqueeze(2);
      }
      require(actual[0].GetTensorTypeAndShapeInfo().GetShape() ==
                  expected.sizes().vec(),
              "wrong decoder shape");
      double maximum = 0;
      for (int64_t index = 0; index < expected.numel(); ++index) {
        double delta = std::abs(actual[0].GetTensorData<float>()[index] -
                                expected.data_ptr<float>()[index]);
        require(std::isfinite(delta), "nonfinite decoder output");
        maximum = std::max(maximum, delta);
      }
      require(maximum <= .002, "decoder parity failed for " +
                                   std::to_string(tokens) + " tokens, error " +
                                   std::to_string(maximum));
      cases.push_back(
          {{"tokens", tokens}, {"books", books}, {"max_float_error", maximum}});
    }
  return cases;
}
} // namespace
static Json check_graphs(const Weights &weights, const std::string &graph,
                         bool encoder, const Path &runtime, const Path &work,
                         const std::string *second) {
  auto close_library = [](void *handle) { dlclose(handle); };
  std::unique_ptr<void, decltype(close_library)> library(
      dlopen(runtime.c_str(), RTLD_NOW | RTLD_LOCAL), close_library);
  require(bool(library), "cannot load ONNX Runtime");
  auto base = reinterpret_cast<decltype(&OrtGetApiBase)>(
      dlsym(library.get(), "OrtGetApiBase"));
  require(base && base()->GetApi(ORT_API_VERSION), "incompatible ONNX Runtime");
  Ort::InitApi(base()->GetApi(ORT_API_VERSION));
  Ort::Env environment(ORT_LOGGING_LEVEL_WARNING, "model-export");
  Ort::SessionOptions options;
  options.SetIntraOpNumThreads(1);
  options.SetInterOpNumThreads(1);
  Ort::Session session(environment, graph.data(), graph.size(), options);
  c10::InferenceMode guard;
  at::set_num_threads(1);
  Reference reference{weights};
  if (second) {
    Ort::Session back(environment, second->data(), second->size(), options);
    return check_decoder(session, reference, &back);
  }
  return encoder ? check_encoder(session, reference, work)
                 : check_decoder(session, reference);
}
Json verify(const Weights &weights, const std::string &graph, bool encoder,
            const Path &runtime, const Path &work) {
  return check_graphs(weights, graph, encoder, runtime, work, nullptr);
}
Json verify_split(const Weights &weights,
                  const std::pair<std::string, std::string> &graphs,
                  const Path &runtime) {
  return check_graphs(weights, graphs.first, false, runtime, {},
                      &graphs.second);
}
} // namespace ea::model
