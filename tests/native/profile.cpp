#include "profile_config.hpp"
using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
template <class Callable> void reject(Callable action) {
  bool refused = false;
  try {
    action();
  } catch (const std::exception &) {
    refused = true;
  }
  check(refused, "invalid profile accepted");
}
void test() {
  char directory[] = "/tmp/ea-native-profile-XXXXXX";
  check(mkdtemp(directory), "cannot create fixture");
  Path root = directory;
  struct Cleanup {
    Path root;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(root, error);
    }
  } cleanup{root};
  store(root / "input", "abc");
  auto config_path = root / "config.json";
  Json base = {
      {"engine", "native"},
      {"mode", "playback"},
      {"input", "input"},
      {"input_sha256",
       "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"},
      {"split", "."},
      {"fallback", "."},
      {"library", "input"},
      {"candidate", "."}};
  auto read = [&](const Json &value) {
    store(config_path, value.dump());
    return read_profile(config_path);
  };
  auto parsed = read(base);
  check(parsed["seconds"] == 1800 && parsed["gain"] == .1 &&
            parsed["input"] == (root / "input").string(),
        "native defaults differ");
  for (auto &[name, value] :
       std::vector<std::pair<std::string, Json>>{{"engine", "reference"},
                                                 {"mode", "unknown"},
                                                 {"seconds", true},
                                                 {"seconds", 0},
                                                 {"seconds", 1801},
                                                 {"input_standby_seconds", 0},
                                                 {"input_standby_seconds", 301},
                                                 {"input_standby_seconds", 2.5},
                                                 {"gain", 0},
                                                 {"gain", .251},
                                                 {"buffered", 1},
                                                 {"capture_wav", "false"},
                                                 {"software_alsa_test", 0},
                                                 {"input_sha256", "incorrect"},
                                                 {"alsa_device", "default"},
                                                 {"alsa_device", "null"},
                                                 {"alsa_device", "plughw:V3,0"},
                                                 {"extra", true}}) {
    auto invalid = base;
    invalid[name] = value;
    reject([&] { read(invalid); });
  }
  for (auto *key : {"engine", "fallback", "input"}) {
    auto invalid = base;
    invalid.erase(key);
    reject([&] { read(invalid); });
  }
  auto valid = base;
  valid["alsa_device"] = "null";
  valid["software_alsa_test"] = true;
  read(valid);
  valid["alsa_device"] = "hw:V3,0";
  valid["input_standby_seconds"] = 300;
  read(valid);
  valid = base;
  valid["mode"] = "validation30";
  reject([&] { read(valid); });
  valid["reference"] = "input";
  valid["reference_sha256"] = base.at("input_sha256");
  read(valid);
  valid["input_standby_seconds"] = 90;
  reject([&] { read(valid); });
  valid.erase("input_standby_seconds");
  valid["buffered"] = true;
  reject([&] { read(valid); });
  auto verdict_good = Json{{"state", "COMPLETE"}, {"returncode", 0}};
  Json summary = {{"status", "COMPLETE"},
                  {"fixed_deadline_misses", 0},
                  {"playout", {{"underruns", 0}}}};
  check(verdict(verdict_good, summary) == "COMPLETE", "valid verdict refused");
  summary.at("playout")["underruns"] = 1;
  check(verdict(verdict_good, summary) == "DEGRADED", "underrun passed");
  summary["alsa"] = {
      {"closed", true}, {"drained", false}, {"xruns", 0}, {"suspends", 0}};
  reject([&] { verdict(verdict_good, summary); });
}
} // namespace
int main() {
  try {
    test();
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
