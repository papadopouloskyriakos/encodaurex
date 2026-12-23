#include "bench.hpp"
#include <map>
#include <random>
#include <sstream>

namespace ea {
namespace {
double number(const std::string &text) {
  size_t end;
  double result = std::stod(text, &end);
  require(end == text.size() && std::isfinite(result),
          "expected a finite number");
  return result;
}
struct Drop {
  int side;
  size_t begin, end;
  double gain;
};
} // namespace
Json effects(const std::vector<std::string> &args) {
  bool music = args[0] == "music", speed = args[0] == "simulate";
  std::map<std::string, double> options =
      music   ? std::map<std::string, double>{{"--seconds", 6}}
      : speed ? std::map<std::string, double>{{"--offset", 0},
                                              {"--wow", 0},
                                              {"--flutter", 0},
                                              {"--wow-hz", .55},
                                              {"--flutter-hz", 6},
                                              {"--wow-phase", 0},
                                              {"--flutter-phase", 0},
                                              {"--lead", 0}}
              : std::map<std::string, double>{{"--gain-left", 1},
                                              {"--gain-right", 1},
                                              {"--noise", 0},
                                              {"--leakage", 0},
                                              {"--seed", 0}};
  std::vector<std::string> paths;
  std::vector<Drop> drops;
  for (size_t idx = 1; idx < args.size(); idx++) {
    auto name = args[idx];
    if (options.contains(name)) {
      require(++idx < args.size(), "missing option value");
      options[name] = number(args[idx]);
    } else if (!speed && !music && name == "--drop") {
      require(++idx < args.size() && drops.size() < 1024, "invalid dropout");
      std::stringstream fields(args[idx]);
      std::string side, start, duration, gain;
      require(bool(getline(fields, side, ',') && getline(fields, start, ',') &&
                   getline(fields, duration, ',') && getline(fields, gain)),
              "expected channel,start,duration,gain");
      int channel = side == "both"    ? 2
                    : side == "left"  ? 0
                    : side == "right" ? 1
                                      : -1;
      double begin = number(start), seconds = number(duration),
             factor = number(gain);
      require(channel >= 0 && begin >= 0 && begin <= 86400 && seconds > 0 &&
                  seconds <= 86400 && factor >= 0 && factor < 1,
              "invalid dropout interval");
      auto first = size_t(llrint(begin * rate)),
           last = size_t(llrint((begin + seconds) * rate));
      require(first < last, "empty dropout");
      drops.push_back({channel, first, last, factor});
    } else
      paths.push_back(name);
  }
  require(paths.size() == (music ? 1 : 2), "wrong number of file paths");
  std::unique_ptr<Wave> input;
  if (!music)
    input = std::make_unique<Wave>(paths[0]);
  Output output(paths.back());
  Writer writer(output);
  long clipped = 0;
  std::array<int16_t, 8192> buffer;
  size_t used = 0;
  auto send = [&](Pair pair) {
    for (auto sample : pair) {
      long value = lrint(sample);
      clipped += value > 32767 || value < -32768;
      buffer[used++] = std::clamp<long>(value, -32768, 32767);
    }
    if (used == buffer.size()) {
      writer.pcm(buffer.data(), used / 2);
      used = 0;
    }
  };
  if (music) {
    double seconds = options["--seconds"];
    require(seconds >= .1 && seconds <= 120, "music duration out of range");
    auto count = lrint(seconds * rate);
    double notes[] = {110, 130.8128, 164.8138, 146.8324,
                      196, 164.8138, 130.8128, 123.4708};
    for (long idx = 0; idx < count; idx++) {
      double time = double(idx) / rate, beat = fmod(time, .5),
             freq = notes[int(time * 2) % 8],
             env = std::min(1., beat / .015) * exp(-3.2 * beat),
             fade =
                 std::min({1., time / .03, (count - 1 - idx) / (.03 * rate)});
      Pair pair;
      for (int side = 0; side < 2; side++) {
        double melody = 0;
        for (int harmonic = 1; harmonic < 6; harmonic++)
          melody +=
              sin(2 * pi * freq * harmonic * time + side * harmonic * .17) /
              pow(harmonic, 1.5);
        pair[side] =
            32767 * fade *
            (.23 * env * melody +
             .07 * sin(2 * pi * freq * 1.5 * time + side * .8) +
             .04 * sin(2 * pi * (1700 + 300 * side) * time) * exp(-80 * beat));
      }
      send(pair);
    }
  } else if (speed) {
    double offset = options["--offset"], wow = options["--wow"],
           flutter = options["--flutter"], hz = options["--wow-hz"],
           fhz = options["--flutter-hz"], wp = options["--wow-phase"] / 360,
           fp = options["--flutter-phase"] / 360, lead = options["--lead"];
    require(wow >= 0 && flutter >= 0 &&
                std::abs(offset) + wow + flutter <= 10 && hz >= .01 &&
                hz <= 100 && fhz >= .01 && fhz <= 100 && lead >= 0 && lead <= 2,
            "invalid speed parameters");
    writer.silence(lrint(lead * rate));
    double position = 0;
    for (size_t idx = 0; position < input->signal.frames; idx++) {
      send(input->signal.at(position));
      double time = (idx + .5) / rate;
      position += 1 + (offset + wow * sin(2 * pi * (hz * time + wp)) +
                       flutter * sin(2 * pi * (fhz * time + fp))) /
                          100;
    }
  } else {
    double noise = options["--noise"], leak = options["--leakage"],
           seed = options["--seed"];
    Pair gain{options["--gain-left"], options["--gain-right"]};
    require(noise >= 0 && noise <= 8192 && leak >= 0 && leak <= 1 &&
                gain[0] >= 0 && gain[0] <= 2 && gain[1] >= 0 && gain[1] <= 2 &&
                seed >= 0 && seed <= UINT32_MAX && floor(seed) == seed,
            "invalid impairment controls");
    for (auto drop : drops)
      require(drop.begin < input->signal.frames,
              "dropout starts after capture");
    std::mt19937 rng(uint32_t(seed) + 0u);
    std::normal_distribution<double> gaussian;
    for (size_t idx = 0; idx < input->signal.frames; idx++) {
      auto pair = input->signal.sample(idx);
      Pair values{};
      for (int side = 0; side < 2; side++) {
        double value = (pair[side] + leak * pair[1 - side]) * gain[side];
        for (auto drop : drops)
          if ((drop.side == 2 || drop.side == side) && idx >= drop.begin &&
              idx < drop.end)
            value *= drop.gain;
        values[side] = value + (noise ? gaussian(rng) * noise : 0);
      }
      send(values);
    }
  }
  if (used)
    writer.pcm(buffer.data(), used / 2);
  writer.finish();
  return {{"audio_frames", writer.frames},
          {"duration", double(writer.frames) / rate},
          {"clipped_samples", clipped}};
}
} // namespace ea
