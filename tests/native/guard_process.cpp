#include "monitor.hpp"
using namespace ea::safety;
namespace fs = std::filesystem;
int guard_entry(int, char **, const Path &, const Path &);
namespace {
void until(const std::function<bool()> &condition) {
  auto end = Clock::now() + 16s;
  while (!condition()) {
    check(Clock::now() < end, "guard fixture timed out");
    std::this_thread::sleep_for(20ms);
  }
}
int work(const Path &root, const std::string &mode) {
  auto ready = std::getenv("EA_READY_FILE"), go = std::getenv("EA_GO_FILE");
  check(ready && go, "missing handshake");
  int death = 0;
  check(!prctl(PR_GET_PDEATHSIG, &death) && death == SIGKILL,
        "parent death binding missing");
  store(ready, "ready\n");
  until([&] { return fs::exists(go); });
  store(root / "worker", std::to_string(getpid()));
  if (mode == "normal")
    return 0;
  if (mode == "fail")
    return 2;
  if (mode == "thermal")
    store(root / "sys/class/thermal/thermal_zone0/temp", "70000");
  std::this_thread::sleep_for(18s);
  return 0;
}
void test(const std::string &mode) {
  char pattern[] = "/tmp/ea-guard-XXXXXX";
  check(mkdtemp(pattern), "no fixture directory");
  Path root = pattern;
  struct Cleanup {
    Path root;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(root, error);
    }
  } cleanup{root};
  Path sys = root / "sys", proc = root / "proc", output = root / "guard";
  for (auto &path :
       {sys / "class/devfreq", sys / "devices/system/cpu/cpufreq", proc})
    fs::create_directories(path);
  int index = 0;
  for (auto &name : zones) {
    auto zone =
        sys / "class/thermal" / ("thermal_zone" + std::to_string(index++));
    fs::create_directories(zone);
    store(zone / "temp", "34000");
    store(zone / "type", name);
  }
  store(proc / "interrupts", " 42: 1 0 fake vipcore_0\n");
  auto self = fs::canonical("/proc/self/exe");
  Child guard({self, "supervise", root, "--output", output, "--start", "59",
               "--timeout", "3", "--", self, "worker", root, mode});
  until([&] { return fs::exists(root / "worker"); });
  if (mode == "kill")
    kill(guard.pid(), SIGKILL);
  if (mode == "cancel")
    kill(guard.pid(), SIGTERM);
  int status = -1;
  until([&] {
    status = guard.poll();
    return status >= 0;
  });
  check((status == 0) == (mode == "normal"), "unexpected guard status");
  auto pid = trim(contents(root / "worker"));
  until([&] {
    auto stat = optional_text(Path("/proc") / pid / "stat");
    auto end = stat.rfind(')');
    return stat.empty() || (end != std::string::npos &&
                            stat.substr(end + 1).starts_with(" Z "));
  });
  if (mode != "kill") {
    auto result = Json::parse(contents(output / "result.json"));
    check(result.at("state") == (mode == "normal" ? "COMPLETE"
                                 : mode == "fail" ? "FAILED"
                                                  : "STOPPED"),
          "incorrect guard receipt");
    if (mode == "thermal")
      check(result.at("reason").get<std::string>().find("thermal cutoff") !=
                std::string::npos,
            "missing cutoff reason");
  }
}
} // namespace
int main(int argc, char **argv) {
  try {
    umask(0077);
    if (argc == 4 && std::string(argv[1]) == "worker")
      return work(argv[2], argv[3]);
    if (argc >= 4 && std::string(argv[1]) == "supervise") {
      Path root = argv[2];
      return guard_entry(argc - 2, argv + 2, root / "sys", root / "proc");
    }
    check(argc == 2, "expected scenario");
    test(argv[1]);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
