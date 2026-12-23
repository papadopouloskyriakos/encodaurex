#include "thermal_probe.hpp"
#include <fnmatch.h>
#include <numeric>
#include <sys/utsname.h>

namespace ea::probe {
using namespace safety;
namespace fs = std::filesystem;
namespace {
std::vector<Path> paths(const Path &root, const char *pattern) {
  std::vector<Path> matches;
  std::error_code error;
  for (auto &entry : fs::directory_iterator(root, error))
    if (!fnmatch(pattern, entry.path().filename().c_str(), 0))
      matches.push_back(entry.path());
  std::sort(matches.begin(), matches.end());
  return matches;
}
Json text(const Path &path) {
  try {
    return trim(contents(path));
  } catch (const std::runtime_error &) {
    return nullptr;
  }
}
Json fields(const Path &dir, std::initializer_list<const char *> names) {
  auto result = Json::object();
  for (auto name : names) {
    auto value = text(dir / name);
    if (!value.is_null())
      result[name] = std::move(value);
  }
  return result;
}
template <class Fn> Json collect(const Path &dir, const char *pattern, Fn fn) {
  auto result = Json::object();
  for (auto &path : paths(dir, pattern))
    result[path.filename().string()] = fn(path);
  return result;
}
long long number(const std::string &str) {
  long long value;
  auto parsed = std::from_chars(str.data(), str.data() + str.size(), value);
  check(parsed.ec == std::errc{} && parsed.ptr == str.data() + str.size() &&
            value >= 0,
        "invalid kernel counter");
  return value;
}
long long value(const Path &path) { return number(trim(contents(path))); }
Json temperatures(const Path &sys) {
  auto result = Json::object();
  for (auto &path : paths(sys / "class/thermal", "thermal_zone*")) {
    auto temp = value(path / "temp");
    auto type = trim(contents(path / "type"));
    check(temp > 0 && temp < 120000 && !type.empty(), "invalid thermal sensor");
    result[path.filename().string() + "/" + type] = temp;
  }
  check(result.size() == 8, "expected eight thermal zones");
  return result;
}
Json policies(const Path &sys) {
  return collect(sys / "devices/system/cpu/cpufreq", "policy*", [](auto &path) {
    return fields(
        path, {"affected_cpus", "scaling_driver", "scaling_governor",
               "scaling_available_governors", "scaling_available_frequencies",
               "scaling_min_freq", "scaling_max_freq", "scaling_cur_freq",
               "cpuinfo_min_freq", "cpuinfo_max_freq", "stats/time_in_state"});
  });
}
Json devices(const Path &sys) {
  return collect(sys / "class/devfreq", "*", [](auto &path) {
    auto item = fields(path, {"name", "governor", "available_governors",
                              "available_frequencies", "cur_freq", "min_freq",
                              "max_freq", "trans_stat"});
    item["power"] = fields(path / "device/power",
                           {"control", "runtime_status", "runtime_active_time",
                            "runtime_suspended_time", "autosuspend_delay_ms"});
    return item;
  });
}
Json idle(const Path &sys) {
  return collect(sys / "devices/system/cpu", "cpu[0-9]*", [](auto &cpu) {
    return collect(cpu / "cpuidle", "state*", [](auto &state) {
      return fields(state, {"name", "desc", "latency", "residency", "disable",
                            "time", "usage"});
    });
  });
}
Json interrupts(const Path &proc) {
  auto result = Json::object();
  auto data = text(proc / "interrupts");
  if (!data.is_string())
    return result;
  for (auto &line : lines(data.get<std::string>())) {
    std::istringstream row(line);
    std::string irq, word, name;
    if (!(row >> irq) || !irq.ends_with(':'))
      continue;
    long long sum = 0;
    bool counts = true, any = false;
    while (row >> word) {
      name = word;
      counts =
          counts && word.find_first_not_of("0123456789") == std::string::npos;
      if (counts) {
        sum += number(word);
        any = true;
      }
    }
    if (any)
      result[name] = result.value(name, 0LL) + sum;
  }
  return result;
}
Json processes(const Path &proc) {
  auto result = Json::object();
  for (auto &pid : paths(proc, "[0-9]*")) {
    try {
      auto stat = contents(pid / "stat");
      auto begin = stat.find('('), end = stat.rfind(')');
      if (begin >= end || end == std::string::npos)
        continue;
      std::istringstream tail(stat.substr(end + 1));
      std::vector<std::string> vals{std::istream_iterator<std::string>(tail),
                                    {}};
      if (vals.size() < 20)
        continue;
      long long switches = 0;
      for (auto &line : lines(contents(pid / "status"))) {
        std::istringstream row(line);
        std::string key, count;
        if (row >> key >> count && (key == "voluntary_ctxt_switches:" ||
                                    key == "nonvoluntary_ctxt_switches:"))
          switches += number(count);
      }
      result[pid.filename().string()] = {
          {"name", stat.substr(begin + 1, end - begin - 1)},
          {"state", vals[0]},
          {"ticks", number(vals[11]) + number(vals[12])},
          {"start", number(vals[19])},
          {"switches", switches}};
    } catch (const std::runtime_error &) {
      continue;
    }
  }
  return result;
}
Json load_average(const Path &proc) {
  std::istringstream row(contents(proc / "loadavg"));
  std::array<double, 3> avg;
  check(bool(row >> avg[0] >> avg[1] >> avg[2]), "missing load averages");
  return avg;
}
Json top(Json values, const char *key) {
  std::stable_sort(values.begin(), values.end(),
                   [&](const Json &left, const Json &right) {
                     return left.at(key) > right.at(key);
                   });
  if (values.size() > 12)
    values.erase(values.begin() + 12, values.end());
  return values;
}
} // namespace
Json LinuxTree::inventory() const {
  utsname host{};
  check(!uname(&host), "kernel identity unavailable");
  auto thermal = sys / "class/thermal",
       cpuidle = sys / "devices/system/cpu/cpuidle";
  auto zones = collect(thermal, "thermal_zone*", [](auto &path) {
    auto zone = fields(path, {"type", "mode", "policy", "sustainable_power"});
    zone["trips"] = collect(path, "trip_point_*", text);
    zone["cooling"] = Json::object();
    for (auto &link : paths(path, "cdev[0-9]*"))
      if (fs::is_symlink(link))
        zone["cooling"][link.filename().string()] =
            fs::weakly_canonical(link).filename().string();
    return zone;
  });
  auto hwmon = collect(sys / "class/hwmon", "hwmon*", [](auto &path) {
    Json item = {{"name", text(path / "name")}};
    for (auto pattern : {"fan*_input", "pwm[0-9]", "power*_input",
                         "power*_average", "in*_input", "curr*_input"})
      item.update(collect(path, pattern, text));
    return item;
  });
  auto display = Json::object();
  for (auto &path : paths(sys / "class/drm", "card*-*"))
    if (fs::exists(path / "status"))
      display[path.filename().string()] = text(path / "status");
  return {{"kernel", host.release},
          {"architecture", host.machine},
          {"model", optional_text(sys / "firmware/devicetree/base/model")},
          {"uptime_seconds", std::stod(contents(proc / "uptime"))},
          {"thermal", temperatures(sys)},
          {"zones", zones},
          {"cooling",
           collect(thermal, "cooling_device*",
                   [](auto &path) {
                     return fields(path, {"type", "cur_state", "max_state"});
                   })},
          {"hwmon", hwmon},
          {"policies", policies(sys)},
          {"idle", idle(sys)},
          {"devices", devices(sys)},
          {"idle_driver", text(cpuidle / "current_driver")},
          {"idle_governor", text(cpuidle / "current_governor_ro")},
          {"display", display},
          {"power_supply", collect(sys / "class/power_supply", "*",
                                   [](auto &path) {
                                     return fields(
                                         path, {"type", "online", "voltage_now",
                                                "current_now", "power_now"});
                                   })},
          {"irq", interrupts(proc)},
          {"load", load_average(proc)}};
}
Json LinuxTree::counters() const {
  auto cpu = Json::object();
  for (auto &line : lines(contents(proc / "stat"))) {
    std::istringstream row(line);
    std::string name, count;
    if (!(row >> name) || !name.starts_with("cpu"))
      continue;
    std::array<long long, 8> values;
    for (auto &counter : values) {
      check(bool(row >> count), "incomplete CPU counters");
      counter = number(count);
    }
    cpu[name] = values;
  }
  check(!cpu.empty(), "missing CPU counters");
  Json pressure;
  for (auto key : {"cpu", "io", "memory"})
    pressure[key] = text(proc / "pressure" / key);
  return {{"cpu", cpu},
          {"processes", processes(proc)},
          {"irq", interrupts(proc)},
          {"idle", idle(sys)},
          {"policies", policies(sys)},
          {"devices", devices(sys)},
          {"pressure", pressure}};
}
Json LinuxTree::sample() const {
  auto fans = Json::object();
  for (auto &path : paths(sys / "class/hwmon", "hwmon*")) {
    auto name = text(path / "name");
    if (name == "pwmfan" || name == "pwm-fan")
      fans[path.filename().string()] = text(path / "pwm1");
  }
  return {{"thermal_mC", temperatures(sys)},
          {"load", load_average(proc)},
          {"cpu_khz", collect(sys / "devices/system/cpu/cpufreq", "policy*",
                              [](auto &path) {
                                return value(path / "scaling_cur_freq");
                              })},
          {"devfreq_hz",
           collect(sys / "class/devfreq", "*",
                   [](auto &path) { return value(path / "cur_freq"); })},
          {"fan_pwm", fans}};
}
Json delta(const Json &first, const Json &last, double elapsed, long ticks) {
  check(ticks > 0, "invalid kernel clock tick rate");
  auto cpu = Json::object(), residence = Json::object(), irq = Json::object();
  auto ranks = Json::array(), irqs = Json::array();
  int zombies = 0;
  for (auto &[key, start] : first.at("cpu").items()) {
    if (!last.at("cpu").contains(key))
      continue;
    std::array<long long, 8> diff;
    for (size_t idx = 0; idx < 8; ++idx)
      diff[idx] = last.at("cpu").at(key).at(idx).get<long long>() -
                  start.at(idx).get<long long>();
    auto total = std::accumulate(diff.begin(), diff.end(), 0LL);
    cpu[key] = {{"busy_percent",
                 total ? 100.0 * (total - diff[3] - diff[4]) / total : 0},
                {"iowait_percent", total ? 100.0 * diff[4] / total : 0}};
  }
  for (auto &[pid, end] : last.at("processes").items()) {
    zombies += end.at("state") == "Z";
    if (!first.at("processes").contains(pid))
      continue;
    auto &start = first.at("processes").at(pid);
    if (start.at("start") == end.at("start"))
      ranks.push_back(
          {{"name", end.at("name")},
           {"state", end.at("state")},
           {"cpu_seconds", double(end.at("ticks").get<long long>() -
                                  start.at("ticks").get<long long>()) /
                               ticks},
           {"context_switches", end.at("switches").get<long long>() -
                                    start.at("switches").get<long long>()}});
  }
  Json npu = nullptr;
  for (auto &[key, start] : first.at("irq").items())
    if (last.at("irq").contains(key)) {
      auto change =
          last.at("irq").at(key).get<long long>() - start.get<long long>();
      irqs.push_back({{"name", key}, {"delta", change}});
      if (key == "vipcore_0")
        npu = change;
    }
  for (auto &item : top(irqs, "delta"))
    irq[item.at("name").get<std::string>()] = item.at("delta");
  for (auto &[core, states] : first.at("idle").items()) {
    residence[core] = Json::object();
    for (auto &[state, start] : states.items()) {
      auto &end = last.at("idle").at(core).at(state);
      auto change = [&](const char *key) {
        return number(end.at(key)) - number(start.at(key));
      };
      residence[core][state] = {{"name", start.at("name")},
                                {"time_us", change("time")},
                                {"entries", change("usage")}};
    }
  }
  return {{"elapsed_seconds", elapsed},
          {"cpu", cpu},
          {"top_cpu", top(ranks, "cpu_seconds")},
          {"top_switches", top(ranks, "context_switches")},
          {"irq", irq},
          {"npu_irq_delta", npu},
          {"idle_residency", residence},
          {"zombie_processes", zombies}};
}
Json summarize(Json first, Json last, Json samples, double elapsed,
               long ticks) {
  auto report = delta(first, last, elapsed, ticks);
  first.erase("processes");
  last.erase("processes");
  report["first"] = std::move(first);
  report["last"] = std::move(last);
  for (auto &[key, unused] : samples.at(0).at("thermal_mC").items()) {
    std::vector<int> vals;
    for (auto &sample : samples)
      vals.push_back(sample.at("thermal_mC").at(key));
    auto final = vals.back();
    std::sort(vals.begin(), vals.end());
    report["temperatures"][key] = {
        {"final_mC", final},
        {"median_mC",
         0.5 * (vals[(vals.size() - 1) / 2] + vals[vals.size() / 2])},
        {"peak_mC", vals.back()}};
  }
  report["samples"] = std::move(samples);
  return report;
}
Json window(const LinuxTree &tree, int seconds) {
  check(seconds >= 10 && seconds <= 600, "seconds must be between 10 and 600");
  auto start = Clock::now(), deadline = start + std::chrono::seconds(seconds);
  auto first = tree.counters(), samples = Json::array();
  for (;;) {
    auto now = Clock::now();
    auto sample = tree.sample();
    sample["seconds"] = std::chrono::duration<double>(now - start).count();
    sample["monotonic"] =
        std::chrono::duration<double>(now.time_since_epoch()).count();
    samples.push_back(std::move(sample));
    if (now >= deadline)
      break;
    std::this_thread::sleep_until(std::min(deadline, now + 5s));
  }
  auto last = tree.counters();
  return summarize(std::move(first), std::move(last), std::move(samples),
                   std::chrono::duration<double>(Clock::now() - start).count(),
                   sysconf(_SC_CLK_TCK));
}
} // namespace ea::probe
