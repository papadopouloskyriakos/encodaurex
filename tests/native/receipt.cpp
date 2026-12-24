#include "bench.hpp"
#include "profile_config.hpp"

using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
void run(const Path &binary, const Path &root) {
  fs::create_directory(root / "guard");
  fs::create_directory(root / "evidence");
  const Path source = root / "source", reference = root / "ref.wav";
  store(source, "independent source fixture");
  {
    ea::Output output(reference);
    ea::Writer writer(output);
    writer.silence(48000);
    writer.finish();
  }
  fs::copy_file(reference, root / "evidence/playback.wav");
  ea::Wave wave(reference);
  const auto pcm = wave.pcm();
  store(root / "ref.pcm",
        std::string(reinterpret_cast<const char *>(pcm.data()), pcm.size()));
  Json config = {{"engine", "native"},
                 {"mode", "playback"},
                 {"input_sha256", file_hash(source)}};
  Json profile = {{"mode", "playback"},
                  {"state", "COMPLETE"},
                  {"guard_returncode", 0},
                  {"rollback_verified", true},
                  {"dram_restored", true},
                  {"protections_unchanged", true},
                  {"original_max_readback_verified", true},
                  {"cleanup_errors", Json::array()},
                  {"thermal_equilibrium", false},
                  {"protections_before", {{"fixture", 1}}},
                  {"protections_after", {{"fixture", 1}}}};
  Json guard = {{"state", "COMPLETE"},
                {"returncode", 0},
                {"protections_before", profile.at("protections_before")},
                {"protections_after", profile.at("protections_before")},
                {"test_irq_before", 100},
                {"irq_after", 102}};
  for (int index = 0; index < 8; ++index) {
    auto zone = "zone" + std::to_string(index);
    guard["peak"][zone] = 52;
    guard["zone_limits_c"][zone] = 68;
  }
  Json summary = {
      {"status", "COMPLETE"},
      {"engine", "native VIPLite DFP13"},
      {"cycles", 1},
      {"frames", 48000},
      {"playout", {{"samples", 48000}, {"underruns", 0}, {"gap_seconds", 0}}},
      {"stream_pcm_sha256", file_hash(root / "ref.pcm")},
      {"fixed_deadline_misses", 0},
      {"origin_monotonic", 100},
      {"end_monotonic", 101},
      {"blocks", 2},
      {"npu_blocks", 1},
      {"cpu_tail_blocks", 1}};
  Json files = {{"native.json", config},
                {"profile.json", profile},
                {"guard/result.json", guard},
                {"evidence/summary.json", summary}};
  auto verify = [&](const Json &records, const std::string &reason,
                    bool hardware = false) {
    for (const auto &[name, record] : records.items())
      store(root / name, record.dump());
    std::vector<std::string> args{
        binary, root, source, reference,
        records.at("native.json").at("mode").get<std::string>()};
    if (hardware)
      args.insert(args.end(), {"--device", "hw:V3,0"});
    auto log = root / "verdict";
    Fd sink(open(log.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600));
    check(sink.value >= 0, "cannot save test verdict");
    Child verifier(args, sink.value, -1, sink.value);
    auto deadline = Clock::now() + 4s;
    int status;
    while ((status = verifier.poll()) < 0 && Clock::now() < deadline)
      std::this_thread::sleep_for(2ms);
    auto output = contents(log);
    if (reason.empty()) {
      check(status == 0 && Json::parse(output).at("frames") == 48000,
            "positive receipt rejected: " + output);
    } else {
      check(status == 1 && output.find(reason) != std::string::npos,
            "expected refusal for " + reason + ", got " + output);
    }
  };
  verify(files, "");
  auto reject = [&](const std::string &name, const std::string &pointer,
                    Json value, const std::string &reason,
                    bool hardware = false) {
    auto changed = files;
    changed.at(name).at(Json::json_pointer(pointer)) = std::move(value);
    verify(changed, reason, hardware);
  };
  reject("native.json", "/input_sha256", "unmatched", "configuration");
  reject("profile.json", "/state", "DEGRADED", "unclean");
  reject("profile.json", "/rollback_verified", false, "rollback");
  reject("profile.json", "/original_max_readback_verified", false, "rollback");
  reject("profile.json", "/cleanup_errors", {"failed"}, "cleanup errors");
  reject("guard/result.json", "/protections_after/fixture", 2,
         "protection drift");
  reject("guard/result.json", "/peak/zone2", 68, "thermal cutoff");
  reject("guard/result.json", "/irq_after", 101, "NPU activity");
  reject("evidence/summary.json", "/frames", 47999, "incomplete PCM");
  reject("evidence/summary.json", "/stream_pcm_sha256", "mismatch",
         "decoded PCM differs");
  reject("evidence/summary.json", "/fixed_deadline_misses", 1,
         "degraded playback");
  reject("evidence/summary.json", "/playout/gap_seconds", 0.01,
         "degraded playback");
  reject("evidence/summary.json", "/end_monotonic", 100.99,
         "not a clocked sink");
  reject("evidence/summary.json", "/cpu_tail_blocks", 0, "tail count");
  auto short_soak = files;
  short_soak["native.json"].update(
      Json{{"mode", "validation30"},
           {"reference_sha256", file_hash(reference)},
           {"seconds", 1800}});
  short_soak["profile.json"]["mode"] = "validation30";
  short_soak["guard/result.json"].update(
      Json{{"continuous_measurement", true}, {"test_wall_seconds", 1799.99}});
  verify(short_soak, "wrong endurance run");
  files["native.json"].update(
      Json{{"alsa_device", "hw:V3,0"}, {"gain", .0625}, {"capture_wav", true}});
  files["evidence/summary.json"]["alsa"] = {
      {"device", "hw:V3,0"}, {"frames", 48000}, {"drained", true},
      {"closed", true},      {"xruns", 0},      {"suspends", 0}};
  verify(files, "", true);
  for (auto field : {"xruns", "suspends"})
    reject("evidence/summary.json", std::string("/alsa/") + field, 1,
           "ALSA output failed", true);
  for (auto field : {"closed", "drained"})
    reject("evidence/summary.json", std::string("/alsa/") + field, false,
           "ALSA output failed", true);
  store(root / "evidence/playback.wav", "truncated fixture");
  verify(files, "saved WAV differs", true);
}
} // namespace
int main(int argc, char **argv) {
  try {
    check(argc == 2, "expected receipt executable");
    char pattern[] = "/tmp/ea-receipt-XXXXXX";
    check(mkdtemp(pattern), "cannot create private test directory");
    struct Cleanup {
      Path root;
      ~Cleanup() {
        std::error_code ignored;
        fs::remove_all(root, ignored);
      }
    } cleanup{pattern};
    run(fs::canonical(argv[1]), cleanup.root);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
