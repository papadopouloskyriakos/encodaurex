#include "bench.hpp"
#include <iostream>
#include <random>
#include <unistd.h>

namespace {
using namespace ea;
auto checksum(const Bytes &bytes) {
  std::string result;
  for (auto byte : digest(bytes)) {
    result += "0123456789abcdef"[byte >> 4];
    result += "0123456789abcdef"[byte & 15];
  }
  return result;
}
void wire(const Path &root) {
  struct Vector {
    size_t bytes;
    const char *v1, *v2;
  };
  const Vector vectors[] = {
      {0, "4f9ccd4852c7ba75b0b968262b6f40e04070162a3d0c1bb934a1804e16184726",
       "69db60941f14d141594a9fef59410fd3df78d686cc62cd8514f2248f7533b82f"},
      {1, "b9015934a0f87197fb18690cee149cb87380cb7e0e191d3facd744077d20faa8",
       "9baac9239b493e01ba0d6cf19ff64badf3c4866b7e9112c90387e1baea666cc9"},
      {1024, "86d42f70335f0497db1515d6b7535c041647045096b244dc7ef3399a2e618aab",
       "806ce63022918b09c71fb0b7bbcc9d14cc8cc703cc1a0c2f5d0c2bef3b35a192"},
      {1025, "f80eb57338606d35755d8a59178c197e9f006f676a4e4cfcdb5a52634dbc20fd",
       "2c5694a2979ab1620c2618295e1409b1ef5cca03161fc59dfd0b30472625b03d"},
      {4097, "34aafd03d481cfcc4127137bbd5b4c1971ea6be7706c37d58781916540e5474a",
       "155defdf60397893e6b62c080b783927ca27d6789e803c4ab025c8572720d75b"},
      {9000, "69715a4011439c5a01ac6a4370343c08a789d1f9c84fded2a2771e4113f638c4",
       "f037b0c020903c6833e3179eef74b2a7a6217d2632fd24873b45f1fc32b16df1"}};
  auto path = root / "packet.wav";
  for (const auto &vector : vectors)
    for (int version : {1, 2}) {
      Bytes payload(vector.bytes);
      for (size_t index = 0; index < vector.bytes; ++index)
        payload[index] = uint8_t(index * 73 + index / 7);
      {
        Output output(path);
        Writer writer(output);
        encode(writer, payload, version);
        writer.finish();
      }
      require(checksum(load(path, 16'000'000)) ==
                  (version == 1 ? vector.v1 : vector.v2),
              "encoded waveform differs from independent reference");
      Wave wav(path);
      require(decode(wav.signal, version).bytes == payload,
              "payload differs after recovery");
      std::filesystem::remove(path);
    }
}
void trial(const Path &root, const std::string &scenario) {
  auto path = root / "trial.wav";
  {
    Output file(path);
    Writer writer(file);
    prepare(writer);
    writer.finish();
  }
  Wave wav(path);
  auto &original = wav.signal;
  Signal signal = original;
  std::vector<size_t> erased;
  std::string verdict = "fail", routing;
  auto frames = original.frames;
  if (scenario == "clean")
    verdict = "pass_clean";
  else if (scenario == "swapped" || scenario == "duplicated" ||
           scenario == "missing" || scenario == "clipped" ||
           scenario == "silence") {
    signal.sample = [&](size_t index) {
      auto sample = original.sample(index);
      if (scenario == "swapped")
        std::swap(sample[0], sample[1]);
      if (scenario == "duplicated")
        sample[1] = sample[0];
      if (scenario == "missing")
        sample[1] = 0;
      if (scenario == "clipped" && index == 64000)
        sample[0] = 32767;
      if (scenario == "silence")
        sample = {};
      return sample;
    };
    if (scenario != "clipped" && scenario != "silence")
      routing = scenario;
  } else if (scenario == "truncated")
    signal.frames = 8 * rate;
  else if (scenario == "partial-end")
    signal.frames -= 27840;
  else if (scenario == "missing-run-out")
    signal.frames -= 24000;
  else if (scenario == "padded-short-end") {
    signal.frames += rate - 27840;
    signal.sample = [&](size_t index) {
      return index < frames - 27840 ? original.sample(index) : Pair{};
    };
  } else if (scenario == "ambiguous") {
    signal.frames *= 2;
    signal.sample = [&](size_t index) {
      return original.sample(index % frames);
    };
  } else if (scenario == "one-erasure" || scenario == "two-erasures") {
    auto packets = scan(original).at("packets");
    for (const auto &packet : packets)
      if (packet.at("kind") == 1 && packet.at("group") == 0)
        erased.push_back(
            lrint(rate * (packet.at("start").get<double>() + .15)));
    require(erased.size() == 4, "missing first group");
    erased.resize(scenario == "one-erasure" ? 1 : 2);
    signal.sample = [&](size_t index) {
      for (auto first : erased)
        if (index >= first && index < first + 3840)
          return Pair{};
      return original.sample(index);
    };
    if (erased.size() == 1)
      verdict = "pass_repaired";
  } else if (scenario == "late-hiss-speed") {
    signal.frames = size_t(frames / 1.017) + 7 * rate;
    signal.sample = [&](size_t index) {
      double position = (double(index) - 4 * rate) * 1.017;
      position += 6 * sin(2 * pi * position / rate * .55);
      auto data =
          position >= 0 && position < frames ? original.at(position) : Pair{};
      uint32_t noise = uint32_t(index + 1) * 2654435761u;
      data[0] = data[0] * .075 + int(noise % 11) - 5;
      data[1] = data[1] * .12 + int((noise >> 16) % 11) - 5;
      return data;
    };
    verdict = "pass_clean";
  } else
    throw Error("unknown trial fixture");
  auto report = analyze(signal);
  if (report.at("verdict") != verdict)
    throw Error(scenario + " unexpected verdict: " + report.dump());
  if (!routing.empty())
    require(report.at("channel_order") == routing, "incorrect route diagnosis");
  if (verdict != "fail")
    require(report.at("exact_bytes") == true, "pass without exact bytes");
  if (scenario == "clipped")
    require(report.at("clipped_samples") == 1 &&
                report.at("exact_bytes") == true,
            "incorrect clipping diagnosis");
  if (scenario == "one-erasure")
    require(report.at("repaired_blocks") == 1, "incorrect repair count");
  if (scenario == "late-hiss-speed")
    require(std::abs(report.at("speed_difference_percent").get<double>() -
                     1.7) < .18,
            "speed estimate differs");
}
} // namespace
int main(int argc, char **argv) {
  try {
    ea::require(argc == 2, "expected test scenario");
    char pattern[] = "/tmp/ea-transport-XXXXXX";
    ea::require(mkdtemp(pattern), "no temporary directory");
    struct Cleanup {
      ea::Path path;
      ~Cleanup() {
        std::error_code error;
        std::filesystem::remove_all(path, error);
      }
    } root{pattern};
    if (std::string(argv[1]) == "wire")
      wire(root.path);
    else
      trial(root.path, argv[1]);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
