#include "bench.hpp"
#include <random>
#include <sstream>

namespace ea {
namespace {
constexpr int window = 480, width = rate / 2, gap = rate / 5,
              data_start = 110400, modem_frames = 342616, tail_gap = 7680;
void tone(Writer &writer, int length, Pair frequency, double amplitude = 8192) {
  std::array<int16_t, 960> chunk{};
  for (int start = 0; start < length; start += 480) {
    int count = std::min(480, length - start);
    for (int idx = 0; idx < count; idx++) {
      int sample = start + idx;
      double ramp = std::min({sample, length - 1 - sample, 480}) / 480.;
      for (int side = 0; side < 2; side++)
        chunk[idx * 2 + side] = lrint(
            amplitude * ramp * sin(2 * pi * frequency[side] * sample / rate));
    }
    writer.pcm(chunk.data(), count);
  }
}
struct Stats {
  Pair rms{}, crossings{}, mean{};
};
Stats measure(const Signal &signal, size_t start, size_t length) {
  Stats result;
  Pair previous = signal.sample(start), sum{};
  for (size_t idx = start; idx < start + length; idx++) {
    auto sample = signal.sample(idx);
    for (int side = 0; side < 2; side++) {
      result.rms[side] += sample[side] * sample[side];
      sum[side] += sample[side];
      if (previous[side] <= 0 && sample[side] > 0)
        result.crossings[side]++;
    }
    previous = sample;
  }
  for (int side = 0; side < 2; side++) {
    result.mean[side] = sum[side] / length;
    result.rms[side] = sqrt(std::max(0., result.rms[side] / length -
                                             std::pow(sum[side] / length, 2)));
    result.crossings[side] *= double(rate) / length;
  }
  return result;
}
double db(double rms) { return 20 * log10(std::max(rms / 32768, 1e-8)); }
struct Mark {
  size_t begin, end;
};
std::vector<Mark> marks(const std::vector<Stats> &windows, double frequency) {
  std::vector<Mark> result;
  size_t begin = 0, run = 0, misses = 0;
  auto finish = [&]() {
    if (run >= 39 && run <= 61)
      result.push_back({begin * window, (begin + run) * window});
    run = misses = 0;
  };
  for (size_t idx = 0; idx < windows.size(); idx++) {
    auto &block = windows[idx];
    bool yes = false;
    for (int side = 0; side < 2; side++)
      if (block.rms[side] >= 14 &&
          std::abs(block.crossings[side] - frequency) <= frequency * .10 + 60)
        yes = true;
    if (yes) {
      if (!run)
        begin = idx;
      run += 1 + misses;
      misses = 0;
    } else if (run && ++misses >= 3)
      finish();
  }
  finish();
  return result;
}
} // namespace
Bytes fixture() {
  // Match the original bench fixture made by Random(20261223).randbytes(4097).
  std::array<uint32_t, 624> state{};
  state[0] = 19650218;
  for (unsigned idx = 1; idx < 624; idx++)
    state[idx] = 1812433253u * (state[idx - 1] ^ (state[idx - 1] >> 30)) + idx;
  unsigned idx = 1;
  auto advance = [&]() {
    if (++idx == 624) {
      state[0] = state[623];
      idx = 1;
    }
  };
  for (int count = 0; count < 624; count++) {
    state[idx] =
        (state[idx] ^ ((state[idx - 1] ^ (state[idx - 1] >> 30)) * 1664525u)) +
        20261223u;
    advance();
  }
  for (int count = 0; count < 623; count++) {
    state[idx] = (state[idx] ^
                  ((state[idx - 1] ^ (state[idx - 1] >> 30)) * 1566083941u)) -
                 idx;
    advance();
  }
  state[0] = 0x80000000u;
  std::stringstream serialized;
  for (auto word : state)
    serialized << word << ' ';
  serialized << 624;
  std::mt19937 generator;
  serialized >> generator;
  require(bool(serialized), "cannot initialize trial fixture");
  Bytes result;
  for (int count = 0; count < 1024; count++) {
    uint32_t word = generator();
    for (int byte = 0; byte < 4; byte++)
      result.push_back(word >> (8 * byte));
  }
  result.push_back(generator() >> 24);
  return result;
}
void calibration(Writer &writer) {
  tone(writer, rate, {1000, 0});
  tone(writer, rate, {0, 1500});
  tone(writer, rate, {1000, 1500});
}
void prepare(Writer &writer) {
  writer.silence(rate);
  tone(writer, width, {1000, 0});
  writer.silence(gap);
  tone(writer, width, {0, 1500});
  writer.silence(gap);
  tone(writer, width, {1000, 1500});
  writer.silence(data_start - (3 * width + 2 * gap));
  auto start = writer.frames;
  encode(writer, fixture(), 2);
  require(writer.frames - start == modem_frames,
          "trial reference length changed");
  writer.silence(tail_gap);
  tone(writer, width, {2300, 2300});
  writer.silence(rate / 2);
}
Json analyze(const Signal &signal) {
  Json report = {{"verdict", "fail"},          {"channel_order", "unknown"},
                 {"exact_bytes", false},       {"expected_bytes", 4097},
                 {"recovered_bytes", nullptr}, {"repaired_blocks", nullptr},
                 {"missing_packets", nullptr}};
  try {
    require(signal.frames >= rate * 5 && signal.frames <= rate * 120,
            "expected a 5 to 120 second capture");
    std::vector<Stats> windows;
    for (size_t idx = 0; idx + window <= signal.frames; idx += window)
      windows.push_back(measure(signal, idx, window));
    Json trace = Json::array();
    Pair maximum{};
    for (size_t bin = 0; bin < 96; bin++) {
      Pair envelope{};
      for (size_t idx = bin * windows.size() / 96;
           idx < (bin + 1) * windows.size() / 96; idx++)
        for (int side = 0; side < 2; side++) {
          envelope[side] = std::max(envelope[side], windows[idx].rms[side]);
          maximum[side] = std::max(maximum[side], envelope[side]);
        }
      trace.push_back({lrint(db(envelope[0])), lrint(db(envelope[1]))});
    }
    report["envelope_dbfs"] = std::move(trace);
    if (std::max(maximum[0], maximum[1]) > 30) {
      if (std::min(maximum[0], maximum[1]) < 12)
        report["channel_order"] = "missing";
      else {
        bool identical = true;
        for (size_t idx = 0; idx < signal.frames; idx += 13) {
          auto pair = signal.sample(idx);
          if (std::abs(pair[0] - pair[1]) > 1) {
            identical = false;
            break;
          }
        }
        if (identical)
          report["channel_order"] = "duplicated";
      }
    }
    auto starts = marks(windows, 1000), middles = marks(windows, 1500),
         ends = marks(windows, 2300);
    size_t first = 0, last = 0, marker_end = 0, matches = 0;
    double stretch = 1;
    for (auto start : starts)
      for (auto end : ends) {
        if (end.begin <= start.begin)
          continue;
        double ratio = double(end.begin - start.begin) /
                       (data_start + modem_frames + tail_gap);
        if (ratio < .92 || ratio > 1.08)
          continue;
        bool mid = std::any_of(middles.begin(), middles.end(), [&](auto mark) {
          return std::abs(double(mark.begin) - start.begin -
                          (width + gap) * ratio) < rate * .045;
        });
        if (mid) {
          first = start.begin;
          last = end.begin;
          marker_end = end.end;
          stretch = ratio;
          matches++;
        }
      }
    require(matches == 1,
            matches ? "ambiguous recording: multiple complete trial markers"
                    : "missing start, channel or end marker");
    report["marker_seconds"] = {double(first) / rate, double(last) / rate};
    report["speed_difference_percent"] = (1 / stretch - 1) * 100;
    require(std::abs(double(marker_end - last) - width * stretch) <= 3 * window &&
                signal.frames >= last + size_t(std::ceil(width * stretch)) + 3 * window,
            "incomplete end tone or missing run-out after the tone");
    auto stats_at = [&](double sec, double duration) {
      return measure(signal, first + std::llround(rate * sec * stretch),
                     std::llround(rate * duration * stretch));
    };
    auto left = stats_at(.1, .28), right = stats_at(.8, .28),
         noise = stats_at(1.98, .22);
    Pair levels{left.rms[0], right.rms[1]};
    report["tone_dbfs"] = {db(levels[0]), db(levels[1])};
    report["noise_dbfs"] = {db(noise.rms[0]), db(noise.rms[1])};
    auto route = [](const Pair &rms) {
      if (std::max(rms[0], rms[1]) < 20)
        return -2;
      if (rms[0] > 4 * rms[1])
        return 0;
      if (rms[1] > 4 * rms[0])
        return 1;
      return -1;
    };
    int route_l = route(left.rms), route_r = route(right.rms);
    std::string routing = (route_l == 0 && route_r == 1)   ? "normal"
                          : (route_l == 1 && route_r == 0) ? "swapped"
                          : (route_l == -2 || route_r == -2 ||
                             (route_l == route_r && route_l >= 0))
                              ? "missing"
                              : "duplicated or mixed";
    report["channel_order"] = routing;
    size_t clipped = 0;
    Pair peak{};
    for (size_t idx = first;
         idx < std::min(signal.frames, last + size_t(width * stretch)); idx++) {
      auto pair = signal.sample(idx);
      for (int side = 0; side < 2; side++) {
        peak[side] = std::max(peak[side], std::abs(pair[side]));
        if (std::abs(pair[side]) >= 32735)
          clipped++;
      }
    }
    report["clipped_samples"] = clipped;
    report["peak_dbfs"] = {db(peak[0]), db(peak[1])};
    require(routing == "normal", "channel routing did not pass");
    report["baseline_dc_pcm16"] = noise.mean;
    Pair gain{2048.0 / levels[0], 2048.0 / levels[1]};
    report["analysis_gain"] = gain;
    size_t begin = first + std::llround((data_start - .075 * rate) * stretch),
           finish = last - std::llround((tail_gap - .055 * rate) * stretch);
    require(begin < finish && finish <= signal.frames,
            "invalid trial boundaries");
    Signal crop{finish - begin, [&](size_t idx) {
                  auto pair = signal.sample(begin + idx);
                  for (int side = 0; side < 2; side++)
                    pair[side] = (pair[side] - noise.mean[side]) * gain[side];
                  return pair;
                }};
    auto result = decode(crop, 2);
    report["exact_bytes"] = result.bytes == fixture();
    report["recovered_bytes"] = result.bytes.size();
    for (auto field :
         {"missing_packets", "repaired_blocks", "rejected_candidates"})
      report[field] = result.report.at(field);
    require(report["exact_bytes"] == true, "trial payload bytes differ");
    require(clipped == 0, "capture clipped");
    report["verdict"] = result.report.at("repaired_blocks") != 0
                            ? "pass_repaired"
                        : !result.report.at("missing_packets").empty() ||
                                result.report.at("rejected_candidates") != 0
                            ? "pass_with_loss"
                            : "pass_clean";
  } catch (const Error &error) {
    report["reason"] = error.what();
  }
  return report;
}
} // namespace ea
