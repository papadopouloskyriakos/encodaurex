#include "bench.hpp"
#include "profile_config.hpp"

using namespace ea::safety;
namespace {
Json verify(const Path &root, const Path &source, const Path &reference,
            const std::string &mode, const std::string &device) {
  auto read = [&](auto name) {
    return Json::parse(contents(root / name, 32 * 1024 * 1024));
  };
  auto config = read("native.json"), profile = read("profile.json"),
       guard = read("guard/result.json"),
       summary = read("evidence/summary.json");
  bool sustained = mode == "validation30";
  check(sustained || mode == "playback", "invalid mode");
  check(config.at("engine") == "native" && config.at("mode") == mode &&
            profile.at("mode") == mode &&
            config.at("input_sha256").get<std::string>() == file_hash(source) &&
            config.value("alsa_device", std::string()) == device,
        "wrong trial configuration");
  check(profile.at("state") == "COMPLETE" && guard.at("state") == "COMPLETE" &&
            summary.at("status") == "COMPLETE" &&
            profile.at("guard_returncode") == 0 && guard.at("returncode") == 0,
        "unclean run");
  for (const auto *key :
       {"rollback_verified", "dram_restored", "protections_unchanged",
        "original_max_readback_verified"})
    check(profile.at(key) == true, "rollback unverified");
  check(profile.at("cleanup_errors") == Json::array(), "cleanup errors");
  check(profile.at("protections_before") == guard.at("protections_before") &&
            guard.at("protections_before") == guard.at("protections_after") &&
            guard.at("protections_after") == profile.at("protections_after"),
        "protection drift");
  auto peak = guard.at("peak");
  check(peak.size() == 8, "missing sensors");
  check_limits(peak, guard.at("zone_limits_c"));
  check(summary.at("engine") == "native VIPLite DFP13", "wrong worker");
  ea::Wave wav(reference);
  size_t samples = wav.signal.frames;
  check(wav.bits == 16 && samples > 0 && samples <= 48000 * 1800 &&
            wav.pcm().size() == 4 * samples,
        "invalid reference");
  auto cycles = sustained ? (1800 * 48000 + samples - 1) / samples : 1;
  size_t frames = samples * cycles;
  if (sustained)
    check(config.at("seconds") == 1800 && device.empty() &&
              guard.at("continuous_measurement") == true &&
              config.at("reference_sha256").get<std::string>() ==
                  file_hash(reference) &&
              guard.at("test_wall_seconds") >= 1800,
          "wrong endurance run");
  check(summary.at("cycles") == cycles && summary.at("frames") == frames &&
            summary.at("playout").at("samples") == frames,
        "incomplete PCM stream");
  std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> digest(
      EVP_MD_CTX_new(), EVP_MD_CTX_free);
  check(digest && EVP_DigestInit_ex(digest.get(), EVP_sha256(), nullptr) == 1,
        "digest init");
  for (size_t cycle = 0; cycle < cycles; ++cycle)
    check(EVP_DigestUpdate(digest.get(), wav.pcm().data(), wav.pcm().size()) ==
              1,
          "digest update");
  unsigned char data[EVP_MAX_MD_SIZE];
  unsigned int length = 0;
  check(EVP_DigestFinal_ex(digest.get(), data, &length) == 1 && length == 32,
        "digest final");
  std::ostringstream text;
  text << std::hex << std::setfill('0');
  for (unsigned int index = 0; index < length; ++index)
    text << std::setw(2) << unsigned(data[index]);
  check(summary.at("stream_pcm_sha256").get<std::string>() == text.str(),
        "decoded PCM differs");
  check(summary.at("fixed_deadline_misses") == 0 &&
            summary.at("playout").at("underruns") == 0 &&
            summary.at("playout").at("gap_seconds") == 0,
        "degraded playback");
  check(summary.at("end_monotonic").get<double>() -
                summary.at("origin_monotonic").get<double>() >=
            double(frames) / 48000,
        "not a clocked sink");
  size_t full = 0, per_cycle = 0;
  for (size_t sample = 0; sample < samples; sample += 47520) {
    ++per_cycle;
    if (std::min<size_t>(48000, samples - sample) > 149 * 320)
      ++full;
  }
  int64_t interrupts = guard.at("irq_after").get<int64_t>() -
                       guard.at("test_irq_before").get<int64_t>();
  check(full > 0 && summary.at("blocks") == per_cycle * cycles &&
            summary.at("npu_blocks") == full * cycles &&
            summary.at("cpu_tail_blocks") == (per_cycle - full) * cycles &&
            interrupts == static_cast<int64_t>(full * cycles + 1),
        "NPU activity or tail count differs");
  if (!device.empty()) {
    auto &alsa = summary.at("alsa");
    check(device.starts_with("hw:") && config.at("gain") > 0 &&
              config.at("gain") <= .25 && alsa.at("device") == device &&
              alsa.at("frames") == frames && alsa.at("closed") == true &&
              alsa.at("drained") == true && alsa.at("xruns") == 0 &&
              alsa.at("suspends") == 0,
          "ALSA output failed");
  } else
    check(!summary.contains("alsa"), "unexpected hardware output");
  if (!sustained && (device.empty() || config.value("capture_wav", false)))
    check(file_hash(root / "evidence/playback.wav") == file_hash(reference),
          "saved WAV differs");
  return {{"frames", frames},
          {"cycles", cycles},
          {"npu_interrupts", interrupts},
          {"hottest_c", hottest(peak)},
          {"final_equilibrium", profile.at("thermal_equilibrium")},
          {"output", device.empty() ? "clocked file validation" : device},
          {"pcm", "exact"},
          {"rollback", "verified"}};
}
} // namespace
int main(int argc, char **argv) {
  try {
    check(argc == 5 || (argc == 7 && std::string(argv[5]) == "--device"),
          "usage: encodaurex-profile-receipt ROOT SOURCE REFERENCE "
          "playback|validation30 [--device hw:NAME,N]");
    std::cout << verify(argv[1], argv[2], argv[3], argv[4],
                        argc == 7 ? argv[6] : "")
                     .dump()
              << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
