#include "monitor.hpp"
using namespace ea::safety;
namespace {
template <class Function> void rejects(Function operation) {
  bool rejected = false;
  try {
    operation();
  } catch (const std::exception &) {
    rejected = true;
  }
  check(rejected, "unsafe input accepted");
}
void test() {
  Json config, values;
  int index = 0;
  for (const auto &name : zones) {
    auto key = "thermal_zone" + std::to_string(index++) + "/" + name;
    auto &zone = config[key];
    zone = {{"type", name},
            {"mode", "enabled"},
            {"policy", "power_allocator"},
            {"cooling", Json::object()}};
    auto &trips = zone["trips"];
    auto add = [&](int trip, std::string kind, int temp) {
      auto prefix = "trip_point_" + std::to_string(trip);
      trips[prefix + "_type"] = kind;
      trips[prefix + "_temp"] = std::to_string(temp);
    };
    if (name == "skin_zone")
      add(0, "critical", 50000);
    else if (name.ends_with("_idle_zone")) {
      bool little = name == "cpul_idle_zone";
      add(0, "passive", little ? 70000 : 90000);
      add(1, "passive", little ? 90000 : 100000);
      zone["cooling"]["cdev0"] = "fixture";
    } else {
      add(0, "critical", 110000);
      if (name == "cpub_thermal_zone" || name == "cpul_thermal_zone") {
        add(1, "passive", 60000);
        zone["cooling"]["cdev0"] = "fixture";
      }
    }
    values[key] = 34.;
  }
  auto limits = benchmark_limits(config, 80);
  check_limits(values, limits);
  for (const auto &[key, limit] : limits.items()) {
    auto hot = values;
    hot[key] = limit;
    rejects([&] { check_limits(hot, limits); });
    auto absent = values;
    absent.erase(key);
    rejects([&] { check_limits(absent, limits); });
    auto bad = config;
    bad[key]["mode"] = "disabled";
    rejects([&] { benchmark_limits(bad, 80); });
  }
  Json idle = {{"origin_monotonic", nullptr}}, active = {{"origin_monotonic", 103.0}};
  InputStandby standby(100, 5);
  check(!standby.sample(101, idle) && standby.sample(103, active) &&
            !standby.sample(104, active), "standby failed to latch programme origin");
  rejects([&] { standby.sample(105, idle); });
  rejects([&] { standby.sample(106, Json{{"origin_monotonic", 104.0}}); });
  for (auto bad : {99.0, 102.5}) {
    InputStandby clock(100, 5);
    rejects([&] { clock.sample(101, Json{{"origin_monotonic", bad}}); });
  }
  InputStandby blind(100, 30), expired(100, 2);
  rejects([&] { blind.sample(103.01, idle); });
  rejects([&] { expired.sample(102, idle); });
  Equilibrium steady;
  Json row;
  for (int second = 0; second <= 600; ++second) {
    auto result = steady.add(second, values);
    if (!result.is_null())
      row = result;
  }
  check(row.at("equilibrium") == true && row.at("end_seconds") == 600,
        "stable samples failed equilibrium");
  rejects([&] { steady.add(604, values); });
  Equilibrium warm;
  for (int second = 0; second <= 600; ++second) {
    auto warming = values;
    for (auto &value : warming)
      value = 33. + second * .005;
    auto result = warm.add(second, warming);
    if (!result.is_null())
      check(!result.at("equilibrium").get<bool>(), "drift qualified as stable");
  }
  Json policy = {{"affected_cpus", "6 7"},
                 {"scaling_min_freq", "416000"},
                 {"scaling_max_freq", "1014000"},
                 {"scaling_cur_freq", "416000"},
                 {"scaling_governor", "ondemand"}};
  Json base = {{"policies", {{"policy0", policy}, {"policy6", policy}}}};
  check_cap(base, base, 1014000);
  auto lost = base;
  lost["policies"]["policy6"]["cpuinfo_cur_freq"] = "2002000";
  rejects([&] { check_cap(lost, base, 1014000); });
  char path[] = "/tmp/ea-progress-XXXXXX";
  Fd file(mkstemp(path));
  check(file.value >= 0, "fixture file");
  struct Cleanup {
    Path name;
    ~Cleanup() { unlink(name.c_str()); }
  } cleanup{path};
  Progress progress(100);
  store(path, R"({"sequence":1,"monotonic":101.0})");
  check(progress.read(path, 101).at("sequence") == 1, "missing progress");
  rejects([&] { progress.read(path, 116); });
  store(path, R"({"sequence":0,"monotonic":102.0})");
  rejects([&] { progress.read(path, 102); });
  store(path, R"({"sequence":2,"monotonic":150.0})");
  rejects([&] { progress.read(path, 102); });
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
