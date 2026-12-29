#pragma once
#include "monitor.hpp"
#include <iomanip>
#include <openssl/evp.h>
#include <regex>

namespace ea::safety {
inline std::string file_hash(const Path &path) {
  std::ifstream input(path, std::ios::binary);
  check(input.good() && std::filesystem::is_regular_file(path),
        "expected regular input");
  std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> digest(
      EVP_MD_CTX_new(), EVP_MD_CTX_free);
  check(digest && EVP_DigestInit_ex(digest.get(), EVP_sha256(), nullptr) == 1,
        "cannot initialize digest");
  std::array<char, 65536> buffer;
  size_t bytes = 0;
  while (input) {
    input.read(buffer.data(), buffer.size());
    auto size = input.gcount();
    bytes += size;
    check(bytes <= 100'000'000 &&
              EVP_DigestUpdate(digest.get(), buffer.data(), size) == 1,
          "input exceeds bound or digest failed");
  }
  check(input.eof() && !input.bad(), "file read failed");
  unsigned int count = 0;
  unsigned char result[EVP_MAX_MD_SIZE];
  check(EVP_DigestFinal_ex(digest.get(), result, &count) == 1 && count == 32,
        "digest failed");
  std::ostringstream out;
  out << std::hex << std::setfill('0');
  for (size_t index = 0; index < count; ++index)
    out << std::setw(2) << static_cast<unsigned>(result[index]);
  return out.str();
}
inline Json read_profile(const Path &path) {
  auto config = Json::parse(contents(path, 16384));
  auto fields = keys(config);
  const std::set<std::string> required{"mode",     "input",    "input_sha256",
                                       "split",    "fallback", "library",
                                       "candidate"},
      optional{"reference",   "reference_sha256",   "seconds",
               "alsa_device", "software_alsa_test", "gain",
               "capture_wav", "buffered",           "engine",
               "input_standby_seconds"};
  for (auto &key : required)
    check(fields.contains(key), "missing required field " + key);
  for (auto &key : fields)
    check(required.contains(key) || optional.contains(key),
          "unknown field " + key);
  check(config.value("engine", std::string("reference")) == "native",
        "reference profile not migrated; explicitly select native or use the "
        "reference release");
  bool validation = config.at("mode") == "validation30";
  check(validation || config.at("mode") == "playback", "invalid playback mode");
  if (config.contains("input_standby_seconds")) {
    auto &wait = config.at("input_standby_seconds");
    check(!validation && wait.is_number_integer() && wait >= 1 && wait <= 300,
          "invalid guarded input standby");
  }
  if (!config.contains("seconds"))
    config["seconds"] = 1800;
  check(config["seconds"].is_number_integer() && config["seconds"] >= 1 &&
            config["seconds"] <= 1800 &&
            (!validation || config["seconds"] == 1800),
        "invalid duration");
  for (auto *key : {"buffered", "capture_wav", "software_alsa_test"})
    check(!config.contains(key) || config.at(key).is_boolean(),
          "invalid profile switch");
  if (validation)
    check(!config.value("buffered", false) && !config.contains("alsa_device") &&
              config.contains("reference") &&
              config.contains("reference_sha256"),
          "validation requires silent sink and verified reference");
  if (!config.contains("gain"))
    config["gain"] = .1;
  check(config.at("gain").is_number() && config.at("gain") > 0 &&
            config.at("gain") <= .25,
        "gain outside reviewed range");
  if (config.contains("alsa_device")) {
    auto device = config.at("alsa_device").get<std::string>();
    check(std::regex_match(device, std::regex("hw:[A-Za-z0-9_]+,[0-9]+")) ||
              (device == "null" && config.value("software_alsa_test", false)),
          "invalid PCM device");
  }
  for (auto *key :
       {"input", "split", "fallback", "library", "candidate", "reference"})
    if (config.contains(key))
      config[key] = std::filesystem::canonical(path.parent_path() /
                                               config[key].get<std::string>())
                        .string();
  for (std::string key : {"input", "reference"})
    if (config.contains(key))
      check(file_hash(config.at(key).get<std::string>()) ==
                config.at(key + "_sha256").get<std::string>(),
            "configured " + key + " hash differs");
  return config;
}
inline std::string verdict(const Json &guard, const Json &summary) {
  bool degraded =
      guard.at("state") == "FAILED" && guard.value("returncode", -1) == 2 &&
      summary.at("status") == "DEGRADED" && summary.contains("end_monotonic");
  check((guard.at("state") == "COMPLETE" && guard.at("returncode") == 0) ||
            degraded,
        "guard did not complete");
  auto state = summary.at("status").get<std::string>();
  check((state == "COMPLETE" || state == "DEGRADED") &&
            summary.contains("playout") && !summary.at("playout").empty(),
        "incomplete playback");
  if (summary.at("fixed_deadline_misses") != 0 ||
      summary.at("playout").at("underruns") != 0)
    state = "DEGRADED";
  if (summary.contains("alsa")) {
    auto &alsa = summary.at("alsa");
    check(alsa.at("drained") == true && alsa.at("closed") == true,
          "ALSA did not drain and close");
    if (alsa.at("xruns") != 0 || alsa.at("suspends") != 0)
      state = "DEGRADED";
  }
  return state;
}
} // namespace ea::safety
