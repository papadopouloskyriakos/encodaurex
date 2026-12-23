#pragma once
#include "model.hpp"
#include <ATen/ATen.h>
namespace ea::model {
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
} // namespace ea::model
