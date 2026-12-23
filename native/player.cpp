#include "bench.hpp"
#include <fcntl.h>
#include <map>
#include <set>
#include <unistd.h>

namespace ea {
namespace {
struct Directory {
  Path path;
  explicit Directory(const Path &target) {
    require(!target.filename().empty() && !std::filesystem::exists(target),
            "choose a new output directory");
    auto pattern =
        (target.parent_path() / ".encodaurex-player-XXXXXX").string();
    require(mkdtemp(pattern.data()), "cannot create private workspace");
    path = pattern;
  }
  ~Directory() {
    std::error_code error;
    if (!path.empty())
      std::filesystem::remove_all(path, error);
  }
  void publish(const Path &target) {
    require(renameat2(AT_FDCWD, path.c_str(), AT_FDCWD, target.c_str(),
                      RENAME_NOREPLACE) == 0,
            "cannot publish recording without overwrite");
    path.clear();
  }
};
double number(const std::string &value, double low, double high) {
  size_t used;
  double result = std::stod(value, &used);
  require(used == value.size() && std::isfinite(result) && result >= low &&
              result <= high,
          "numeric player option out of range");
  return result;
}
struct Arrival {
  double time;
  size_t begin, end;
};
Json timing(const Json &layout, const Json &receipt, const Json &decoder,
            double flip, double reserve, size_t capacity) {
  constexpr double epsilon = 1e-8, pcm_capacity = 30;
  const double duration = layout.at("duration"),
               cold = decoder.at("cold_seconds");
  require(reserve <= pcm_capacity && reserve <= duration,
          "reserve must fit the clip and decoded queue");
  const auto &sides = receipt.at("reception"),
             &segments = layout.at("segments"),
             &latencies = decoder.at("segment_seconds");
  size_t split = receipt.at("split"), length = receipt.at("bytes"), covered = 0;
  double flip_start =
             sides[0].at("transport").at("audio_frames").get<double>() / rate,
         second_start = flip_start + flip;
  size_t required = 0;
  for (auto &part : segments)
    if (part.at("end").get<size_t>() > split) {
      required = part.at("end").get<size_t>() - split;
      break;
    }
  std::vector<Arrival> arrivals;
  double playable = 0;
  for (int side : {0, 1})
    for (auto &item : sides[side].at("arrivals")) {
      size_t offset = item.at("offset"), begin = offset + (side ? split : 0),
             end = begin + item.at("bytes").get<size_t>();
      require(begin == covered && end > begin && end <= length,
              "incomplete verified byte coverage");
      covered = end;
      double time = item.at("seconds");
      if (side && offset < required)
        playable = std::max(playable, time);
      arrivals.push_back({time + (side ? second_start : 0), begin, end});
    }
  require(covered == length && latencies.size() == segments.size(),
          "invalid timing evidence");
  std::sort(arrivals.begin(), arrivals.end(), [](auto first, auto second) {
    return std::tie(first.time, first.begin) <
           std::tie(second.time, second.begin);
  });
  std::map<size_t, size_t> pending;
  size_t event = 0, segment = 0, cursor = 0, available = 0, queued = 0,
         peak_bytes = 0;
  double clock = 0, ready = 0, played = 0, peak = 0, done = 0, block = 0,
         startup = -1, gap = -1, gap_seconds = 0, flip_min = INFINITY;
  Json gaps = Json::array(), completions = Json::array();
  auto sample = [&]() {
    if (startup >= 0 && clock >= flip_start && clock <= second_start + playable)
      flip_min = std::min(flip_min, ready);
  };
  while (played < duration - epsilon) {
    while (event < arrivals.size() && arrivals[event].time <= clock + epsilon) {
      auto arrived = arrivals[event++];
      queued += arrived.end - arrived.begin;
      require(queued <= capacity, "encoded RAM buffer overflow");
      peak_bytes = std::max(peak_bytes, queued);
      pending.emplace(arrived.begin, arrived.end);
      while (pending.contains(available)) {
        auto next = pending.at(available);
        pending.erase(available);
        available = next;
      }
    }
    if (block && done <= clock + epsilon) {
      ready += block;
      block = 0;
      completions.push_back(clock);
    }
    peak = std::max(peak, ready);
    if (startup < 0 && ready > epsilon &&
        (ready + epsilon >= reserve || segment == segments.size()))
      startup = clock;
    if (startup >= 0 && ready > epsilon && gap >= 0) {
      if (clock - gap > epsilon) {
        gaps.push_back({{"start", gap}, {"seconds", clock - gap}});
        gap_seconds += clock - gap;
      }
      gap = -1;
    }
    auto seconds = [&](size_t index) {
      return segments[index].at("samples").get<double>() / rate;
    };
    if (!block && segment < segments.size() && clock + epsilon >= cold) {
      size_t end = segments[segment].at("end");
      double add = seconds(segment);
      if (available >= end && ready + add <= pcm_capacity + epsilon) {
        queued -= end - cursor;
        cursor = end;
        block = add;
        done = clock + latencies[segment++].get<double>();
      }
    }
    sample();
    double next = INFINITY;
    if (event < arrivals.size())
      next = arrivals[event].time;
    if (block)
      next = std::min(next, done);
    if (clock < cold)
      next = std::min(next, cold);
    if (startup >= 0 && ready > epsilon) {
      next = std::min(next, clock + ready);
      if (!block && segment < segments.size() &&
          ready + seconds(segment) > pcm_capacity + epsilon)
        next = std::min(next, clock + ready + seconds(segment) - pcm_capacity);
    }
    for (double mark : {flip_start, second_start + playable})
      if (mark > clock + epsilon)
        next = std::min(next, mark);
    require(std::isfinite(next) && next >= clock,
            "playback model cannot progress");
    if (startup >= 0) {
      double consumed = std::min(ready, next - clock);
      ready -= consumed;
      played += consumed;
      if (ready <= epsilon && played < duration - epsilon && gap < 0)
        gap = clock + consumed;
    }
    clock = next;
    sample();
  }
  require(!queued && cursor == length && event == arrivals.size(),
          "unconsumed verified bytes");
  return {{"mode", "offline playback model, no audio device"},
          {"outcome", gaps.empty() ? "continuous" : "underrun"},
          {"duration", duration},
          {"startup_seconds", startup},
          {"finish_seconds", clock},
          {"gaps", gaps},
          {"gap_seconds", gap_seconds},
          {"peak_encoded_bytes", peak_bytes},
          {"capacity_bytes", capacity},
          {"peak_decoded_seconds", peak},
          {"minimum_ready_during_flip_seconds",
           std::isfinite(flip_min) ? Json(flip_min) : Json(nullptr)},
          {"reserve_seconds", reserve},
          {"flip_seconds", flip},
          {"b_first_playable_bytes_seconds", playable},
          {"cold_decoder_start_seconds", cold},
          {"decode_seconds_per_segment", latencies},
          {"decoder_completion_seconds", completions},
          {"flip_pass", gaps.empty() && startup <= flip_start - 5 &&
                            clock > second_start + playable}};
}
} // namespace
Json virtual_player(const std::vector<std::string> &args) {
  const auto &op = args.at(1);
  bool demo = op == "demo", record = op == "record", replay = op == "replay";
  require(demo || record || replay, "unknown virtual player command");
  size_t target_idx = demo ? 2 : record ? 3 : 4;
  require(args.size() > target_idx, "missing input or destination");
  std::set<std::string> seen;
  std::string encoder, decoder, bandwidth = "6", duration = "80";
  double flip = 10, reserve = -1;
  size_t capacity = 65536;
  for (size_t idx = target_idx + 1; idx < args.size(); idx++) {
    auto name = args[idx];
    require(++idx < args.size() && seen.insert(name).second,
            "missing or duplicate player option");
    const auto &value = args[idx];
    if (name == "--encoder" && !replay)
      encoder = value;
    else if (name == "--model")
      decoder = value;
    else if (name == "--bandwidth" && !replay && (value == "3" || value == "6"))
      bandwidth = value;
    else if (name == "--seconds" && demo) {
      number(value, .1, 120);
      duration = value;
    } else if (name == "--flip" && !record)
      flip = number(value, 0, 600);
    else if (name == "--reserve" && !record)
      reserve = number(value, 0, 30);
    else if (name == "--capacity" && !record) {
      double bytes = number(value, 1, limit);
      require(bytes == std::trunc(bytes), "capacity must be whole bytes");
      capacity = size_t(bytes);
    } else
      throw Error("unsupported player option");
  }
  require(!decoder.empty() && (replay || !encoder.empty()),
          "supply --model and, for encoding, --encoder");
  Directory work(args[target_idx]);
  auto file = [&](std::string name) { return (work.path / name).string(); };
  Json report = {{"operation", op},
                 {"source", "Virtual recording, no hardware"}};
  std::array<std::string, 2> captures;
  if (!replay) {
    auto source = demo ? file("original.wav") : args[2];
    if (demo)
      effects({"music", source, "--seconds", duration});
    report["codec"] =
        music_command({"codec", "encode", source, file("clean.ecdc"), "--model",
                       encoder, "--bandwidth", bandwidth});
    music_command({"cpu", "decode", file("clean.ecdc"), file("clean-codec.wav"),
                   "--model", decoder});
    captures = {file("side-a.wav"), file("side-b.wav")};
    music_command(
        {"player", "split", file("clean.ecdc"), captures[0], captures[1]});
    if (demo)
      for (int side : {0, 1}) {
        auto moved = file("moving.wav"),
             capture = file(side ? "capture-b.wav" : "capture-a.wav");
        effects({"simulate", captures[side], moved, "--offset",
                 side ? "0.3" : "-0.4", "--wow", "0.3", "--flutter", "0.1",
                 "--wow-phase", side ? "78" : "31", "--flutter-phase",
                 side ? "88" : "127", "--lead", "0.101"});
        effects({"impair", moved, capture, "--drop", "both,1.25,0.1,0",
                 "--gain-left", "0.46", "--gain-right", "0.64", "--noise", "45",
                 "--leakage", "0.02", "--seed", side ? "92" : "91"});
        std::filesystem::remove(moved);
        std::filesystem::remove(captures[side]);
        captures[side] = capture;
      }
  } else
    captures = {args[2], args[3]};
  if (!record) {
    auto reception = music_command({"player", "recover", captures[0],
                                    captures[1], file("recovered.ecdc")});
    auto layout = music_command({"codec", "inspect", file("recovered.ecdc")});
    auto decoded =
        music_command({"cpu", "decode", file("recovered.ecdc"),
                       file("reconstructed.wav"), "--model", decoder});
    if (reserve < 0)
      reserve = std::min(18., layout.at("duration").get<double>());
    report["buffer"] =
        timing(layout, reception, decoded, flip, reserve, capacity);
    if (demo) {
      require(load(file("clean.ecdc"), limit) ==
                  load(file("recovered.ecdc"), limit),
              "recovered container differs");
      require(load(file("clean-codec.wav"), rate * 120 * 4 + 44) ==
                  load(file("reconstructed.wav"), rate * 120 * 4 + 44),
              "reconstructed PCM differs");
      report["container_exact"] = report["reconstructed_wav_exact"] = true;
      report["negative_buffer"] =
          timing(layout, reception, decoded, flip + 20,
                 std::min(1., layout.at("duration").get<double>()), capacity);
    }
    report["reception"] = reception;
  }
  auto text = report.dump(2) + "\n";
  {
    Output output(file("report.json"));
    output.write(text.data(), text.size());
    output.commit();
  }
  work.publish(args[target_idx]);
  return report;
}
} // namespace ea
