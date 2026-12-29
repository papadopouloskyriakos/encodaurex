#include "profile_config.hpp"
#include <sched.h>

using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
constexpr int cap = 1014000;
void fresh(Fd &file, const Path &name) {
  file.value =
      open(name.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
  check(file.value >= 0, "cannot create " + name.string());
}
// Keep the sampler and its heartbeat off the storage journal during monitored
// input standby and playback. Publish the verified copy after releasing the lease.
Path prepare_guard_spool(const Path &output) {
  check(fs::space("/dev/shm").available >= 96 * 1024 * 1024,
        "insufficient space for guard trace");
  char pattern[] = "/dev/shm/encodaurex-guard-XXXXXX";
  check(mkdtemp(pattern), "cannot create private guard spool");
  Path spool = Path(pattern) / "guard";
  fs::create_directory_symlink(spool, output / "guard");
  return spool;
}
void archive_guard_spool(const Path &output, const Path &spool) {
  check(fs::read_symlink(output / "guard") == spool, "guard spool changed");
  if (fs::exists(spool)) {
    auto saved = output / "guard.saved";
    check(fs::create_directory(saved), "guard archive already exists");
    for (const auto &entry : fs::directory_iterator(spool)) {
      check(fs::is_regular_file(entry.symlink_status()), "unexpected guard entry");
      auto copy = saved / entry.path().filename();
      fs::copy_file(entry.path(), copy);
      Fd file(open(copy.c_str(), O_RDONLY | O_CLOEXEC));
      check(file.value >= 0 && !fsync(file.value) &&
                file_hash(copy) == file_hash(entry.path()), "guard archive verification failed");
    }
    Fd directory(open(saved.c_str(), O_DIRECTORY | O_RDONLY));
    check(directory.value >= 0 && !fsync(directory.value), "guard archive sync failed");
    fs::create_directory_symlink(saved.filename(), output / "guard.next");
    fs::rename(output / "guard.next", output / "guard");
    Fd parent(open(output.c_str(), O_DIRECTORY | O_RDONLY));
    check(parent.value >= 0 && !fsync(parent.value), "guard archive publication failed");
    fs::remove_all(spool);
  } else {
    fs::remove(output / "guard");
  }
  fs::remove(spool.parent_path());
}
Json read_json(const Path &path) {
  return Json::parse(contents(path, 16 * 1024 * 1024));
}
void ceiling(Json &observations, bool cancel) {
  Path cpu = "/sys/devices/system/cpu/cpufreq/policy6";
  auto start = monotonic();
  for (;;) {
    if (cancel)
      running();
    int actual = integer(field(cpu / "scaling_max_freq"));
    int original = integer(field(cpu / "cpuinfo_max_freq"));
    observations.push_back({monotonic() - start, actual});
    check(original == 2002000, "unreviewed A76 ceiling");
    if (actual == original)
      return;
    check(monotonic() - start < 180, "unrestricted CPU ceiling not observed");
    std::this_thread::sleep_for(2s);
  }
}
Json record(int source, Clock::time_point deadline, bool cancel) {
  std::string text;
  for (;;) {
    check(readable(source, deadline, cancel), "lease receipt timed out");
    char next;
    auto size = read(source, &next, 1);
    if (size < 0 && errno == EINTR)
      continue;
    check(size == 1 && text.size() < 16384, "missing or invalid lease receipt");
    if (next == '\n')
      return Json::parse(text);
    text += next;
  }
}
void trusted_helper(const Path &exe) {
  check(fs::canonical(exe) == exe && fs::is_regular_file(exe),
        "expected installed privileged lease executable");
  for (Path path = exe;; path = path.parent_path()) {
    struct stat info {};
    check(!lstat(path.c_str(), &info) && info.st_uid == 0 &&
              !(info.st_mode & 0022),
          "lease helper path is not root-controlled");
    if (path == path.root_path())
      break;
  }
}
int run(const Json &config, const Path &output, const Path &prefix) {
  check(geteuid() != 0, "controller must not run as root");
  auto parent = getppid();
  check(!prctl(PR_SET_PDEATHSIG, SIGTERM) && getppid() == parent,
        "parent lifetime binding failed");
  Path thermal = "/sys/class/thermal",
       lease_exe = "/usr/local/libexec/encodaurex-frequency-lease";
  trusted_helper(lease_exe);
  auto before = protections(thermal);
  benchmark_limits(before, 80);
  cpu_set_t mask;
  CPU_ZERO(&mask);
  check(!sched_getaffinity(0, sizeof(mask), &mask) && CPU_COUNT(&mask) == 8,
        "unrestricted controller required");
  for (int index = 0; index < 8; ++index)
    check(CPU_ISSET(index, &mask), "wrong CPU mask");
  auto player = prefix / "bin/encodaurex-play",
       guard_exe = prefix / "libexec/encodaurex-npu-guard";
  check(access(player.c_str(), X_OK) == 0 &&
            access(guard_exe.c_str(), X_OK) == 0,
        "release is missing player or guard");
  check(fs::create_directory(output), "output already exists");
  store(output / "native.json", config.dump() + "\n");
  auto mode = config.at("mode").get<std::string>();
  int seconds = config.at("seconds");
  int standby = config.value("input_standby_seconds", 0);
  bool buffered = config.value("buffered", false);
  Json result = {{"profile", "a733-1014"},
                 {"mode", mode},
                 {"engine", "native"},
                 {"cap_khz", cap},
                 {"controller_mask", {0, 1, 2, 3, 4, 5, 6, 7}},
                 {"protections_before", before},
                 {"state", "PREPARING"},
                 {"started_monotonic", monotonic()},
                 {"startup_reserve_seconds", buffered ? 1.98 : .99},
                 {"queue_capacity", buffered ? 3 : 2},
                 {"lease_seconds", 2700},
                 {"input_standby_seconds", standby},
                 {"lease", Json::array()},
                 {"rollback_verified", false},
                 {"cleanup_errors", Json::array()}};
  Fd commands, control, observations, replies, errors, guardout, guarderr;
  pair(commands, control);
  pair(observations, replies);
  fresh(errors, output / "lease-stderr.txt");
  std::unique_ptr<Child> lease, guard;
  double deadline = 0;
  Path guard_path = output / "guard";
  try {
    ceiling(result["original_max_observations"], true);
    lease = std::make_unique<Child>(
        std::vector<std::string>{"/usr/bin/sudo", "-n", lease_exe, "--cap-khz",
                                 "1014000", "--seconds", "2700", "--profile",
                                 "playback30"},
        replies.value, commands.value, errors.value);
    replies.reset();
    commands.reset();
    auto until = Clock::now() + 15s;
    auto &receipts = result.at("lease");
    for (int index = 0; index < 3; ++index)
      receipts.push_back(record(observations.value, until, true));
    check(receipts[0].at("armed") == true &&
              receipts[1].at("cap_requested_khz") == cap &&
              receipts[1].at("readback") == "sunxi_actmon",
          "lease was not applied");
    int owner = receipts[2].at("owner_pid");
    deadline = receipts[2].at("deadline_monotonic");
    check(owner > 1 && deadline > monotonic() && deadline <= monotonic() + 2700,
          "invalid lease receipt");
    if (standby)
      guard_path = prepare_guard_spool(output);
    std::vector<std::string> args = {
        guard_exe,          "--profile",
        "a733-benchmark80", "--require-dram-demand",
        "--max-a76-khz",    "1014000",
        "--start",          "59",
        "--cooldown",       "300",
        "--timeout",        std::to_string(seconds + 30),
        "--lease-pid",      std::to_string(owner),
        "--lease-deadline", std::to_string(deadline),
        "--output",         guard_path};
    if (mode == "validation30")
      args.push_back("--validation30");
    else
      args.insert(args.end(), {"--playback-seconds", std::to_string(seconds)});
    if (standby)
      args.insert(args.end(), {"--input-standby", std::to_string(standby)});
    args.insert(args.end(),
                {"--", player, output / "native.json", output / "evidence"});
    fresh(guardout, output / "guard-stdout.jsonl");
    fresh(guarderr, output / "guard-stderr.txt");
    guard = std::make_unique<Child>(args, guardout.value, -1, guarderr.value);
    double next_report = 0;
    int status = -1;
    while ((status = guard->poll()) < 0) {
      running();
      check(lease->poll() < 0 && monotonic() < deadline - 20,
            "lease lifetime ended or teardown margin exhausted");
      if (monotonic() >= next_report) {
        next_report = monotonic() + 30;
        auto path = output / "guard/progress.json";
        auto values = sensors(thermal);
        Json milli;
        for (const auto &[key, value] : values.items())
          milli[key.substr(0, key.find('/'))] =
              std::llround(value.get<double>() * 1000);
        std::cout << Json({{"progress", true},
                           {"monotonic", monotonic()},
                           {"worker", fs::exists(path) ? read_json(path)
                                                       : Json::object()},
                           {"thermal_mC", milli}})
                         .dump()
                  << std::endl;
      }
      std::this_thread::sleep_for(200ms);
    }
    auto receipt = read_json(output / "guard/result.json");
    result["guard_state"] = receipt.at("state");
    result["reason"] = receipt.value("reason", Json(nullptr));
    result["guard_returncode"] = status;
    check((status == 0) == (receipt.at("state") == "COMPLETE"),
          "guard status mismatch");
    result["thermal_equilibrium"] =
        receipt.contains("thermal_bins") &&
        !receipt.at("thermal_bins").empty() &&
        receipt.at("thermal_bins").back().at("equilibrium") == true;
    result["state"] =
        verdict(receipt, read_json(output / "evidence/summary.json"));
  } catch (const std::exception &error) {
    result["state"] = "FAILED";
    result["error"] = error.what();
  }
  if (guard && guard->pid() > 0) {
    kill(guard->pid(), SIGTERM);
    auto until = Clock::now() + 10s;
    while (guard->poll() < 0 && Clock::now() < until)
      std::this_thread::sleep_for(50ms);
  }
  guard.reset();
  if (lease) {
    try {
      if (deadline > 0 && lease->pid() > 0) {
        int count = 0;
        auto until = std::min(monotonic() + 300, deadline - 30);
        while (count < 3 && monotonic() < until) {
          auto maximum = hottest(sensors(thermal));
          result["passive_cooldown"].push_back(
              {monotonic(), std::llround(maximum * 1000)});
          count = maximum <= 59 ? count + 1 : 0;
          if (count < 3)
            std::this_thread::sleep_for(2s);
        }
      }
    } catch (const std::exception &error) {
      result["cleanup_errors"].push_back(error.what());
    }
    control.reset();
    commands.reset();
    replies.reset();
    try {
      auto until = Clock::now() + 12s;
      Json last;
      do {
        last = record(observations.value, until, false);
        result["lease"].push_back(last);
      } while (!last.contains("rollback"));
      check(last.at("rollback") == true && lease->pid() > 0,
            "lease rollback unverified");
      lease->finish(until, false);
      result["rollback_verified"] = true;
    } catch (const std::exception &error) {
      result["cleanup_errors"].push_back(error.what());
    }
    lease.reset();
  }
  try {
    result["protections_after"] = protections(thermal);
    result["protections_unchanged"] = result["protections_after"] == before;
    check(result["protections_unchanged"].get<bool>(), "protection drift");
  } catch (const std::exception &error) {
    result["cleanup_errors"].push_back(error.what());
  }
  try {
    ceiling(result["final_max_observations"], false);
    result["original_max_readback_verified"] = true;
  } catch (const std::exception &error) {
    result["original_max_readback_verified"] = false;
    result["cleanup_errors"].push_back(error.what());
  }
  try {
    result["dram_restored"] =
        field("/sys/class/devfreq/a020000.dmcfreq/governor") == "performance";
    check(result["dram_restored"].get<bool>(), "DRAM baseline not restored");
  } catch (const std::exception &error) {
    result["cleanup_errors"].push_back(error.what());
  }
  if (!result.at("cleanup_errors").empty()) {
    result["playback_state"] = result.at("state");
    result["state"] = "FAILED";
  }
  if (guard_path != output / "guard") {
    try {
      archive_guard_spool(output, guard_path);
      result["guard_spool_archived"] = true;
    } catch (const std::exception &error) {
      result["guard_spool"] = guard_path;
      result["cleanup_errors"].push_back(error.what());
      result["state"] = "FAILED";
    }
  }
  result["end_monotonic"] = monotonic();
  store(output / "profile.json", result.dump(2) + "\n");
  std::cout << Json({{"profile_result", result}}).dump() << std::endl;
  return result.at("state") == "COMPLETE" ? 0 : 2;
}
} // namespace
int main(int argc, char **argv) {
  try {
    umask(0077);
    watch_signals();
    check(
        argc == 4 || argc == 5,
        "usage: encodaurex-profile CONFIG --output NEW_DIRECTORY [--dry-run]");
    Path config_path = fs::canonical(argv[1]), output;
    bool dry = false;
    for (int index = 2; index < argc; ++index) {
      std::string key = argv[index];
      if (key == "--dry-run" && !dry)
        dry = true;
      else if (key == "--output" && output.empty() && index + 1 < argc)
        output = fs::absolute(argv[++index]);
      else
        throw std::runtime_error("invalid profile arguments");
    }
    check(!output.empty() && !fs::exists(output), "expected new output path");
    auto config = read_profile(config_path);
    auto prefix = fs::canonical("/proc/self/exe").parent_path().parent_path();
    if (!dry)
      return run(config, output, prefix);
    bool buffered = config.value("buffered", false);
    std::cout << Json({{"dry_run", true},
                       {"board_contact", false},
                       {"mode", config.at("mode")},
                       {"cap_khz", cap},
                       {"seconds", config.at("seconds")},
                       {"input_standby_seconds", config.value("input_standby_seconds", 0)},
                       {"lease_seconds", 2700},
                       {"startup_reserve_seconds", buffered ? 1.98 : .99},
                       {"queue_capacity", buffered ? 3 : 2},
                       {"worker_command",
                        {(prefix / "bin/encodaurex-play").string(),
                         (output / "native.json").string(),
                         (output / "evidence").string()}}})
                     .dump()
              << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
