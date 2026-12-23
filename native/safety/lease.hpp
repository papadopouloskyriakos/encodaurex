#pragma once
#include "system.hpp"
#include <nlohmann/json.hpp>
#include <optional>
#include <set>

namespace ea::safety {
using Json = nlohmann::json;
inline double monotonic() {
  return std::chrono::duration<double>(Clock::now().time_since_epoch()).count();
}
struct ClockLease {
  Path governor, maximum;
  int minimum = 0, original = 0, cap = 0;
  void verify() const {
    check(trim(contents(governor)) == "performance",
          "DRAM governor not restored");
    if (cap) {
      int actual = integer(trim(contents(maximum)));
      check(minimum <= actual && actual <= original,
            "restored maximum outside allowed range");
    }
  }
  Json apply() const {
    check(trim(contents(governor)) == "performance", "DRAM baseline changed");
    Json record = Json::object();
    if (cap) {
      check(integer(trim(contents(maximum))) == original,
            "A76 baseline changed");
      store(maximum, std::to_string(cap) + "\n", false);
      auto start = Clock::now();
      int stable = 0, actual = 0;
      auto readings = Json::array();
      while (stable < 2) {
        actual = integer(trim(contents(maximum)));
        readings.push_back(actual);
        stable = (actual >= minimum && actual <= cap) ? stable + 1 : 0;
        check(Clock::now() - start < 2s, "A76 cap did not settle");
        if (stable < 2)
          std::this_thread::sleep_for(50ms);
      }
      record = {{"cap_requested_khz", cap},
                {"cap_effective_khz", actual},
                {"original_requested_max_khz", original},
                {"cap_readbacks_khz", readings},
                {"cap_settle_seconds",
                 std::chrono::duration<double>(Clock::now() - start).count()}};
    }
    store(governor, "sunxi_actmon\n", false);
    check(trim(contents(governor)) == "sunxi_actmon",
          "demand governor was not applied");
    record["applied"] = record["readback"] = "sunxi_actmon";
    return record;
  }
  Json restore() const {
    std::exception_ptr failure;
    if (cap) {
      try {
        store(maximum, std::to_string(original) + "\n", false);
      } catch (...) {
        failure = std::current_exception();
      }
    }
    store(governor, "performance\n", false);
    if (failure)
      std::rethrow_exception(failure);
    verify();
    Json result = {{"original", "performance"}, {"readback", "performance"}};
    if (cap) {
      result["requested_max_restored_khz"] = original;
      result["effective_max_readback_khz"] = integer(trim(contents(maximum)));
    }
    return result;
  }
};
inline std::vector<std::string> words(std::string text) {
  std::istringstream stream(text);
  return {std::istream_iterator<std::string>(stream),
          std::istream_iterator<std::string>()};
}
inline ClockLease lease_profile(const Path &sys, int cap) {
  auto dram = sys / "class/devfreq/a020000.dmcfreq";
  check(trim(contents(sys / "firmware/devicetree/base/model")) ==
                "Radxa Cubie A7Z" &&
            std::filesystem::canonical(dram / "device/driver").filename() ==
                "sunxi-dmcfreq",
        "unexpected DRAM platform");
  auto compatible = contents(dram / "device/of_node/compatible");
  std::replace(compatible.begin(), compatible.end(), '\0', ' ');
  auto kinds = words(compatible);
  check(std::find(kinds.begin(), kinds.end(), "allwinner,sun60iw2-dmc") !=
            kinds.end(),
        "wrong DRAM interface");
  auto governors = words(contents(dram / "available_governors"));
  check(std::find(governors.begin(), governors.end(), "sunxi_actmon") !=
                governors.end() &&
            trim(contents(dram / "governor")) == "performance",
        "unexpected DRAM baseline");
  ClockLease lease{dram / "governor", {}};
  if (cap) {
    auto cpu = sys / "devices/system/cpu/cpufreq/policy6";
    auto read = [&](auto name) { return trim(contents(cpu / name)); };
    check(read("affected_cpus") == "6 7" && read("related_cpus") == "6 7" &&
              read("scaling_driver") == "cpufreq-dt" &&
              read("scaling_governor") == "ondemand",
          "unexpected A76 policy");
    std::set<int> frequencies;
    for (auto &value : words(read("scaling_available_frequencies")))
      frequencies.insert(integer(value));
    lease.maximum = cpu / "scaling_max_freq";
    lease.cap = cap;
    lease.original = integer(read("scaling_max_freq"));
    lease.minimum = integer(read("scaling_min_freq"));
    check(!frequencies.empty() && frequencies.contains(cap) &&
              lease.original == integer(read("cpuinfo_max_freq")) &&
              *frequencies.rbegin() == lease.original && lease.minimum < cap &&
              cap < lease.original,
          "unsupported cap or uncapped baseline missing");
  }
  return lease;
}
inline bool readable(int fd, Clock::time_point until, bool cancel = false) {
  for (;;) {
    if (cancel)
      running();
    auto left = until - Clock::now();
    if (left <= Clock::duration::zero())
      return false;
    pollfd input{fd, POLLIN, 0};
    auto result = poll(
        &input, 1,
        std::min<int64_t>(
            100, std::chrono::ceil<std::chrono::milliseconds>(left).count()));
    if (result < 0 && errno == EINTR)
      continue;
    check(result >= 0 && !(input.revents & POLLNVAL), "poll failure");
    if (result)
      return true;
  }
}
inline int run_lease(const ClockLease &lease,
                     std::chrono::milliseconds duration) {
  Fd control, owner, records, reply;
  pair(control, owner);
  pair(records, reply);
  auto deadline = Clock::now() + duration;
  auto pid = fork();
  check(pid >= 0, "cannot fork rollback guardian");
  if (!pid) {
    owner.reset();
    records.reset();
    signal(SIGPIPE, SIG_IGN);
    for (int sig : {SIGHUP, SIGINT, SIGTERM})
      signal(sig, SIG_IGN);
    if (setsid() < 0)
      _exit(1);
    bool success = false;
    std::string reason = "owner closed lease", error;
    try {
      emit(reply.value,
           Json({{"armed", true},
                 {"original", "performance"},
                 {"seconds", std::chrono::duration<double>(duration).count()}})
                   .dump() +
               "\n");
      if (!readable(control.value, Clock::now() + 1ms)) {
        auto applied = lease.apply();
        emit(reply.value, applied.dump() + "\n");
        reply.reset();
        if (!readable(control.value, deadline))
          reason = "lease timeout";
      }
      success = true;
    } catch (const std::exception &ex) {
      error = ex.what();
    }
    reply.reset();
    Json report;
    try {
      report = lease.restore();
      report["rollback"] = true;
    } catch (const std::exception &ex) {
      report["rollback"] = false;
      error = ex.what();
      success = false;
    }
    report["error"] = error.empty() ? Json(nullptr) : Json(error);
    report["reason"] = reason;
    try {
      emit(STDOUT_FILENO, report.dump() + "\n");
    } catch (...) {
    }
    _exit(success ? 0 : 1);
  }
  control.reset();
  reply.reset();
  std::exception_ptr failure;
  try {
    std::string data;
    int count = 0;
    auto until = std::min(deadline, Clock::now() + 5s);
    while (count < 2) {
      check(readable(records.value, until, true),
            "rollback guardian startup timed out");
      char next;
      auto got = read(records.value, &next, 1);
      if (got < 0 && errno == EINTR)
        continue;
      check(got == 1 && data.size() < 4096,
            "rollback guardian did not apply lease");
      data += next;
      if (next == '\n') {
        emit(STDOUT_FILENO, data);
        data.clear();
        ++count;
      }
    }
    if (lease.cap)
      emit(STDOUT_FILENO,
           Json({{"deadline_monotonic",
                  std::chrono::duration<double>(deadline.time_since_epoch())
                      .count()},
                 {"owner_pid", getpid()}})
                   .dump() +
               "\n");
    readable(STDIN_FILENO, deadline, true);
  } catch (...) {
    failure = std::current_exception();
  }
  owner.reset();
  int status = 0;
  pid_t waited;
  do {
    waited = waitpid(pid, &status, 0);
  } while (waited < 0 && errno == EINTR);
  check(waited == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0,
        "rollback guardian failed");
  lease.verify();
  if (failure)
    std::rethrow_exception(failure);
  return 0;
}
} // namespace ea::safety
