#include "benchmark.hpp"
#include "system.hpp"
namespace fs = std::filesystem;
using namespace ea;
using namespace ea::benchmark;
using namespace ea::safety;
namespace {
struct Workspace {
  Path root;
  Workspace() {
    char pattern[] = "/tmp/ea-benchmark-test-XXXXXX";
    check(mkdtemp(pattern), "test directory");
    root = pattern;
  }
  ~Workspace() {
    std::error_code error;
    fs::remove_all(root, error);
  }
};
struct Mock final : Engine {
  std::vector<float> decode(const Bytes &, const Part &part, size_t) override {
    return std::vector<float>(part.tokens * 640, .25f);
  }
};
void fixture(const Path &path) {
  std::string meta = R"({"m":"encodec_48khz","al":1600,"nc":2,"lm":false})";
  Bytes data{'E', 'C', 'D', 'C', 0, 0, 0, 0, uint8_t(meta.size())};
  data.insert(data.end(), meta.begin(), meta.end());
  data.insert(data.end(), {0x3f, 0x80, 0, 0});
  data.resize(data.size() + 13);
  Output out(path);
  out.write(data.data(), data.size());
  out.commit();
}
void basic(std::string scenario, Path root) {
  Options opts;
  opts.output = root / "out";
  auto source = root / "input.ecdc";
  fixture(source);
  opts.trials.push_back(
      {{"name", "trial"}, {"mode", "unpaced"}, {"input", source.string()}});
  auto factory = [&](const Options &) -> std::unique_ptr<Engine> {
    store(root / "pid", std::to_string(getpid()));
    if (scenario == "worker")
      throw Error("setup failure");
    return std::make_unique<Mock>();
  };
  if (scenario == "refuse-existing") {
    fs::create_directory(opts.output);
    store(opts.output / "original", "keep");
  }
  if (scenario == "bad-hash") {
    auto wav = root / "transport.wav";
    Output out(wav);
    Writer writer(out);
    encode(writer, load(source, limit), 2);
    writer.finish();
    opts.trials.at(0).update(Json{{"mode", "concurrent"},
                                  {"input", wav.string()},
                                  {"ecdc_sha256", std::string(64, '0')}});
  }
  auto sensor = [&] {
    if (scenario == "missing" ||
        (scenario == "lost" && fs::exists(root / "pid")))
      throw Error("fixture sensor unavailable");
    if (scenario == "signal" && fs::exists(root / "pid"))
      raise(SIGTERM);
    return scenario == "hot" ? 70. : 40.;
  };
  int status = 1;
  try {
    status = guarded(opts, factory, sensor);
  } catch (const std::exception &) {
    if (scenario != "missing" && scenario != "hot" &&
        scenario != "refuse-existing")
      throw;
  }
  if (scenario == "hot" || scenario == "missing" ||
      scenario == "refuse-existing") {
    check(!fs::exists(root / "pid") &&
              (scenario == "refuse-existing"
                   ? contents(opts.output / "original") == "keep"
                   : !fs::exists(opts.output)),
          "unsafe worker launch");
    return;
  }
  int pid = integer(contents(root / "pid"));
  check(kill(pid, 0) == -1 && errno == ESRCH, "leaked benchmark worker");
  auto report = Json::parse(contents(opts.output / "results.json"));
  if (scenario == "complete") {
    check(status == 0 && report.at("state") == "COMPLETE" &&
              report.at("trials").at(0).at("samples") == 1600 &&
              Wave(opts.output / "trial.wav").signal.frames == 1600 &&
              !contents(opts.output / "trial-segments.jsonl").empty(),
          "incomplete synthetic decode");
  } else
    check(status && report.at("state") == "STOPPED" &&
              report.at("trials").empty() &&
              !fs::exists(opts.output / "trial.wav") &&
              !fs::exists(opts.output / ".worker"),
          "published failed trial");
}
#ifdef EA_BENCHMARK_REAL
void real(std::string scenario, const Path &root, const Path &model,
          const Path &weights, const Path &fixtures) {
  bool codec = scenario.starts_with("codec");
  Options opts;
  opts.output = root / "out";
  opts.codec = codec;
  opts.model = codec ? weights : model;
  opts.paced = scenario != "codec-cold";
  for (auto bitrate : {3, 6}) {
    auto label = std::to_string(bitrate) + "k";
    auto file = fixtures / ("input-" + label + ".ecdc");
    Json trial = {{"name", label},
                  {"mode", codec ? (opts.paced ? "warm" : "cold") : scenario},
                  {"trial", opts.trials.size()},
                  {"input", file.string()}};
    if (scenario == "concurrent") {
      auto path = root / (label + ".modem.wav");
      Output out(path);
      Writer writer(out);
      auto bytes = load(file, limit);
      encode(writer, bytes, 2);
      writer.finish();
      trial["input"] = path.string();
      trial["ecdc_sha256"] = digest_hex(bytes);
    }
    opts.trials.push_back(trial);
  }
  check(guarded(opts, codec ? codec_engine : inference_engine,
                [] { return 42.; }) == 0,
        "real decode failed with fixture temperatures");
  auto report = Json::parse(contents(opts.output / "results.json"));
  check(report.at("state") == "COMPLETE" && report.at("trials").size() == 2,
        "missing trials");
  for (auto &receipt : report.at("trials")) {
    auto name = receipt.at("name").get<std::string>();
    Wave wave(opts.output / (name + ".wav")),
        reference(fixtures / ("reference-" + name + ".wav"));
    auto frames = wave.signal.frames;
    check(frames == reference.signal.frames &&
              frames == receipt.at("samples") && wave.bits == 16 &&
              reference.bits == 16,
          "PCM layout mismatch");
    int peak = 0;
    for (size_t index = 0; index < frames; ++index) {
      auto actual = wave.signal.sample(index),
           expected = reference.signal.sample(index);
      for (int channel : {0, 1})
        peak =
            std::max(peak, int(std::abs(actual[channel] - expected[channel])));
    }
    std::cout << name << " independent PCM peak difference " << peak << '\n';
    check(peak <= 1, "decoded waveform differs");
    if (!codec) {
      auto records = lines(contents(opts.output / (name + "-segments.jsonl")));
      check(records.size() == receipt.at("segments") &&
                records.size() == receipt.at("latencies").size(),
            "segment count mismatch");
      double previous = -2.;
      for (const auto &line : records) {
        auto segment = Json::parse(line);
        double started = segment.at("started_seconds");
        check(scenario != "paced" || started - previous >= .989,
              "paced trial caught up");
        previous = started;
      }
    }
    if (scenario == "concurrent")
      check(load(opts.output / (name + ".ecdc"), limit) ==
                load(opts.output / (name + "-second.ecdc"), limit),
            "second modem result differs");
  }
}
#endif
} // namespace
int main(int argc, char **argv) {
  try {
    Workspace workspace;
#ifdef EA_BENCHMARK_REAL
    if (argc == 5) {
      real(argv[1], workspace.root, argv[2], argv[3], argv[4]);
      return 0;
    }
#endif
    check(argc == 2, "fixture scenario required");
    basic(argv[1], workspace.root);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
