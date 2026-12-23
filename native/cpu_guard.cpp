#include "bench.hpp"
#include <chrono>
#include <csignal>
#include <fstream>
#include <sched.h>
#include <set>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>

namespace ea {
namespace {
using Clock = std::chrono::steady_clock;
std::string field(const Path &path) {
  std::ifstream file(path);
  std::string value;
  require(bool(std::getline(file, value)), "cannot read board sensor");
  return value;
}
int temperatures() {
  static const std::set<std::string> expected{
      "cpul_thermal_zone", "ddr_thermal_zone", "npu_thermal_zone",
      "cpub_thermal_zone", "gpu_thermal_zone", "cpul_idle_zone",
      "cpub_idle_zone",    "skin_zone"};
  std::set<std::string> seen;
  int peak = 0;
  for (auto &entry :
       std::filesystem::directory_iterator("/sys/class/thermal")) {
    if (!entry.path().filename().string().starts_with("thermal_zone"))
      continue;
    require(seen.insert(field(entry.path() / "type")).second,
            "duplicate board sensor");
    auto value = field(entry.path() / "temp");
    size_t used;
    int milli = std::stoi(value, &used);
    require(used == value.size() && milli > 0 && milli < 120000,
            "invalid board temperature");
    peak = std::max(peak, milli);
  }
  require(seen == expected, "board sensor set changed");
  return peak;
}
} // namespace
int guarded_music(const std::vector<std::string> &args,
                  const std::function<int()> &work) {
  bool neural =
      (args[0] == "codec" || args[0] == "cpu" || args[0] == "player") &&
      args.size() > 1 && args[1] != "inspect" && args[1] != "split" &&
      args[1] != "recover";
  Path identity = "/proc/device-tree/model";
  if (!neural || !std::filesystem::exists(identity))
    return work();
  std::ifstream input(identity);
  std::string model;
  std::getline(input, model, '\0');
  require(model == "Radxa Cubie A7Z",
          "unsupported board for native CPU inference");
  auto deadline = Clock::now() + std::chrono::seconds(60);
  for (int cool = 0; cool < 3;) {
    require(Clock::now() < deadline, "board not cool enough for CPU inference");
    cool = temperatures() <= 59000 ? cool + 1 : 0;
    if (cool < 3)
      std::this_thread::sleep_for(std::chrono::milliseconds(300));
  }
  auto parent = getpid(), child = fork();
  require(child >= 0, "cannot start guarded CPU worker");
  if (!child) {
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent)
      _exit(2);
    cpu_set_t allowed;
    CPU_ZERO(&allowed);
    CPU_SET(0, &allowed);
    if (sched_setaffinity(0, sizeof(allowed), &allowed))
      _exit(2);
    return work();
  }
  deadline = Clock::now() + std::chrono::minutes(10);
  int status = 0;
  try {
    while (true) {
      auto waited = waitpid(child, &status, WNOHANG);
      if (waited == child)
        break;
      if (waited < 0 && errno == EINTR)
        continue;
      require(waited == 0, "cannot supervise CPU worker");
      require(temperatures() < 68000, "CPU job stopped at thermal limit");
      require(Clock::now() < deadline, "CPU job timeout");
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
  } catch (...) {
    kill(child, SIGKILL);
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {
    }
    throw;
  }
  return WIFEXITED(status) ? WEXITSTATUS(status) : 2;
}
} // namespace ea
