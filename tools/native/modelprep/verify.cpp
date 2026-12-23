#include "model.hpp"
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
struct Reference {
  const Weights &weights;
  Tensor get(int index, const Shape &shape) const {
    const auto &bytes = weights.at(index);
    auto values = at::empty(shape, at::kFloat);
    require(size_t(values.numel()) * sizeof(float) == bytes.size(),
            "wrong reference tensor size");
    memcpy(values.data_ptr<float>(), bytes.data(), bytes.size());
    return values;
  }
  Tensor norm(const Tensor &data, int start, int channels) const {
    return at::group_norm(data, 1, get(start, {channels}),
                          get(start + 1, {channels}), 1e-5);
  }
  Tensor conv(Tensor data, int start, int in, int out, int kernel,
              int stride = 1) const {
    int right = (kernel - stride) / 2, left = kernel - stride - right;
    right += (stride - data.size(2) % stride) % stride;
    int extra = std::max<int64_t>(0, 1 + std::max(left, right) - data.size(2));
    if (extra)
      data = at::constant_pad_nd(data, {0, extra}, 0);
    if (left || right)
      data = at::reflection_pad1d(data, {left, right});
    if (extra)
      data = data.narrow(2, 0, data.size(2) - extra);
    return norm(at::conv1d(data, get(start, {out, in, kernel}),
                           get(start + 1, {out}), {stride}),
                start + 2, out);
  }
  Tensor block(const Tensor &data, int start, int channels) const {
    auto branch = conv(at::elu(data), start, channels, channels / 2, 3);
    return conv(data, start + 8, channels, channels, 1) +
           conv(at::elu(branch), start + 4, channels / 2, channels, 1);
  }
  Tensor lstm(const Tensor &data, int start) const {
    std::vector<Tensor> params;
    for (int layer = 0; layer < 2; ++layer)
      for (int index = 0; index < 4; ++index)
        params.push_back(get(start + 4 * layer + index,
                             index < 2 ? Shape{2048, 512} : Shape{2048}));
    auto zeros = at::zeros({2, 1, 512});
    auto series = data.permute({2, 0, 1});
    auto [output, hidden, cell] = at::lstm(series, {zeros, zeros}, params, true,
                                           2, 0, false, false, false);
    return (output + series).permute({1, 2, 0});
  }
  std::pair<Tensor, float> encode(const Tensor &audio) const {
    auto scale = audio.mean(1, true).square().mean().sqrt() + 1e-8f;
    auto data = conv(audio / scale, 0, 2, 32, 7);
    int start = 4, channels = 32;
    for (int stride : {2, 4, 5, 8}) {
      data = conv(at::elu(block(data, start, channels)), start + 12, channels,
                  channels * 2, stride * 2, stride);
      channels *= 2;
      start += 16;
    }
    data = conv(at::elu(lstm(data, 68)), 76, 512, 128, 7).squeeze(0).t();
    std::vector<Tensor> codes;
    for (int index : {82, 86, 90, 94}) {
      auto book = get(index, {1024, 128});
      auto code = (-data.square().sum(1, true) +
                   2 * at::matmul(data, book.t()) - book.square().sum(1))
                      .argmax(1);
      codes.push_back(code);
      data = data - book.index_select(0, code);
    }
    return {at::stack(codes).unsqueeze(0), scale.item<float>()};
  }
  Tensor decode(const Tensor &codes, int books) const {
    Tensor data;
    for (int index = 0; index < books; ++index) {
      auto part = at::embedding(get(82 + 4 * index, {1024, 128}),
                                codes.select(1, index));
      data = index ? data + part : part;
    }
    data = lstm(conv(data.transpose(1, 2), 144, 128, 512, 7), 148);
    int start = 156, channels = 512;
    for (int stride : {8, 5, 4, 2}) {
      auto up = at::conv_transpose1d(
          at::elu(data), get(start, {channels, channels / 2, 2 * stride}),
          get(start + 1, {channels / 2}), {stride});
      channels /= 2;
      up = norm(up, start + 2, channels);
      data = block(up.narrow(2, stride - stride / 2, up.size(2) - stride),
                   start + 4, channels);
      start += 16;
    }
    return conv(at::elu(data), 220, 32, 2, 7).contiguous();
  }
};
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
