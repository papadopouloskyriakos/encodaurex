#include "benchmark.hpp"
#include "monitor.hpp"
#include <sys/socket.h>
namespace ea::benchmark {
using namespace safety;
namespace fs = std::filesystem;
Json measure(Engine &, const Json &, const Path &, bool);
namespace {
double elapsed(Clock::time_point start) {
  return std::chrono::duration<double>(Clock::now() - start).count();
}
double decimal(const std::string &text) {
  size_t used;
  auto val = std::stod(text, &used);
  check(used == text.size() && std::isfinite(val), "invalid temperature limit");
  return val;
}
void validate_names(const Json &trials) {
  check(trials.is_array() && trials.size() >= 1 && trials.size() <= 8,
        "expected one to eight trials");
  std::set<std::string> names;
  for (const auto &trial : trials) {
    auto name = trial.at("name").get<std::string>(),
         mode = trial.at("mode").get<std::string>();
    check(!name.empty() && name.size() <= 64 &&
              name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO"
                                     "PQRSTUVWXYZ0123456789-_") ==
                  std::string::npos &&
              names.insert(name).second,
          "invalid or repeated trial name");
    check(!trial.at("input").get<std::string>().empty(), "missing trial input");
    check(mode == "paced" || mode == "unpaced" || mode == "concurrent" ||
              mode == "warm" || mode == "cold",
          "unknown benchmark mode");
    if (mode == "concurrent") {
      auto hash = trial.at("ecdc_sha256").get<std::string>();
      check(hash.size() == 64 &&
                hash.find_first_not_of("0123456789abcdef") ==
                    std::string::npos &&
                names.insert(name + "-second").second,
            "invalid concurrent trial");
    }
  }
}
void worker(int fd, int errors, const Options &opts, const Factory &factory,
            const Path &staging) {
  check(dup2(errors, STDERR_FILENO) >= 0 && dup2(errors, STDOUT_FILENO) >= 0,
        "cannot redirect worker logs");
  for (auto name :
       {"OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"})
    check(!setenv(name, "1", 1), "cannot bound numerical libraries");
  auto start = Clock::now();
  auto cpu = std::clock();
  auto engine = factory(opts);
  Json ready = {
      {"state", "READY"},
      {"setup_seconds", elapsed(start)},
      {"cold_wall_seconds", elapsed(start)},
      {"cold_cpu_seconds", double(std::clock() - cpu) / CLOCKS_PER_SEC},
      {"settings", engine->settings}};
  store(staging / "message", ready.dump());
  emit(fd, "R");
  for (;;) {
    char op;
    check(read(fd, &op, 1) == 1, "lost benchmark parent");
    if (op == 'Q')
      return;
    check(op >= '0' && size_t(op - '0') < opts.trials.size(),
          "invalid benchmark command");
    auto result =
        measure(*engine, opts.trials.at(op - '0'), staging, opts.codec);
    store(staging / "message", result.dump());
    emit(fd, "D");
  }
}
struct Process {
  Fd channel;
  pid_t pid = -1;
  Process(const Options &opts, const Factory &factory, const Path &stage,
          int errors) {
    int pair[2];
    check(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair),
          "worker socket failed");
    channel.value = pair[0];
    Fd remote(pair[1]);
    auto owner = getpid();
    pid = fork();
    check(pid >= 0, "cannot start benchmark worker");
    if (!pid) {
      channel.reset();
      if (setsid() < 0 || prctl(PR_SET_PDEATHSIG, SIGKILL) ||
          getppid() != owner)
        _exit(126);
      raise(SIGSTOP);
      try {
        worker(remote.value, errors, opts, factory, stage);
        _exit(0);
      } catch (const std::exception &error) {
        dprintf(errors, "%s\n", error.what());
        _exit(1);
      }
    }
    int status;
    pid_t waited;
    do {
      waited = waitpid(pid, &status, WUNTRACED);
    } while (waited < 0 && errno == EINTR);
    if (waited != pid || !WIFSTOPPED(status)) {
      if (waited != pid) {
        kill(pid, SIGKILL);
        while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {
        }
      }
      pid = -1;
      throw Error("worker did not enter safe preparation");
    }
  }
  Process(const Process &) = delete;
  void signal(int sig) { check(!kill(-pid, sig), "lost worker group"); }
  bool received(char expected) {
    char value;
    auto count = recv(channel.value, &value, 1, MSG_DONTWAIT);
    if (count < 0 &&
        (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
      return false;
    check(count == 1 && value == expected,
          "worker exited or sent an invalid result");
    return true;
  }
  void finish(const std::function<double()> &guard) {
    emit(channel.value, "Q");
    signal(SIGCONT);
    auto start = Clock::now();
    for (;;) {
      guard();
      int status;
      auto done = waitpid(pid, &status, WNOHANG);
      if (done == pid) {
        pid = -1;
        check(WIFEXITED(status) && WEXITSTATUS(status) == 0,
              "benchmark worker failed");
        return;
      }
      check(done == 0 || errno == EINTR, "lost worker");
      check(elapsed(start) < 10, "worker exit timeout");
      std::this_thread::sleep_for(10ms);
    }
  }
  ~Process() {
    if (pid > 0) {
      kill(-pid, SIGKILL);
      while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {
      }
    }
  }
};
struct Stage {
  Path path;
  explicit Stage(const Path &dir) : path(dir / ".worker") {
    check(!mkdir(path.c_str(), 0700), "cannot create private worker directory");
  }
  ~Stage() {
    std::error_code error;
    fs::remove_all(path, error);
  }
};
void publish(const Path &stage, const Path &out, const std::string &name) {
  auto path = stage / name;
  check(!link(path.c_str(), (out / name).c_str()),
        "cannot publish benchmark evidence");
  fs::remove(path);
}
} // namespace
Options arguments(int argc, char **argv, bool codec) {
  Options opts;
  opts.codec = codec;
  opts.start = codec ? 65 : 62;
  Path plan;
  std::vector<std::string> inputs;
  std::set<std::string> seen;
  for (int index = 1; index < argc; ++index) {
    std::string arg = argv[index];
    if (!arg.starts_with("--")) {
      check(codec, "unexpected positional argument");
      inputs.push_back(arg);
      continue;
    }
    check(seen.insert(arg).second, "duplicate argument");
    if (arg == "--paced" && codec) {
      opts.paced = true;
      continue;
    }
    if (arg == "--a76" && !codec) {
      opts.a76 = true;
      continue;
    }
    check(++index < argc, "missing argument value");
    std::string val = argv[index];
    if (arg == "--start")
      opts.start = decimal(val);
    else if (arg == "--stop")
      opts.stop = decimal(val);
    else if (arg == "--output")
      opts.output = val;
    else if (arg == (codec ? "--weights" : "--model"))
      opts.model = val;
    else if (!codec && arg == "--plan")
      plan = val;
    else if (!codec && arg == "--threads")
      opts.threads = integer(val);
    else
      throw Error("unknown benchmark option");
  }
  check(!opts.model.empty() && !opts.output.empty(),
        "model and fresh output directory required");
  check(opts.start > 0 && opts.start < opts.stop && opts.stop <= 70 &&
            (codec || (opts.start <= 63 && opts.stop > 63)),
        "invalid thermal limits");
  check((opts.threads == 1 || opts.threads == 2) &&
            (!opts.a76 || opts.threads == 1),
        "invalid CPU thread or affinity settings");
  if (codec) {
    for (auto &input : inputs) {
      auto index = opts.trials.size();
      opts.trials.push_back({{"trial", index},
                             {"name", "decoded-" + std::to_string(index)},
                             {"mode", opts.paced ? "warm" : "cold"},
                             {"input", input}});
    }
  } else {
    check(!plan.empty(), "plan required");
    opts.trials = Json::parse(contents(plan, 65536));
  }
  validate_names(opts.trials);
  return opts;
}
int guarded(const Options &opts, const Factory &factory,
            const std::function<double()> &sensor) {
  watch_signals();
  double peak = 0;
  auto guard = [&] {
    running();
    double temp = sensor();
    check(std::isfinite(temp) && temp > 0 && temp < 120,
          "reliable thermal readings unavailable");
    peak = std::max(peak, temp);
    check(temp < opts.stop, "thermal limit reached");
    return temp;
  };
  guard();
  check(!mkdir(opts.output.c_str(), 0700), "expected new output directory");
  Stage stage(opts.output);
  Fd errors(open((opts.output / "worker-errors.txt").c_str(),
                 O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600));
  check(errors.value >= 0, "cannot create private error log");
  Json result = {{"state", "PREPARING"},
                 {"thermal_stop_c", opts.stop},
                 {"start_limit_c", opts.start},
                 {"trials", Json::array()}};
  bool cold = opts.codec && !opts.paced;
  auto persist = [&] {
    store(stage.path / "report", result.dump(2) + "\n");
    fs::rename(stage.path / "report", opts.output / "results.json");
  };
  auto cool = [&] {
    auto begin = Clock::now();
    while (guard() >
           (opts.codec && !cold ? std::min(61., opts.start) : opts.start)) {
      check(elapsed(begin) < (opts.codec ? 180 : 150), "cooldown timeout");
      std::this_thread::sleep_for(250ms);
    }
  };
  auto message = [&] { return Json::parse(contents(stage.path / "message")); };
  try {
    std::unique_ptr<Process> process;
    for (size_t index = 0; index < opts.trials.size(); ++index) {
      auto &trial = opts.trials[index];
      auto name = trial.at("name").get<std::string>();
      auto process_start = Clock::now();
      double cold_start = 0, cold_wait = 0;
      if (!process) {
        if (cold) {
          cool();
          cold_wait = elapsed(process_start);
        }
        peak = guard();
        cold_start = peak;
        process_start = Clock::now();
        process =
            std::make_unique<Process>(opts, factory, stage.path, errors.value);
        auto begin = Clock::now();
        if (cold)
          process->signal(SIGCONT);
        for (;;) {
          double current = guard();
          check(elapsed(begin) < (cold         ? 90
                                  : opts.codec ? 300
                                               : 240),
                "model preparation timeout");
          if (!cold && current < (opts.codec ? 63. : opts.start)) {
            process->signal(SIGCONT);
            std::this_thread::sleep_for(opts.codec ? 100ms : 50ms);
            process->signal(SIGSTOP);
            guard();
          }
          if (process->received('R'))
            break;
          std::this_thread::sleep_for(cold ? 50ms : opts.codec ? 400ms : 200ms);
        }
        auto ready = message();
        check(ready.at("state") == "READY", "wrong worker readiness");
        ready["peak_c"] = peak;
        ready["total_seconds"] = ready["wall_seconds"] = elapsed(begin);
        result["preparation"] = ready;
        std::cout << ready.dump() << std::endl;
      }
      auto cooling = Clock::now();
      if (!cold)
        cool();
      double starting = cold ? cold_start : (peak = guard());
      guard();
      result["active_trial"] = {
          {"name", name},
          {"mode", trial.at("mode")},
          {"starting_c", starting},
          {"cooldown_seconds", cold ? cold_wait : elapsed(cooling)}};
      result["state"] = "RUNNING";
      persist();
      emit(process->channel.value, std::string(1, char('0' + index)));
      process->signal(SIGCONT);
      auto begin = Clock::now();
      for (;;) {
        guard();
        check(elapsed(cold ? process_start : begin) < (cold         ? 90
                                                       : opts.codec ? 30
                                                                    : 25),
              "trial timeout");
        if (process->received('D'))
          break;
        std::this_thread::sleep_for(50ms);
      }
      process->signal(SIGSTOP);
      auto report = message();
      check(report.at("name") == name &&
                report.at("state") == (opts.codec ? "DECODED" : "DONE"),
            "mismatched trial report");
      report["starting_c"] = starting;
      report["final_c"] = guard();
      report["peak_c"] = peak;
      report["cooldown_seconds"] =
          result.at("active_trial").at("cooldown_seconds");
      if (cold || index + 1 == opts.trials.size()) {
        process->finish(guard);
        process.reset();
      }
      publish(stage.path, opts.output, name + ".wav");
      if (!opts.codec)
        publish(stage.path, opts.output, name + "-segments.jsonl");
      if (trial.at("mode") == "concurrent") {
        publish(stage.path, opts.output, name + ".ecdc");
        publish(stage.path, opts.output, name + "-second.ecdc");
      }
      if (cold) {
        report["returncode"] = 0;
        report["process_seconds"] = elapsed(process_start);
      }
      result["trials"].push_back(report);
      result.erase("active_trial");
      persist();
      std::cout << report.dump() << std::endl;
    }
    result["final_c"] = guard();
    result["state"] = "COMPLETE";
  } catch (const std::exception &error) {
    result["state"] = "STOPPED";
    result["reason"] = error.what();
    result["peak_c"] = peak;
    if (result.contains("active_trial") && !opts.codec) {
      auto trace = result.at("active_trial").at("name").get<std::string>() +
                   "-segments.jsonl";
      if (fs::exists(stage.path / trace))
        publish(stage.path, opts.output, trace);
    }
    try {
      result["final_c"] = sensor();
    } catch (...) {
      result["final_c"] = nullptr;
    }
    std::cerr << error.what() << '\n';
  }
  persist();
  return result["state"] == "COMPLETE" ? 0 : 1;
}
int run(int argc, char **argv, bool codec, const Factory &factory) {
  try {
    auto opts = arguments(argc, argv, codec);
    std::set<Path> expected;
    Path root = "/sys/class/thermal";
    bool board = fs::exists("/proc/device-tree/model");
    if (board)
      check(field("/proc/device-tree/model") == "Radxa Cubie A7Z",
            "unsupported board");
    return guarded(opts, factory, [&] {
      if (board) {
        auto readings = sensors(root);
        std::set<std::string> types;
        for (auto &item : readings.items())
          types.insert(item.key().substr(item.key().find('/') + 1));
        check(types == zones, "Cubie thermal sensor identities changed");
        return hottest(readings);
      }
      auto paths = matching(root, "thermal_zone");
      std::set<Path> seen(paths.begin(), paths.end());
      check(!seen.empty() && (expected.empty() || seen == expected),
            "thermal sensor set missing or changed");
      expected = seen;
      double peak = 0;
      for (auto &path : paths) {
        double temp = integer(field(path / "temp")) * .001;
        check(temp > 0 && temp < 120, "invalid thermal sensor");
        peak = std::max(peak, temp);
      }
      return peak;
    });
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
} // namespace ea::benchmark
