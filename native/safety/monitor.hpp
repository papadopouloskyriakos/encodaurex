#pragma once
#include "lease.hpp"
#include <cmath>
#include <deque>
#include <numeric>

namespace ea::safety {
inline const std::set<std::string> zones{
    "cpul_thermal_zone", "ddr_thermal_zone", "npu_thermal_zone",
    "cpub_thermal_zone", "gpu_thermal_zone", "cpul_idle_zone",
    "cpub_idle_zone",    "skin_zone"};
inline std::set<std::string> keys(const Json &object) {
  check(object.is_object(), "expected sensor object");
  std::set<std::string> result;
  for (const auto &item : object.items())
    result.insert(item.key());
  return result;
}
inline std::vector<Path> matching(const Path &root, std::string prefix) {
  std::vector<Path> result;
  for (const auto &entry : std::filesystem::directory_iterator(root))
    if (entry.path().filename().string().starts_with(prefix))
      result.push_back(entry.path());
  std::sort(result.begin(), result.end());
  return result;
}
inline std::string field(const Path &path) { return trim(contents(path)); }
inline Json sensors(const Path &thermal) {
  Json result = Json::object();
  for (const auto &zone : matching(thermal, "thermal_zone")) {
    auto key = zone.filename().string() + "/" + field(zone / "type");
    double value = integer(field(zone / "temp")) * .001;
    check(value > 0 && value < 120, "invalid thermal sensor");
    result[key] = value;
  }
  check(result.size() == 8, "expected eight thermal zones");
  return result;
}
inline Json protections(const Path &thermal) {
  Json result = Json::object();
  for (const auto &zone : matching(thermal, "thermal_zone")) {
    Json entry;
    for (const auto *key : {"type", "mode", "policy"})
      entry[key] = field(zone / key);
    auto &trips = entry["trips"] = Json::object();
    for (const auto &path : matching(zone, "trip_point_"))
      trips[path.filename().string()] = field(path);
    auto &cooling = entry["cooling"] = Json::object();
    for (const auto &path : matching(zone, "cdev")) {
      if (!std::filesystem::is_symlink(path))
        continue;
      auto device = std::filesystem::canonical(path);
      auto name = path.filename().string();
      cooling[name] = {{"device", device.filename().string()},
                       {"type", field(device / "type")},
                       {"max_state", field(device / "max_state")},
                       {"trip", field(zone / (name + "_trip_point"))},
                       {"weight", field(zone / (name + "_weight"))}};
    }
    result[zone.filename().string() + "/" + entry["type"].get<std::string>()] =
        entry;
  }
  return result;
}
inline Json benchmark_limits(const Json &config, double stop) {
  Json limits = Json::object();
  std::set<std::string> seen;
  for (const auto &[key, zone] : config.items()) {
    auto kind = zone.at("type").get<std::string>();
    check(seen.insert(kind).second && zone.at("mode") == "enabled" &&
              zone.at("policy") == "power_allocator",
          "kernel protections changed");
    std::map<std::string, std::vector<int>> temperatures;
    for (const auto &[name, value] : zone.at("trips").items())
      if (name.ends_with("_type"))
        temperatures[value.get<std::string>()].push_back(
            integer(zone.at("trips")
                        .at(name.substr(0, name.size() - 4) + "temp")
                        .get<std::string>()));
    if (kind == "skin_zone")
      check(temperatures["critical"] == std::vector<int>{50000},
            "skin critical trip changed");
    else if (kind.ends_with("_idle_zone")) {
      auto expected = kind == "cpul_idle_zone"
                          ? std::vector<int>{70000, 90000}
                          : std::vector<int>{90000, 100000};
      check(temperatures["passive"] == expected && !zone.at("cooling").empty(),
            "idle cooling changed");
    } else {
      check(temperatures["critical"] == std::vector<int>{110000},
            "physical critical trip changed");
      if (kind == "cpul_thermal_zone" || kind == "cpub_thermal_zone")
        check(temperatures["passive"] == std::vector<int>{60000} &&
                  !zone.at("cooling").empty(),
              "CPU cooling changed");
    }
    limits[key] = kind == "skin_zone" ? std::min(stop, 45.) : stop;
  }
  check(seen == zones, "unexpected protected zone set");
  return limits;
}
inline void check_limits(const Json &values, const Json &limits) {
  check(keys(values) == keys(limits), "thermal sensor set changed");
  for (const auto &[key, raw] : values.items()) {
    double value = raw.get<double>();
    check(value > 0 && value < 120 && value < limits.at(key).get<double>(),
          "thermal cutoff or invalid temperature at " + key);
  }
}
inline double hottest(const Json &values) {
  double maximum = 0;
  for (const auto &item : values)
    maximum = std::max(maximum, item.get<double>());
  return maximum;
}
inline std::vector<std::string> process_fields(pid_t pid) {
  auto text = field(Path("/proc") / std::to_string(pid) / "stat");
  auto end = text.rfind(')');
  check(end != std::string::npos, "invalid process stat");
  auto list = words(text.substr(end + 1));
  check(list.size() > 36 && list[0] != "Z", "process exited");
  return list;
}
inline Json telemetry(const Path &sys, pid_t worker = -1) {
  Json result = {{"tick_hz", sysconf(_SC_CLK_TCK)}};
  auto &policies = result["policies"] = Json::object();
  for (const auto &path :
       matching(sys / "devices/system/cpu/cpufreq", "policy")) {
    auto &policy = policies[path.filename().string()];
    for (const auto *key :
         {"affected_cpus", "scaling_governor", "scaling_cur_freq",
          "scaling_min_freq", "scaling_max_freq", "stats/time_in_state"})
      policy[key] = field(path / key);
    auto hardware = path / "cpuinfo_cur_freq";
    if (access(hardware.c_str(), R_OK) == 0)
      policy["cpuinfo_cur_freq"] = field(hardware);
    else if (errno == ENOENT)
      policy["cpuinfo_cur_freq_access"] = "not exposed";
    else if (errno == EACCES)
      policy["cpuinfo_cur_freq_access"] =
          "not readable by unprivileged monitor";
    else
      throw std::runtime_error("cannot inspect CPU clock");
  }
  check(keys(policies) == std::set<std::string>{"policy0", "policy6"},
        "expected both CPU policies");
  for (const auto &path : matching(sys / "class/devfreq", ""))
    for (const auto *key : {"governor", "cur_freq", "trans_stat"})
      result["devices"][path.filename().string()][key] = field(path / key);
  check(result.at("devices").contains("a020000.dmcfreq"),
        "DRAM telemetry unavailable");
  result["cooling"] = Json::object();
  for (const auto &path : matching(sys / "class/thermal", "cooling_device"))
    result["cooling"][path.filename().string()] = {
        {"type", field(path / "type")},
        {"state", integer(field(path / "cur_state"))}};
  if (worker > 0) {
    try {
      auto stat = process_fields(worker);
      result["worker"] = {
          {"last_cpu", integer(stat[36])},
          {"cpu_ticks", std::stoll(stat[11]) + std::stoll(stat[12])},
          {"start_ticks", std::stoll(stat[19])}};
    } catch (const std::exception &) {
      if (kill(worker, 0) < 0 && errno == ESRCH)
        result["worker_exited"] = true;
      else {
        auto raw =
            optional_text(Path("/proc") / std::to_string(worker) / "stat");
        auto end = raw.rfind(')');
        check(raw.empty() || (end != std::string::npos &&
                              raw.substr(end + 1).starts_with(" Z ")),
              "worker stat unreadable");
        result["worker_exited"] = true;
      }
    }
  }
  return result;
}
inline void check_cap(const Json &sample, const Json &baseline, int cap) {
  for (const auto *name : {"policy0", "policy6"})
    for (const auto *key :
         {"affected_cpus", "scaling_governor", "scaling_min_freq"})
      check(sample.at("policies").at(name).at(key) ==
                baseline.at("policies").at(name).at(key),
            "CPU policy invariant changed");
  auto &big = sample.at("policies").at("policy6");
  check(big.at("affected_cpus") == "6 7", "wrong capped CPU set");
  int minimum = integer(big.at("scaling_min_freq"));
  for (const auto *key :
       {"scaling_max_freq", "scaling_cur_freq", "cpuinfo_cur_freq"}) {
    if (std::string(key) == "cpuinfo_cur_freq" && !big.contains(key))
      continue;
    int actual = integer(big.at(key));
    check(minimum <= actual && actual <= cap,
          "CPU frequency exceeds bounded profile");
  }
}
struct Progress {
  double start, updated;
  long long sequence = -1;
  Json value;
  explicit Progress(double now) : start(now), updated(now) {}
  Json read(const Path &path, double now) {
    auto text = optional_text(path);
    if (!text.empty()) {
      check(text.size() <= 16384, "oversized worker progress");
      auto next = Json::parse(text);
      check(next.at("sequence").is_number_integer(),
            "invalid progress sequence");
      double stamp = next.at("monotonic").get<double>();
      auto number = next.at("sequence").get<long long>();
      check(std::isfinite(stamp) && stamp <= now + .1 && number >= sequence,
            "invalid worker progress");
      if (stamp >= start && number > sequence) {
        updated = stamp;
        sequence = number;
        value = next;
      }
    }
    check(now - updated < 15, "worker progress watchdog expired");
    return value;
  }
};
// The guard's sample clock runs across standby and music. The programme
// clock starts once and can never be paused, extended or set in the future.
struct InputStandby {
  double began, previous, limit;
  std::optional<double> programme_origin;
  InputStandby(double start, double seconds) : began(start), previous(start), limit(seconds) {}
  bool sample(double now, const Json &progress) {
    check(now >= previous && now - previous <= 3, "thermal monitor sampling gap");
    previous = now;
    if (progress.contains("origin_monotonic") && !progress.at("origin_monotonic").is_null()) {
      double origin = progress.at("origin_monotonic");
      check(std::isfinite(origin) && origin >= began && origin <= now &&
                origin <= began + limit && (!programme_origin || origin == *programme_origin),
            "invalid programme start after standby");
      if (!programme_origin) {
        programme_origin = origin;
        return true;
      }
    } else {
      check(!programme_origin && now - began < limit,
            "input standby expired or programme clock lost");
    }
    return false;
  }
};
struct Equilibrium {
  std::vector<Json> current;
  std::deque<Json> history;
  int index = 0, consecutive = 0;
  double last = -1;
  Json add(double elapsed, const Json &values) {
    check(std::isfinite(elapsed) && elapsed >= 0 &&
              (last < 0 || (elapsed >= last && elapsed - last <= 3)),
          "thermal monitor sampling gap");
    last = elapsed;
    Json selected;
    for (const auto &[key, raw] : values.items()) {
      check(std::isfinite(raw.get<double>()), "invalid sample");
      auto name = key.substr(key.rfind('/') + 1);
      if (name.ends_with("_thermal_zone") && zones.contains(name))
        selected[name] = raw;
    }
    check(selected.size() == 5, "incomplete equilibrium sensors");
    selected["hottest"] = hottest(values);
    int next = int(elapsed / 30);
    Json report;
    if (next != index) {
      check(next == index + 1 && current.size() >= 10,
            "incomplete thermal bin");
      Json row = {{"end_seconds", next * 30}, {"samples", current.size()}};
      for (const auto &[key, unused] : selected.items()) {
        std::vector<double> data;
        for (auto &sample : current)
          data.push_back(sample.at(key));
        std::sort(data.begin(), data.end());
        row["median_c"][key] =
            (data[(data.size() - 1) / 2] + data[data.size() / 2]) / 2;
        row["peak_c"][key] = data.back();
      }
      history.push_back(row);
      if (history.size() > 10)
        history.pop_front();
      bool stable = history.size() == 10;
      Json trends = Json::object();
      if (stable) {
        for (const auto &[key, unused] : selected.items()) {
          double numerator = 0, denominator = 0;
          for (size_t idx = 0; idx < 10; ++idx) {
            double centered = (double(idx) - 4.5) * .5;
            numerator += centered * history[idx]["median_c"][key].get<double>();
            denominator += centered * centered;
          }
          double slope = numerator / denominator;
          auto median = [&](size_t idx) {
            return history[idx]["median_c"][key].get<double>();
          };
          double change = (median(8) + median(9) - median(0) - median(1)) / 2;
          trends[key] = {{"slope_c_per_minute", slope},
                         {"early_late_c", change}};
          stable &= std::abs(slope) <= .10 && std::abs(change) <= .5;
        }
      }
      consecutive = stable ? consecutive + 1 : 0;
      report = row;
      report.update(
          Json{{"trends", trends},
               {"stable", stable},
               {"consecutive", consecutive},
               {"equilibrium", next * 30 >= 600 && consecutive >= 3}});
      index = next;
      current.clear();
    }
    current.push_back(std::move(selected));
    return report;
  }
};
} // namespace ea::safety
