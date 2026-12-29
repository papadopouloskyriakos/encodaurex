#include "monitor.hpp"
#include <sys/utsname.h>

using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
struct GuardOptions {
  Path output;
  std::vector<std::string> worker;
  double start = 62, stop = 68, cooldown = 180, timeout = 20, duration = 0,
         deadline = 0;
  bool benchmark = false, observed = false, demand = false, continuous = false;
  pid_t owner = 0;
  int cap = 0;
  int standby = 0;
};
double numeric(std::string text) {
  size_t used = 0;
  double result = std::stod(text, &used);
  check(used == text.size() && std::isfinite(result),
        "invalid numeric argument");
  return result;
}
GuardOptions options(int argc, char **argv) {
  GuardOptions out;
  std::set<std::string> seen;
  bool explicit_stop = false, validation = false, screen = false,
       sustained = false;
  for (int index = 1; index < argc; ++index) {
    std::string option = argv[index];
    if (option == "--") {
      out.worker.assign(argv + index + 1, argv + argc);
      break;
    }
    check(seen.insert(option).second, "duplicate guard option");
    auto arg = [&]() {
      check(index + 1 < argc, "missing guard option");
      return std::string(argv[++index]);
    };
    if (option == "--output")
      out.output = fs::absolute(arg());
    else if (option == "--profile") {
      auto profile = arg();
      check(profile == "standard" || profile == "a733-benchmark80",
            "unknown guard profile");
      out.benchmark = profile == "a733-benchmark80";
    } else if (option == "--start")
      out.start = numeric(arg());
    else if (option == "--stop") {
      explicit_stop = true;
      out.stop = numeric(arg());
    } else if (option == "--cooldown")
      out.cooldown = numeric(arg());
    else if (option == "--timeout")
      out.timeout = numeric(arg());
    else if (option == "--telemetry")
      out.observed = true;
    else if (option == "--require-dram-demand")
      out.demand = true;
    else if (option == "--max-a76-khz")
      out.cap = integer(arg());
    else if (option == "--lease-pid")
      out.owner = integer(arg());
    else if (option == "--lease-deadline")
      out.deadline = numeric(arg());
    else if (option == "--input-standby")
      out.standby = integer(arg());
    else if (option == "--validation30") {
      validation = true;
      out.duration = 1800;
    } else if (option == "--playback-seconds") {
      out.continuous = true;
      out.duration = numeric(arg());
    } else if (option == "--screen-seconds") {
      screen = true;
      out.duration = integer(arg());
    } else if (option == "--sustained-seconds") {
      sustained = true;
      out.duration = integer(arg());
    } else
      throw std::runtime_error("unknown guard option");
  }
  double maximum = out.benchmark ? 80 : 68;
  if (!explicit_stop)
    out.stop = maximum;
  out.observed |= out.benchmark || out.demand;
  check(!out.output.empty() && !out.worker.empty() && out.start > 0 &&
            out.start <= 62 && out.stop > 62 && out.stop <= maximum &&
            out.cooldown > 0 && out.cooldown <= 600,
        "unbounded guard");
  check(std::size_t(out.continuous + validation + screen + sustained) <= 1,
        "multiple playback modes");
  if (out.cap || seen.contains("--max-a76-khz"))
    check(out.cap > 416000 && out.cap < 2002000 && out.benchmark && out.demand,
          "unreviewed cap");
  if (seen.contains("--lease-pid"))
    check(out.owner > 1 && out.deadline > 0, "invalid lease identity");
  if (screen)
    check(out.cap && out.duration >= 60 && out.duration <= 90,
          "unbounded screen");
  if (sustained)
    check(out.duration >= 600 && out.duration <= 1320,
          "unbounded sustained trial");
  if (validation)
    check(out.cap == 1014000, "invalid validation cap");
  out.continuous |= validation;
  if (seen.contains("--input-standby"))
    check(seen.contains("--playback-seconds") && out.cap == 1014000 &&
              out.standby > 0 && out.standby <= 300,
          "invalid playback input standby");
  if (out.continuous)
    check(out.owner > 1 && out.duration > 0 && out.duration <= 1800,
          "unbounded playback");
  if (out.duration)
    check(out.benchmark && out.demand && out.deadline > 0 &&
              out.timeout > out.duration && out.timeout <= out.duration + 30,
          "invalid lease or teardown margin");
  else
    check(out.timeout > 0 && out.timeout <= 30, "unbounded guard timeout");
  return out;
}
Json irq(const Path &proc) {
  for (auto &line : lines(contents(proc / "interrupts", 4 * 1024 * 1024))) {
    auto fields = words(line);
    if (!fields.empty() && fields.back() == "vipcore_0") {
      int64_t count = 0;
      size_t index = 1;
      for (; index < fields.size() &&
             fields[index].find_first_not_of("0123456789") == std::string::npos;
           ++index)
        count += std::stoll(fields[index]);
      if (index > 1)
        return count;
    }
  }
  return nullptr;
}
Json clocks(const Path &sys) {
  Json out = Json::object();
  for (auto &path : matching(sys / "devices/system/cpu/cpufreq", "policy"))
    out["cpu/" + path.filename().string()] =
        integer(field(path / "scaling_cur_freq"));
  for (auto &path : matching(sys / "class/devfreq", ""))
    out["device/" + path.filename().string()] =
        std::stoll(field(path / "cur_freq"));
  return out;
}
class Worker {
  pid_t child = -1;

public:
  pid_t pid() const { return child; }
  void start(const GuardOptions &options) {
    std::vector<char *> args;
    for (auto &arg : options.worker)
      args.push_back(const_cast<char *>(arg.c_str()));
    args.push_back(nullptr);
    auto parent = getpid();
    child = fork();
    check(child >= 0, "cannot fork guarded worker");
    if (!child) {
      if (setsid() < 0 || prctl(PR_SET_PDEATHSIG, SIGKILL) ||
          getppid() != parent)
        _exit(126);
      for (auto &[name, value] : std::map<std::string, std::string>{
               {"EA_READY_FILE", options.output / "ready"},
               {"EA_GO_FILE", options.output / "go"},
               {"EA_PROGRESS_FILE", options.output / "progress.json"},
               {"EA_STOP_FILE", options.output / "finish"},
               {"OMP_NUM_THREADS", "1"},
               {"OPENBLAS_NUM_THREADS", "1"},
               {"PYTHONDONTWRITEBYTECODE", "1"}})
        if (setenv(name.c_str(), value.c_str(), 1))
          _exit(126);
      Fd output(open((options.output / "stdout.txt").c_str(),
                     O_CREAT | O_EXCL | O_WRONLY, 0600)),
          error(open((options.output / "stderr.txt").c_str(),
                     O_CREAT | O_EXCL | O_WRONLY, 0600)),
          input(open("/dev/null", O_RDONLY));
      if (output.value < 0 || error.value < 0 || input.value < 0 ||
          dup2(output.value, 1) < 0 || dup2(error.value, 2) < 0 ||
          dup2(input.value, 0) < 0)
        _exit(126);
      raise(SIGSTOP);
      execvp(args.front(), args.data());
      _exit(127);
    }
    int status = 0;
    pid_t result;
    do {
      result = waitpid(child, &status, WUNTRACED);
    } while (result < 0 && errno == EINTR);
    if (result == child && !WIFSTOPPED(status))
      child = -1;
    check(result > 0 && WIFSTOPPED(status), "could not hold guarded worker");
  }
  void signal_group(int sig) {
    check(child > 0 && !kill(-child, sig), "guarded worker disappeared");
  }
  std::optional<int> poll() {
    int status = 0;
    pid_t waited;
    do {
      waited = waitpid(child, &status, WNOHANG);
    } while (waited < 0 && errno == EINTR);
    check(waited >= 0, "cannot supervise worker");
    if (!waited)
      return {};
    kill(-child, SIGKILL);
    child = -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : -WTERMSIG(status);
  }
  void reap() {
    if (child > 0) {
      kill(-child, SIGKILL);
      kill(child, SIGKILL);
      while (waitpid(child, nullptr, 0) < 0 && errno == EINTR) {
      }
      child = -1;
    }
  }
  ~Worker() { reap(); }
};
int run(const GuardOptions &opts, const Path &sys, const Path &proc) {
  Path thermal = sys / "class/thermal";
  auto initial = sensors(thermal);
  auto peak = initial;
  Json limits = Json::object(), config = nullptr, baseline = nullptr;
  for (const auto &key : keys(initial))
    limits[key] = opts.stop;
  if (opts.benchmark) {
    struct utsname kernel {};
    check(!uname(&kernel) && std::string(kernel.release) == "6.6.98-8-aw2511" &&
              field(sys / "firmware/devicetree/base/model") ==
                  "Radxa Cubie A7Z",
          "wrong board or kernel");
    config = protections(thermal);
    limits = benchmark_limits(config, opts.stop);
    check_limits(initial, limits);
  }
  if (opts.observed) {
    baseline = telemetry(sys);
    if (opts.cap)
      check_cap(baseline, baseline, opts.cap);
    if (opts.demand)
      check(baseline.at("devices").at("a020000.dmcfreq").at("governor") ==
                "sunxi_actmon",
            "no demand lease");
  }
  check(fs::create_directory(opts.output), "existing output directory");
  double started = monotonic();
  Json owner_identity =
      opts.owner ? Json(process_fields(opts.owner)[19]) : Json(nullptr);
  Json result = {
      {"state", "WAITING"},
      {"start_c", opts.start},
      {"stop_c", opts.stop},
      {"initial", initial},
      {"irq_before", irq(proc)},
      {"clocks_before", clocks(sys)},
      {"origin_monotonic", started},
      {"profile", opts.benchmark ? "a733-benchmark80" : "standard"},
      {"zone_limits_c", limits},
      {"protections_before", config},
      {"telemetry_enabled", opts.observed},
      {"telemetry_before", baseline},
      {"max_a76_khz", opts.cap ? Json(opts.cap) : Json(nullptr)},
      {"lease_pid", opts.owner ? Json(opts.owner) : Json(nullptr)},
      {"lease_start_ticks", owner_identity},
      {"lease_deadline", opts.deadline ? Json(opts.deadline) : Json(nullptr)},
      {"lease_checks", 0},
      {"continuous_measurement", opts.continuous}};
  Worker worker;
  std::ofstream trace(opts.output / "thermal.jsonl");
  check(bool(trace), "cannot open thermal trace");
  double observed = 0, protected_at = 0;
  auto sample = [&](bool active) {
    running();
    auto now = monotonic();
    auto values = sensors(thermal);
    check(keys(values) == keys(initial), "sensor set changed");
    for (const auto &[name, raw] : values.items())
      peak[name] = std::max(raw.get<double>(), peak.at(name).get<double>());
    if (opts.owner) {
      check(process_fields(opts.owner)[19] ==
                    owner_identity.get<std::string>() &&
                now < opts.deadline - 20,
            "lease lifetime lost or teardown margin exhausted");
      result["lease_checks"] = result.at("lease_checks").get<int>() + 1;
    }
    Json record = {
        {"seconds", now - started}, {"monotonic", now}, {"c", values}};
    if (opts.observed && now - observed >= .5) {
      auto obs = telemetry(sys, worker.pid());
      record["telemetry"] = obs;
      observed = now;
      if (opts.demand)
        check(obs.at("devices").at("a020000.dmcfreq").at("governor") ==
                  "sunxi_actmon",
              "DRAM demand lease ended");
      if (opts.cap)
        check_cap(obs, baseline, opts.cap);
    }
    trace << record.dump() << std::endl;
    check(bool(trace), "thermal log failed");
    if (active)
      check_limits(values, limits);
    if (!config.is_null() && now - protected_at >= 2) {
      check(config == protections(thermal),
            "kernel thermal protections changed");
      protected_at = now;
    }
    return values;
  };
  auto cool = [&](bool active) {
    double begin = monotonic();
    Json values;
    int count = 0;
    while (count < 3) {
      values = sample(active);
      count = hottest(values) <= opts.start ? count + 1 : 0;
      check(monotonic() - begin <= opts.cooldown,
            "idle temperature gate not reached");
      if (count < 3)
        std::this_thread::sleep_for(2s);
    }
    return values;
  };
  try {
    result["admitted"] = cool(false);
    result["admitted_monotonic"] = monotonic();
    worker.start(opts);
    double prepare = monotonic();
    while (!fs::exists(opts.output / "ready")) {
      auto values = sample(true);
      check(!worker.poll().has_value(), "worker failed during preparation");
      check(monotonic() - prepare <= 240, "preparation timeout");
      if (hottest(values) < 62.5) {
        worker.signal_group(SIGCONT);
        std::this_thread::sleep_for(50ms);
        worker.signal_group(SIGSTOP);
      }
      std::this_thread::sleep_for(200ms);
    }
    result["setup_wall_seconds"] = monotonic() - prepare;
    result["prepared_monotonic"] = monotonic();
    result["test_start"] = cool(true);
    if (opts.duration)
      check(opts.deadline - monotonic() >= opts.standby + opts.timeout + 30,
            "insufficient bounded lease time");
    result["test_irq_before"] = irq(proc);
    store(opts.output / "go", "go\n");
    worker.signal_group(SIGCONT);
    double begin = monotonic();
    InputStandby standby(begin, opts.standby);
    result["test_start_monotonic"] = begin;
    Progress progress(begin);
    Equilibrium equilibrium;
    bool stopping = false;
    if (opts.duration)
      result["thermal_bins"] = Json::array();
    std::optional<int> code;
    while (!(code = worker.poll()).has_value()) {
      auto values = sample(true);
      if (opts.duration) {
        double now = monotonic();
        auto current = progress.read(opts.output / "progress.json", now);
        if (opts.standby) {
          if (standby.sample(now, current))
            result["input_standby_elapsed_seconds"] = *standby.programme_origin - begin;
        }
        if (current.contains("origin_monotonic") &&
            !current.at("origin_monotonic").is_null()) {
          double elapsed = now - current.at("origin_monotonic").get<double>();
          auto bin = equilibrium.add(elapsed, values);
          if (!bin.is_null()) {
            result["thermal_bins"].push_back(bin);
            std::ofstream output(opts.output / "equilibrium.jsonl",
                                 std::ios::app);
            output << bin.dump() << std::endl;
            check(bool(output), "cannot save equilibrium report");
          }
          std::string reason = elapsed >= opts.duration ? "active ceiling"
                               : !opts.continuous && !bin.is_null() &&
                                       bin.at("equilibrium") == true
                                   ? "equilibrium"
                                   : "";
          if (!stopping && !reason.empty()) {
            store(opts.output / "finish", reason + "\n");
            result["finish_reason"] = reason;
            result["finish_requested_monotonic"] = now;
            stopping = true;
          }
        }
      }
      check(monotonic() - begin <= opts.timeout + opts.standby &&
                (!standby.programme_origin || monotonic() - *standby.programme_origin <= opts.timeout),
            "worker timeout");
      std::this_thread::sleep_for(50ms);
    }
    result["test_wall_seconds"] = monotonic() - begin;
    result["test_end_monotonic"] = monotonic();
    result["returncode"] = *code;
    result["state"] = *code == 0 ? "COMPLETE" : "FAILED";
  } catch (const std::exception &error) {
    result["state"] = "STOPPED";
    result["reason"] = error.what();
    result["stopped_monotonic"] = monotonic();
  }
  worker.reap();
  try {
    auto final = sensors(thermal);
    for (const auto &[key, raw] : final.items())
      peak[key] = std::max(raw.get<double>(), peak.at(key).get<double>());
    result["final"] = final;
    check_limits(final, limits);
    result["telemetry_after"] = opts.observed ? telemetry(sys) : Json(nullptr);
    result["protections_after"] =
        opts.benchmark ? protections(thermal) : Json(nullptr);
    check(result["protections_after"] == config, "final protection drift");
    result["irq_after"] = irq(proc);
    result["clocks_after"] = clocks(sys);
  } catch (const std::exception &error) {
    result["state"] = "STOPPED";
    result["final_telemetry_error"] = error.what();
  }
  result["peak"] = peak;
  result["elapsed_seconds"] = monotonic() - started;
  store(opts.output / "result.json", result.dump(2) + "\n");
  std::cout << result.dump() << '\n';
  return result.at("state") == "COMPLETE" ? 0 : 1;
}
} // namespace
int guard_entry(int argc, char **argv, const Path &sys, const Path &proc) {
  try {
    umask(0077);
    watch_signals();
    if (argc == 2 && std::string(argv[1]) == "--inspect") {
      Path thermal = sys / "class/thermal";
      auto config = protections(thermal);
      auto limits = benchmark_limits(config, 80);
      auto values = sensors(thermal);
      check_limits(values, limits);
      std::cout << Json({{"protections", config},
                         {"zone_limits_c", limits},
                         {"c", values},
                         {"telemetry", telemetry(sys)}})
                       .dump()
                << '\n';
      return 0;
    }
    return run(options(argc, argv), sys, proc);
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
