#include "bench.hpp"
#include "container.hpp"
#include <chrono>
#include <iostream>
#include <set>
#ifdef EA_ORT
#include "cpu_session.hpp"
#endif

namespace ea {
namespace {
void integer(Bytes &out, uint64_t value, int size) {
  while (size--)
    out.push_back(value >> (size * 8));
}
Json info(const Music &music, size_t bytes) {
  Json segments = Json::array();
  for (auto part : music.frames)
    segments.push_back(
        {{"start", part.begin},
         {"end", part.end},
         {"tokens", part.tokens},
         {"scale", part.scale},
         {"audio_start", part.offset},
         {"samples", std::min<size_t>(47520, music.samples - part.offset)}});
  return {{"metadata", music.meta},
          {"segments", segments},
          {"header_bytes", music.frames[0].begin},
          {"bytes", bytes},
          {"duration", double(music.samples) / rate},
          {"serialized_kbit_s", bytes * 8. * rate / music.samples / 1000}};
}
std::string hex(const Bytes &data) {
  std::string text;
  for (auto byte : data) {
    text += "0123456789abcdef"[byte >> 4];
    text += "0123456789abcdef"[byte & 15];
  }
  return text;
}
Json sides(const std::vector<std::string> &args) {
  require(args.size() == 5, "expected two side paths and one music container");
  const Bytes magic{'E', 'A', '-', 'S', 'I', 'D', 'E', 0};
  if (args[1] == "split") {
    auto data = load(args[2], limit);
    inspect(data);
    require(args[3] != args[4], "side outputs must differ");
    Output first(args[3]), second(args[4]);
    auto hash = digest(data);
    size_t middle = (data.size() + 1) / 2;
    for (int side = 0; side < 2; side++) {
      Bytes fragment = magic;
      fragment.push_back(1);
      fragment.push_back(side);
      integer(fragment, data.size(), 8);
      integer(fragment, side ? middle : 0, 8);
      fragment.insert(fragment.end(), hash.begin(), hash.end());
      fragment.insert(fragment.end(),
                      side ? data.begin() + middle : data.begin(),
                      side ? data.end() : data.begin() + middle);
      Writer writer(side ? second : first);
      encode(writer, fragment, 2);
      writer.finish();
    }
    return {{"bytes", data.size()}, {"sides", 2}};
  }
  std::array<Bytes, 2> fragments;
  std::array<Json, 2> reports;
  for (int idx : {2, 3}) {
    Wave input(args[idx]);
    auto decoded = decode(input.signal, 2);
    auto &bytes = decoded.bytes;
    require(bytes.size() >= 58 &&
                std::equal(magic.begin(), magic.end(), bytes.begin()) &&
                bytes[8] == 1 && bytes[9] < 2 && fragments[bytes[9]].empty(),
            "invalid or duplicate tape side");
    auto slot = bytes[9];
    Json arrivals = Json::array();
    for (auto item : decoded.report.at("arrivals")) {
      size_t begin = item.at("offset"),
             end = begin + item.at("bytes").get<size_t>();
      begin = std::max<size_t>(58, begin);
      if (end > begin) {
        item["offset"] = begin - 58;
        item["bytes"] = end - begin;
        arrivals.push_back(item);
      }
    }
    reports[slot] = {{"arrivals", arrivals}, {"transport", decoded.report}};
    fragments[slot] = std::move(bytes);
  }
  const auto &first = fragments[0], &second = fragments[1];
  auto size = word(first, 10, 8);
  require(size <= limit && size == word(second, 10, 8) &&
              word(first, 18, 8) == 0 &&
              word(second, 18, 8) == first.size() - 58 &&
              first.size() + second.size() - 116 == size &&
              std::equal(first.begin() + 26, first.begin() + 58,
                         second.begin() + 26),
          "sides do not form one recording");
  Bytes data(first.begin() + 58, first.end());
  data.insert(data.end(), second.begin() + 58, second.end());
  auto hash = digest(data);
  require(std::equal(hash.begin(), hash.end(), first.begin() + 26),
          "two-side digest mismatch");
  inspect(data);
  Output output(args[4]);
  output.write(data.data(), data.size());
  output.commit();
  return {{"bytes", data.size()},
          {"sides", 2},
          {"reception", reports},
          {"split", first.size() - 58},
          {"sha256", hex(hash)}};
}
#ifdef EA_ORT
Bytes cpu_encode(const Path &input, const Path &model, int books) {
  Wave source(input);
  size_t samples = source.signal.frames;
  require(samples && samples <= rate * 120,
          "encoder expects up to 120 seconds");
  auto metadata = Json::parse(load(model / "manifest.json", 1024 * 1024));
  auto graph = load(model / "encoder.onnx", 100000000);
  require(metadata.at("contract") == "encodaurex-48khz-encoder-fp32-v1" &&
              metadata.at("checkpoint_sha256") ==
                  "7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc"
                  "0961" &&
              metadata.at("graph_sha256") == hex(digest(graph)) &&
              metadata.at("graph_bytes") == graph.size(),
          "encoder graph does not match manifest");
  OrtRuntime runtime;
  Ort::Env env(ORT_LOGGING_LEVEL_WARNING, "encodaurex");
  Ort::SessionOptions options;
  options.SetIntraOpNumThreads(1);
  options.SetInterOpNumThreads(1);
  options.AddConfigEntry("session.intra_op.allow_spinning", "0");
  options.AddConfigEntry("session.inter_op.allow_spinning", "0");
  Ort::Session session(env, graph.data(), graph.size(), options);
  auto memory =
      Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
  std::string header =
      "{\"m\": \"encodec_48khz\", \"al\": " + std::to_string(samples) +
      ", \"nc\": " + std::to_string(books) + ", \"lm\": false}";
  Bytes data{'E', 'C', 'D', 'C', 0};
  integer(data, header.size(), 4);
  data.insert(data.end(), header.begin(), header.end());
  for (size_t offset = 0; offset < samples; offset += 47520) {
    size_t count = std::min<size_t>(rate, samples - offset),
           tokens = (count + 319) / 320;
    std::vector<float> audio(count * 2);
    for (size_t idx = 0; idx < count; idx++) {
      auto pair = source.signal.sample(offset + idx);
      for (int side = 0; side < 2; side++)
        audio[side * count + idx] = pair[side] / 32768.;
    }
    int64_t shape[] = {1, 2, int64_t(count)};
    auto tensor = Ort::Value::CreateTensor<float>(memory, audio.data(),
                                                  audio.size(), shape, 3);
    const char *name = "audio", *outputs[] = {"codes", "scale"};
    auto values =
        session.Run(Ort::RunOptions{nullptr}, &name, &tensor, 1, outputs, 2);
    auto dimensions = values[0].GetTensorTypeAndShapeInfo(),
         level_dims = values[1].GetTensorTypeAndShapeInfo();
    require(dimensions.GetElementType() ==
                    ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64 &&
                dimensions.GetShape() ==
                    std::vector<int64_t>{1, 4, int64_t(tokens)} &&
                level_dims.GetElementType() ==
                    ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT &&
                level_dims.GetElementCount() == 1,
            "unexpected encoder outputs");
    float scale = values[1].GetTensorData<float>()[0];
    require(std::isfinite(scale) && scale >= 0, "invalid encoder scale");
    integer(data, std::bit_cast<uint32_t>(scale), 4);
    auto codes = values[0].GetTensorData<int64_t>();
    uint32_t packed = 0;
    int bits = 0;
    for (size_t token = 0; token < tokens; token++)
      for (int book = 0; book < books; book++) {
        auto code = codes[book * tokens + token];
        require(code >= 0 && code < 1024, "invalid encoder code");
        packed |= uint32_t(code) << bits;
        bits += 10;
        while (bits >= 8) {
          data.push_back(packed & 255);
          packed >>= 8;
          bits -= 8;
        }
      }
    if (bits)
      data.push_back(packed);
  }
  inspect(data);
  return data;
}
struct Renderer {
  CpuSession session;
  std::vector<float> weight, denominator, left, right;
  size_t clipped = 0;
  Renderer(const Path &model, int threads)
      : session(model, threads), denominator(48000), left(48000), right(48000) {
  }
  std::vector<int16_t> segment(const Bytes &data, const Music &music,
                               const Part &part) {
    if (weight.empty()) {
      auto first = part.tokens * 320;
      weight.resize(first);
      for (size_t idx = 0; idx < first; idx++)
        weight[idx] =
            .5f - std::abs(float(double(idx + 1) / (first + 1)) - .5f);
    }
    auto audio_tensor = session.segment(data, part, music.books);
    size_t length = part.tokens * 320;
    const float *audio = audio_tensor.GetTensorData<float>();
    for (size_t idx = 0; idx < part.count; idx++) {
      left[idx] += audio[idx] * part.scale * weight[idx];
      right[idx] += audio[length + idx] * part.scale * weight[idx];
      denominator[idx] += weight[idx];
    }
    auto ready = std::min<size_t>(47520, part.count);
    std::vector<int16_t> pcm(2 * ready);
    for (size_t idx = 0; idx < ready; idx++)
      for (int side = 0; side < 2; side++) {
        float value = (side ? right : left)[idx] / denominator[idx];
        require(std::isfinite(value), "nonfinite decoded audio");
        clipped += std::abs(value) >= 1;
        pcm[idx * 2 + side] =
            lrint(std::clamp(value * 32768.f, -32768.f, 32767.f));
      }
    for (auto buffer : {&left, &right, &denominator}) {
      std::copy(buffer->begin() + 47520, buffer->end(), buffer->begin());
      std::fill(buffer->begin() + 480, buffer->end(), 0.f);
    }
    return pcm;
  }
};
Json cpu_decode(const Bytes &data, const Music &music, const Path &model,
                const std::optional<Path> &path, int threads) {
  using Clock = std::chrono::steady_clock;
  const auto start = Clock::now();
  Renderer renderer(model, threads);
  std::unique_ptr<Output> output;
  std::unique_ptr<Writer> writer;
  if (path) {
    output = std::make_unique<Output>(*path);
    writer = std::make_unique<Writer>(*output);
  }
  const double cold =
      std::chrono::duration<double>(Clock::now() - start).count();
  Json latencies = Json::array();
  for (const auto &part : music.frames) {
    auto segment_start = Clock::now();
    auto pcm = renderer.segment(data, music, part);
    auto ready = pcm.size() / 2;
    if (writer)
      writer->pcm(pcm.data(), ready);
    else
      require(fwrite(pcm.data(), 4, ready, stdout) == ready,
              "PCM output failed");
    latencies.push_back(
        std::chrono::duration<double>(Clock::now() - segment_start).count());
  }
  if (writer)
    writer->finish();
  return {{"samples", music.samples},
          {"segments", music.frames.size()},
          {"clipped_samples", renderer.clipped},
          {"cold_seconds", cold},
          {"segment_seconds", latencies},
          {"backend", "ONNX Runtime CPU"}};
}
#endif
} // namespace
Json music_command(const std::vector<std::string> &args) {
  require(args.size() >= 3, "expected a music command");
#ifdef EA_ORT
  if (args[0] == "player" && args[1] == "live") {
    require(args.size() == 4 && args[2] == "--model",
            "expected player live --model DIRECTORY < carrier.wav > audio.pcm");
    using Clock = std::chrono::steady_clock;
    auto start = Clock::now();
    Renderer renderer(args[3], 1);
    size_t segments = 0, samples = 0;
    double queued_until = 0;
    Json first = nullptr, audible = nullptr, gaps = Json::array();
    size_t expected_samples = 0;
    auto receipt = stream_transport([&](const Bytes &prefix) {
      if (prefix.size() < 9 || prefix.size() < 9 + word(prefix, 5, 4))
        return;
      auto music = inspect(prefix, true);
      expected_samples = music.samples;
      while (segments < music.frames.size()) {
        auto pcm = renderer.segment(prefix, music, music.frames[segments++]);
        double now =
            std::chrono::duration<double>(Clock::now() - start).count();
        if (first.is_null())
          first = now;
        else if (now > queued_until + .01)
          gaps.push_back({{"start", queued_until}, {"resumed", now}});
        if (audible.is_null()) {
          auto sample = std::find_if(pcm.begin(), pcm.end(), [](int16_t value) {
            return abs(int(value)) >= 32;
          });
          if (sample != pcm.end())
            audible = std::max(queued_until, now) +
                      double((sample - pcm.begin()) / 2) / rate;
        }
        queued_until =
            std::max(queued_until, now) + double(pcm.size() / 2) / rate;
        require(fwrite(pcm.data(), 2, pcm.size(), stdout) == pcm.size() &&
                    !fflush(stdout),
                "live PCM sink closed");
        samples += pcm.size() / 2;
      }
    });
    if (receipt.at("final_integrity") == true &&
        (!samples || samples != expected_samples)) {
      receipt["final_integrity"] = false;
      receipt["reason"] = "incomplete ECDC payload";
    }
    receipt["first_pcm_seconds"] = first;
    receipt["first_sound_seconds"] = audible;
    receipt["gaps"] = gaps;
    receipt["samples_emitted"] = samples;
    receipt["segments_emitted"] = segments;
    return receipt;
  }
#endif
  if (args[0] == "player" && (args[1] == "split" || args[1] == "recover"))
    return sides(args);
  if (args[0] == "player")
    return virtual_player(args);
  if (args[0] == "codec" && args[1] == "encode") {
#ifdef EA_ORT
    require(args.size() >= 6,
            "expected codec encode INPUT.wav OUTPUT.ecdc --model DIRECTORY");
    Path model;
    int books = 4;
    for (size_t idx = 4; idx < args.size(); idx++) {
      auto name = args[idx];
      require(idx + 1 < args.size(), "missing encoder option");
      auto value = args[++idx];
      if (name == "--model")
        model = value;
      else if (name == "--bandwidth" && (value == "3" || value == "6"))
        books = value == "3" ? 2 : 4;
      else
        throw Error("unsupported encoder option");
    }
    require(!model.empty(),
            "set --model to your verified encoder graph directory");
    Output target(args[3]);
    auto data = cpu_encode(args[2], model, books);
    target.write(data.data(), data.size());
    target.commit();
    return info(inspect(data), data.size());
#else
    throw Error("this build lacks the ONNX runtime SDK");
#endif
  }
  auto bytes = load(args[2], limit);
  auto music = inspect(bytes);
  if (args[0] == "codec" && args[1] == "inspect" && args.size() == 3)
    return info(music, bytes.size());
  require((args[0] == "cpu" || args[0] == "codec") &&
              (args[1] == "decode" || args[1] == "stream"),
          "unsupported native music operation");
#ifdef EA_ORT
  bool stream = args[1] == "stream";
  size_t idx = stream ? 3 : 4;
  require(args.size() >= idx, "missing music output path");
  Path model;
  int threads = 1;
  for (; idx < args.size(); idx++) {
    auto name = args[idx];
    require(idx + 1 < args.size(), "missing CPU option value");
    auto value = args[++idx];
    if (name == "--model")
      model = value;
    else if (name == "--threads" && (value == "1" || value == "2"))
      threads = std::stoi(value);
    else
      throw Error("unsupported CPU option");
  }
  require(!model.empty(), "set --model to your verified CPU model directory");
  return cpu_decode(bytes, music, model,
                    stream ? std::nullopt : std::optional<Path>(args[3]),
                    threads);
#else
  throw Error("this build lacks the ONNX Runtime SDK");
#endif
}
} // namespace ea
