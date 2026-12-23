#include "lease.hpp"

using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
int test(const std::string &scenario) {
  char pattern[] = "/tmp/ea-lease-XXXXXX";
  check(mkdtemp(pattern), "test directory unavailable");
  Path root = pattern;
  struct Cleanup {
    Path dir;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(dir, error);
    }
  } cleanup{root};
  auto dram = root / "class/devfreq/a020000.dmcfreq",
       cpu = root / "devices/system/cpu/cpufreq/policy6";
  for (auto &dir : {dram / "device/of_node", root / "sunxi-dmcfreq",
                    root / "firmware/devicetree/base", cpu})
    fs::create_directories(dir);
  store(root / "firmware/devicetree/base/model", "Radxa Cubie A7Z");
  fs::create_symlink(root /
                         (scenario == "bad-driver" ? "class" : "sunxi-dmcfreq"),
                     dram / "device/driver");
  store(dram / "device/of_node/compatible", "allwinner,sun60iw2-dmc");
  store(dram / "available_governors", "performance sunxi_actmon");
  store(dram / "governor",
        scenario == "wrong-governor" ? "sunxi_actmon" : "performance");
  for (auto &[name, value] : std::map<std::string, std::string>{
           {"related_cpus", "6 7"},
           {"affected_cpus", "6 7"},
           {"scaling_driver", "cpufreq-dt"},
           {"scaling_governor", "ondemand"},
           {"scaling_min_freq", "408000"},
           {"scaling_max_freq", "2002000"},
           {"cpuinfo_max_freq", "2002000"},
           {"scaling_available_frequencies", "408000 1014000 2002000"}})
    store(cpu / name, value);
  ClockLease lease;
  bool rejected = false;
  try {
    lease = lease_profile(root, scenario == "bad-cap"     ? 1300000
                                : scenario == "dram-only" ? 0
                                                          : 1014000);
  } catch (const std::exception &) {
    rejected = true;
  }
  if (scenario == "bad-cap" || scenario == "bad-driver" ||
      scenario == "wrong-governor") {
    check(rejected && trim(contents(cpu / "scaling_max_freq")) == "2002000",
          "bad preflight accepted");
    return 0;
  }
  check(!rejected, "good preflight refused");
  Fd input, controller;
  pair(input, controller);
  auto owner = fork();
  check(owner >= 0, "fork failed");
  if (!owner) {
    try {
      controller.reset();
      check(dup2(input.value, STDIN_FILENO) >= 0, "stdin");
      input.reset();
      Fd log(open((root / "evidence").c_str(), O_WRONLY | O_CREAT | O_APPEND,
                  0600));
      check(log.value >= 0 && dup2(log.value, STDOUT_FILENO) >= 0, "log");
      watch_signals();
      _exit(run_lease(
          lease,
          (scenario == "stopped-owner" || scenario == "timeout") ? 750ms : 5s));
    } catch (...) {
      _exit(1);
    }
  }
  input.reset();
  auto until = [&](auto fn) {
    auto deadline = Clock::now() + 5s;
    while (!fn()) {
      check(Clock::now() < deadline, "lease fixture timed out");
      std::this_thread::sleep_for(10ms);
    }
  };
  until([&] {
    return optional_text(root / "evidence").find("cap_requested_khz") !=
               std::string::npos ||
           (scenario == "dram-only" &&
            optional_text(root / "evidence").find("sunxi_actmon") !=
                std::string::npos);
  });
  check(trim(contents(dram / "governor")) == "sunxi_actmon",
        "demand governor missing");
  check(trim(contents(cpu / "scaling_max_freq")) ==
            (lease.cap ? "1014000" : "2002000"),
        "unexpected CPU ceiling");
  if (scenario == "restore-error") {
    fs::remove(lease.maximum);
    fs::create_directory(lease.maximum);
  }
  if (scenario == "kill")
    kill(owner, SIGKILL);
  else if (scenario == "stopped-owner")
    kill(owner, SIGSTOP);
  else if (scenario == "signal")
    kill(owner, SIGTERM);
  else if (scenario != "timeout")
    controller.reset();
  until([&] {
    return optional_text(root / "evidence").find("\"rollback\"") !=
           std::string::npos;
  });
  if (scenario == "stopped-owner")
    kill(owner, SIGCONT);
  controller.reset();
  int status;
  check(waitpid(owner, &status, 0) == owner, "owner did not exit");
  auto records = lines(contents(root / "evidence"));
  auto result = Json::parse(records.back());
  check(result.at("rollback") == (scenario != "restore-error"),
        "wrong rollback receipt");
  check(trim(contents(dram / "governor")) == "performance",
        "DRAM did not restore");
  if (scenario != "restore-error")
    check(trim(contents(cpu / "scaling_max_freq")) == "2002000",
          "A76 did not restore");
  if (scenario == "restore-error" || scenario == "signal")
    check(WIFEXITED(status) && WEXITSTATUS(status) != 0,
          "failure not reported");
  else if (scenario == "kill")
    check(WIFSIGNALED(status), "owner did not die");
  else
    check(WIFEXITED(status) && !WEXITSTATUS(status),
          "unexpected owner failure");
  return 0;
}
} // namespace
int main(int argc, char **argv) {
  try {
    check(argc == 2, "expected scenario");
    return test(argv[1]);
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
