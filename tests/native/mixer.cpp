#include "mixer.hpp"
#include <map>

using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
std::map<std::string, std::string> layout() {
  std::map<std::string, std::string> map(controls.begin(), controls.end());
  for (auto &[name, value] :
       std::map<std::string, std::string>{{"loopback debug", "off"},
                                          {"ADC Data Output Select", "0"},
                                          {"DAC Mono Mix", "0"},
                                          {"ADC PCM Capture Volume", "195,195"},
                                          {"Playback Volume", "255,255"}})
    map[name] = value;
  for (std::string side : {"Left", "Right"}) {
    auto prefix = side.substr(0, 1);
    for (auto &name : std::vector<std::string>{
             side + " Output Mixer " + prefix + "INPUT3 Switch",
             side + " Output Mixer Boost Bypass Switch",
             side + " Input Mixer Boost Switch",
             "Mono Output Mixer " + side + " Switch"})
      map[name] = "off";
    map[side + " Input Boost Mixer " + prefix + "INPUT2 Volume"] = "0";
  }
  while (map.size() < 63)
    map["unused" + std::to_string(map.size())] = "0";
  return map;
}
Bench board(const Path &root) {
  return {root / "guard",
          root / "card",
          root / "model",
          root / "driver",
          root / "boot",
          root / "uuid",
          root / "amixer",
          root / "systemctl",
          root / "encodaurex",
          "6.6.98-8-aw2511",
          3000ms,
          1000ms};
}
Path temp() {
  char dir[] = "/tmp/ea-mixer-XXXXXX";
  check(mkdtemp(dir), "mkdtemp");
  return dir;
}
void until(const std::function<bool()> &fn) {
  auto end = Clock::now() + 6s;
  while (!fn()) {
    check(Clock::now() < end, "fixture timeout");
    std::this_thread::sleep_for(10ms);
  }
}
int fake(const Path &root, const std::string &cmd,
         std::vector<std::string> args) {
  auto settings = root / "settings";
  auto scenario = trim(contents(root / "scenario"));
  if (cmd == "systemctl")
    return 0;
  if (cmd == "amixer") {
    if (args.back() == "contents") {
      size_t index = 0;
      for (auto &[key, value] : layout())
        std::cout << "numid=" << ++index << " " << key << '='
                  << trim(contents(settings / key)) << '\n';
    } else if (std::find(args.begin(), args.end(), "cset") != args.end()) {
      auto key = args.at(args.size() - 2).substr(5);
      if (scenario == "failed-restore" && key == controls[3].first &&
          args.back() == "0")
        return 2;
      store(settings / key, args.back());
    } else {
      auto key = args.back().substr(5);
      std::cout << "  : values=" << trim(contents(settings / key)) << '\n';
    }
    return 0;
  }
  auto mode = args.at(1);
  store(root / mode, std::to_string(getpid()));
  if (mode == "io-play")
    return 0;
  store(root / "card/pcm0c/sub0/status",
        "state: RUNNING\nowner_pid : " +
            std::to_string(scenario == "wrong-owner" ? 1 : getpid()) + "\n");
  if (scenario == "owner-death" || scenario == "cancel" ||
      scenario == "wrong-owner")
    std::this_thread::sleep_for(8s);
  if (scenario == "cable")
    until([&] { return fs::exists(root / "io-play"); });
  store("capture.wav", "fixture");
  return 0;
}
void test(const std::string &scenario) {
  auto root = temp();
  struct Cleanup {
    Path dir;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(dir, error);
    }
  } cleanup{root};
  auto cfg = board(root);
  for (auto &dir : {cfg.guard, root / "job", root / "settings", root / "wm8960",
                    cfg.card / "pcm0c/sub0", cfg.card / "pcm0p/sub0"})
    fs::create_directories(dir);
  auto self = fs::canonical("/proc/self/exe");
  for (auto &name : {cfg.amixer, cfg.systemctl, cfg.binary})
    fs::create_symlink(self, name);
  fs::create_symlink(root / "wm8960", cfg.driver);
  store(cfg.model, "Radxa Cubie A7Z");
  store(cfg.boot, "test boot");
  store(cfg.uuid, "a2345678-aaaa-4444-aaaa-000000000001");
  store(root / "scenario", scenario);
  for (auto &[key, value] : layout())
    store(root / "settings" / key, value);
  store(cfg.card / "pcm0p/sub0/status",
        scenario == "busy" ? "running" : "closed");
  store(cfg.card / "pcm0c/sub0/status", "closed");
  auto mode = (scenario == "wrong-owner" || scenario == "cable") ? "cable"
              : scenario == "record"                             ? "record"
                                                                 : "replay";
  Child job({self, "job", root, mode});
  std::unique_ptr<Child> guard;
  if (scenario != "busy" && scenario != "no-watchdog") {
    until([&] { return fs::exists(cfg.guard / "armed"); });
    guard = std::make_unique<Child>(
        std::vector<std::string>{self, "job", root, "watchdog"});
  }
  if (scenario == "owner-death" || scenario == "cancel") {
    until([&] { return fs::exists(root / "io-capture"); });
    kill(job.pid(), scenario == "owner-death" ? SIGKILL : SIGTERM);
  }
  int status = -1;
  until([&] {
    status = job.poll();
    return status >= 0;
  });
  bool good =
      scenario == "record" || scenario == "cable" || scenario == "replay";
  check((status == 0) == good, "wrong job status");
  if (guard) {
    int code = -1;
    until([&] {
      code = guard->poll();
      return code >= 0;
    });
    check((code == 0) == (scenario != "failed-restore"),
          "wrong watchdog status");
  }
  check(fs::exists(cfg.guard / "armed") == (scenario == "failed-restore"),
        "incorrect final guard state");
  check(!fs::exists(cfg.guard / "ready"), "stale guard readiness");
  if (scenario != "failed-restore")
    for (auto &[key, value] : layout())
      check(trim(contents(root / "settings" / key)) == value,
            "mixer did not restore");
  check(fs::exists(root / "io-play") ==
            (scenario == "record" || scenario == "cable"),
        "unexpected playback");
  check(fs::exists(root / "io-capture") ==
            (scenario != "busy" && scenario != "no-watchdog" &&
             scenario != "record"),
        "unexpected capture");
  if (scenario == "cable" || scenario == "replay")
    check(contents(root / "job/capture.wav") == "fixture",
          "no capture artifact");
}
} // namespace
int main(int argc, char **argv) {
  try {
    umask(0077);
    Path exe = argv[0];
    auto name = exe.filename();
    if (name == "amixer" || name == "systemctl" || name == "encodaurex")
      return fake(exe.parent_path(), name, {argv, argv + argc});
    if (argc == 4 && std::string(argv[1]) == "job") {
      watch_signals();
      Path root = argv[2];
      return mixer_job(
          board(root), argv[3],
          root / (std::string(argv[3]) == "watchdog" ? "guard" : "job"));
    }
    check(argc == 2, "expected scenario");
    test(argv[1]);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
