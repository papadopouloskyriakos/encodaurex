#include "archive.hpp"
#include "fingerbot.hpp"
#include "replay_window.hpp"
#include <iostream>
namespace {
using namespace ea;
template <class Work> void refuses(Work work) {
  try {
    work();
  } catch (const Error &) {
    return;
  }
  throw Error("expected refusal");
}
bool event(const Json &report, const std::string &label) {
  for (auto &entry : report.at("events"))
    if (entry.at("label").get<std::string>().starts_with(label))
      return true;
  return false;
}
void run(const Path &dir, const std::string &scenario) {
  if (scenario == "fingerbot") {
    for (auto button : {"record", "play", "stop", "rewind"})
      for (std::string input : {"delayed", "duplicate", "lost", "late"}) {
        auto result = fingerbot(button, input);
        require(result.at("transmissions") == 1 &&
                    result.at("movement_verified") == false &&
                    result.at("status") == ((input == "late" || input == "lost")
                                                ? "unknown"
                                                : "acknowledged") &&
                    result.at("duplicate_acks") == int(input == "duplicate") &&
                    result.at("ignored_acks") == int(input == "late"),
                "unsafe simulated acknowledgement");
      }
    SimulatedPress press;
    press.send();
    press.ack("another", 100);
    refuses([&] { press.send(); });
    require(press.status().at("ignored_acks") == 1, "wrong ID accepted");
    return;
  }
  std::string id;
  Path trial;
  {
    Archive shelf(dir / "takes");
    trial = shelf.create("B", "Rehearsal");
    id = trial.filename().string();
  }
  Archive shelf(dir / "takes");
  auto expected = shelf.expected(id);
  Wave wav(trial / "stimulus.wav");
  auto signal = wav.signal;
  if (scenario == "archive") {
    auto pass = shelf.begin(id, "Imported WAV", "half", 4000000);
    std::filesystem::copy_file(trial / "stimulus.wav", pass / "capture.wav");
    auto report = analyze(signal, expected);
    shelf.report(pass, report);
    shelf.report(pass, report);
    require(shelf.list()[0]["attempts"][0]["reports"].size() == 2,
            "reanalysis overwrote a verdict");
    refuses([&] { shelf.room(1ULL << 30); });
    refuses([&] { shelf.expected("../expected"); });
    Archive small(dir / "small", 128);
    refuses([&] { small.create("A", "test"); });
    require(small.list().empty(), "quota refusal wrote data");
    Archive floor(dir / "floor", 1ULL << 30, 1ULL << 60);
    refuses([&] { floor.create("A", "test"); });
    return;
  }
  if (scenario == "identity") {
    auto clean = analyze(signal, expected);
    require(clean["verdict"] == "pass_clean" &&
                !event(clean, "Left channel dropout") &&
                !event(clean, "Right channel dropout"),
            "clean waveform mislabeled");
    auto other = shelf.create("A", "Rehearsal");
    require(analyze(signal, shelf.expected(other.filename().string()))
                        .at("verdict") == "fail" &&
                analyze(signal).at("verdict") == "fail",
            "old take passed");
    return;
  }
  if (scenario == "window") {
    for (std::string mode : {"late", "absent", "cut"}) {
      ReplayWindow window;
      size_t frame = 0;
      bool done = false;
      std::array<int16_t, 960> chunk;
      size_t delay = mode == "late" ? size_t(18.8 * rate) : 0;
      for (; !done && frame < 33 * rate; frame += 480) {
        for (size_t idx = 0; idx < 480; ++idx) {
          size_t at = frame + idx;
          Pair sample{};
          if (mode != "absent" && at >= delay && at - delay < signal.frames &&
              (mode != "cut" || at < rate * 10))
            sample = signal.sample(at - delay);
          for (int side : {0, 1})
            chunk[idx * 2 + side] = int16_t(sample[side]);
        }
        done = window.feed(chunk.data(), 480);
      }
      require(done && window.complete() == (mode == "late"),
              "incorrect capture stop");
      require(mode != "late" || (frame >= delay + signal.frames - rate / 40 &&
                                 frame < 31 * rate),
              "missing runout or wrong replay window");
      require(mode != "absent" || frame == 21 * rate, "silence wait exceeded");
    }
    return;
  }
  auto packets = scan(signal).at("packets");
  auto erase = [&](size_t index, int parity) {
    auto sample = signal.sample(index);
    for (const auto &packet : packets) {
      if (packet.at("kind") != 1 || packet.at("group") != 0 ||
          packet.at("slot").get<int>() % 2 != parity)
        continue;
      auto begin = rate * (packet.at("start").get<double>() + .1);
      if (index >= begin && index < begin + .12 * rate)
        sample[1] = 0;
    }
    return sample;
  };
  Signal first{signal.frames, [&](size_t idx) { return erase(idx, 0); }},
      second{signal.frames, [&](size_t idx) { return erase(idx, 1); }};
  auto report = analyze(first, expected);
  require(report.at("verdict") == "fail" &&
              event(report, "Right channel dropout") &&
              event(report, "Missing packet"),
          "missing localized damage");
  if (scenario == "merge") {
    auto combined = combine(first, second, expected);
    require(combined.at("exact_bytes") == true &&
                combined.at("original_verdicts") ==
                    Json::array({"fail", "fail"}),
            "complementary repairs failed");
    require(combine(first, first, expected).at("exact_bytes") == false,
            "duplicate damage supplied missing bytes");
    auto other = shelf.create("B", "Rehearsal");
    Wave mismatch(other / "stimulus.wav");
    require(combine(first, mismatch.signal, expected).at("exact_bytes") ==
                false,
            "mixed takes passed");
  } else {
    require(scenario == "diagnostics", "unknown scenario");
    Signal leak{signal.frames, [&](size_t idx) {
                  auto pair = signal.sample(idx);
                  return Pair{pair[0] + pair[1] * .4, pair[1] + pair[0] * .4};
                }};
    auto mixed = analyze(leak, expected);
    require(mixed.at("verdict") == "fail" && event(mixed, "Channel routing"),
            "leakage not diagnosed");
  }
}
} // namespace
int main(int argc, char **argv) {
  char path[] = "/tmp/ea-c60-XXXXXX";
  try {
    ea::require(argc == 2 && mkdtemp(path), "no fixture dir");
    run(path, argv[1]);
    std::filesystem::remove_all(path);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    std::filesystem::remove_all(path);
    return 1;
  }
}
