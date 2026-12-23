#include "thermal_probe.hpp"
namespace fs = std::filesystem;
using namespace ea::safety;
using namespace ea::probe;
namespace {
struct Tree {
  char name[28] = "/tmp/ea-probe-test-XXXXXX";
  Path root;
  Tree() {
    check(mkdtemp(name), "fixture directory");
    root = name;
  }
  ~Tree() {
    std::error_code error;
    fs::remove_all(root, error);
  }
};
void put(const Path &path, const std::string &value) {
  fs::create_directories(path.parent_path());
  store(path, value);
}
void run() {
  Tree temporary;
  LinuxTree tree{temporary.root / "sys", temporary.root / "proc"};
  auto thermal = tree.sys / "class/thermal", zone = thermal / "thermal_zone0",
       proc = tree.proc,
       state = tree.sys / "devices/system/cpu/cpu0/cpuidle/state0";
  for (int index = 0; index < 8; ++index) {
    auto path = thermal / ("thermal_zone" + std::to_string(index));
    put(path / "type", "sensor" + std::to_string(index));
    put(path / "temp", "42000\n");
  }
  put(zone / "trip_point_0_temp", "90000");
  put(thermal / "cooling_device0/cur_state", "0");
  fs::create_directory_symlink("../cooling_device0", zone / "cdev0");
  put(proc / "uptime", "100.1 500");
  put(proc / "loadavg", "0.1 0.2 0.3 1/2 55");
  put(proc / "interrupts", " CPU0 CPU1\n 8: 1 9 peripheral vipcore_0\n 9: 0 3 "
                           "peripheral vipcore_0\n");
  put(tree.sys / "class/hwmon/hwmon0/name", "pwm-fan");
  put(tree.sys / "class/hwmon/hwmon0/pwm1", "77");
  put(tree.sys / "devices/system/cpu/cpufreq/policy0/scaling_cur_freq",
      "800000");
  put(tree.sys / "class/devfreq/dram/cur_freq", "500000000");
  put(state / "name", "WFI");
  put(state / "time", "10000");
  put(state / "usage", "10");
  put(proc / "stat", "cpu 100 0 100 800 0 0 0 0 0 0\n");
  auto process = [&](int ticks, int switches, int start) {
    put(proc / "7/stat", "7 (test ) worker) S 0 0 0 0 0 0 0 0 0 0 " +
                             std::to_string(ticks) + " 0 0 0 0 0 0 0 " +
                             std::to_string(start));
    put(proc / "7/status",
        "voluntary_ctxt_switches: 1\nnonvoluntary_ctxt_switches: " +
            std::to_string(switches) + "\n");
  };
  process(10, 4, 123);
  auto info = tree.inventory();
  check(info.at("zones").at("thermal_zone0").at("cooling").at("cdev0") ==
                "cooling_device0" &&
            info.at("irq").at("vipcore_0") == 13 &&
            info.at("thermal").size() == 8 &&
            info.at("hwmon").at("hwmon0").at("pwm1") == "77",
        "inventory");
  auto first = tree.counters(), one = tree.sample();
  put(proc / "stat", "cpu 110 0 110 970 10 0 0 0\n");
  put(proc / "interrupts", " CPU0 CPU1\n 8: 9 6 name vipcore_0\n");
  put(state / "time", "12000");
  put(state / "usage", "12");
  put(zone / "temp", "41000");
  process(12, 8, 123);
  auto last = tree.counters();
  auto report =
      summarize(first, last, Json::array({one, tree.sample()}), 2, 100);
  check(report.at("cpu").at("cpu") ==
                Json{{"busy_percent", 10}, {"iowait_percent", 5}} &&
            report.at("top_cpu").at(0).at("cpu_seconds") == 0.02 &&
            report.at("top_switches").at(0).at("context_switches") == 4 &&
            report.at("top_cpu").at(0).at("name") == "test ) worker",
        "process and CPU deltas");
  check(report.at("npu_irq_delta") == 2 &&
            report.at("idle_residency").at("cpu0").at("state0").at("time_us") ==
                2000 &&
            report.at("temperatures").at("thermal_zone0/sensor0") ==
                Json{{"median_mC", 41500},
                     {"peak_mC", 42000},
                     {"final_mC", 41000}} &&
            !report.at("first").contains("processes") &&
            !report.at("last").contains("processes"),
        "window summary");
  process(99, 199, 124);
  check(delta(first, tree.counters(), 2, 100).at("top_cpu").empty(),
        "PID reuse");
  auto rejected = [&] {
    try {
      tree.sample();
    } catch (const std::exception &) {
      return true;
    }
    return false;
  };
  put(zone / "temp", "120000");
  check(rejected(), "out of range sensor accepted");
  fs::remove_all(zone);
  check(rejected(), "missing sensor accepted");
}
} // namespace
int main() {
  try {
    run();
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
