#pragma once
#include "system.hpp"
#include <regex>
#include <sys/utsname.h>

namespace ea::safety {
struct Bench {
  Path guard, card, model, driver, boot, uuid, amixer, systemctl, binary;
  std::string kernel;
  std::chrono::milliseconds watchdog{48000}, ready_wait{3000};
};
inline const std::array<std::pair<std::string, std::string>, 6> controls{
    {{"Headphone Playback Volume", "0,0"},
     {"Left Output Mixer PCM Playback Switch", "off"},
     {"Right Output Mixer PCM Playback Switch", "off"},
     {"Left Input Boost Mixer LINPUT3 Volume", "0"},
     {"Right Input Boost Mixer RINPUT3 Volume", "0"},
     {"Speaker Playback Volume", "104,104"}}};
inline int mixer_job(const Bench &board, const std::string &mode,
                     const Path &run) {
  owned_directory(run);
  owned_directory(board.guard);
  check(mode == "watchdog" || mode == "cable" || mode == "record" ||
            mode == "replay",
        "unknown bench operation");
  std::filesystem::current_path(run);
  auto identity = [&](bool cancel) {
    check(trim(contents(board.model)) == "Radxa Cubie A7Z" &&
              board.kernel == "6.6.98-8-aw2511" &&
              std::filesystem::canonical(board.driver).filename() == "wm8960",
          "wrong board, kernel or codec");
    command({board.systemctl, "is-active", "--quiet",
             "encodaurex-ultra-v3.service"},
            cancel);
  };
  auto get = [&](const std::string &key, bool cancel) {
    auto list = lines(
        command({board.amixer, "-c", "V3", "cget", "name=" + key}, cancel));
    std::string value;
    for (auto &line : list)
      if (line.starts_with("  : values=")) {
        check(value.empty(), "duplicate control value");
        value = line.substr(11);
      }
    check(!value.empty(), "missing control " + key);
    return value;
  };
  auto set = [&](const std::string &key, const std::string &value,
                 bool cancel) {
    command({board.amixer, "-q", "-c", "V3", "cset", "name=" + key, value},
            cancel);
    check(get(key, cancel) == value, "mixer readback differs for " + key);
  };
  auto snapshot = [&](bool cancel) {
    return command({board.amixer, "-c", "V3", "contents"}, cancel);
  };
  auto armed = board.guard / "armed", ready = board.guard / "ready";
  auto restore = [&](const std::string &ticket) {
    check(optional_text(armed) == ticket, "guard ownership changed");
    identity(false);
    check(trim(contents(board.boot)) == trim(contents(board.guard / "boot")),
          "boot changed");
    bool success = true;
    for (auto &[key, value] : controls) {
      try {
        set(key, value, false);
      } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        success = false;
      }
    }
    auto after = snapshot(false);
    store(board.guard / "mixer.after", after);
    check(success && after == contents(board.guard / "mixer.before"),
          "mixer restoration unverified");
    check(optional_text(armed) == ticket && std::filesystem::remove(armed),
          "could not disarm restored guard");
  };
  identity(true);
  const std::regex uuid(
      "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}");
  if (mode == "watchdog") {
    check(std::filesystem::equivalent(run, board.guard),
          "wrong watchdog directory");
    auto ticket = optional_text(armed);
    check(std::regex_match(ticket, uuid), "invalid guard ticket");
    store(ready, ticket + "\n");
    try {
      auto until = Clock::now() + board.watchdog;
      while (optional_text(armed) == ticket && Clock::now() < until &&
             !interrupted)
        std::this_thread::sleep_for(100ms);
      if (optional_text(armed) == ticket)
        restore(ticket);
    } catch (...) {
      std::filesystem::remove(ready);
      throw;
    }
    std::filesystem::remove(ready);
    return 0;
  }
  command(
      {board.systemctl, "is-active", "--quiet", "encodaurex-bench-guard.path"});
  Fd lock(open((board.guard / "lock").c_str(),
               O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600));
  check(lock.value >= 0 && !flock(lock.value, LOCK_EX | LOCK_NB),
        "another hardware trial is active");
  check(!std::filesystem::exists(armed) && !std::filesystem::exists(ready),
        "guard is not idle");
  auto capture = board.card / "pcm0c/sub0/status";
  check(trim(contents(capture)) == "closed" &&
            trim(contents(board.card / "pcm0p/sub0/status")) == "closed",
        "PCM busy");
  check(trim(command({board.systemctl, "--user", "list-timers", "--all",
                      "--no-legend", "encodaurex-restore-*"}))
                .empty() &&
            trim(command({board.systemctl, "list-timers", "--all",
                          "--no-legend", "ea-v3-*"}))
                .empty(),
        "timer active");
  auto before = snapshot(true);
  auto rows = lines(before);
  check(std::count_if(rows.begin(), rows.end(),
                      [](auto &row) { return row.starts_with("numid="); }) ==
            63,
        "unexpected mixer layout");
  auto baseline = [&](std::string key, std::string value) {
    check(get(key, true) == value, "unexpected mixer baseline for " + key);
  };
  baseline("loopback debug", "off");
  baseline("ADC Data Output Select", "0");
  baseline("DAC Mono Mix", "0");
  baseline("ADC PCM Capture Volume", "195,195");
  baseline("Playback Volume", "255,255");
  for (auto &[key, value] : controls)
    baseline(key, value);
  for (std::string side : {"Left", "Right"}) {
    auto prefix = side.substr(0, 1);
    baseline(side + " Output Mixer " + prefix + "INPUT3 Switch", "off");
    baseline(side + " Output Mixer Boost Bypass Switch", "off");
    baseline(side + " Input Mixer Boost Switch", "off");
    baseline("Mono Output Mixer " + side + " Switch", "off");
    baseline(side + " Input Boost Mixer " + prefix + "INPUT2 Volume", "0");
  }
  store(run / "mixer.before", before);
  store(board.guard / "mixer.before", before);
  store(board.guard / "boot", contents(board.boot));
  auto ticket = trim(contents(board.uuid));
  check(std::regex_match(ticket, uuid), "invalid kernel ticket");
  store(board.guard / "new", ticket + "\n");
  std::filesystem::rename(board.guard / "new", armed);
  std::exception_ptr failure;
  try {
    auto started = Clock::now();
    auto until = started + board.ready_wait;
    while (optional_text(ready) != ticket) {
      running();
      check(Clock::now() < until, "independent watchdog not ready");
      std::this_thread::sleep_for(20ms);
    }
    auto deadline = started + 40s;
    auto guarded = [&] {
      running();
      check(Clock::now() < deadline && optional_text(armed) == ticket &&
                optional_text(ready) == ticket,
            "guard no longer authorizes I/O");
    };
    auto change = [&](size_t index, const std::string &value) {
      guarded();
      set(controls[index].first, value, true);
    };
    auto finish = [&](Child &child) {
      for (;;) {
        guarded();
        int status = child.poll();
        if (status >= 0) {
          check(!status, "audio worker failed");
          return;
        }
        std::this_thread::sleep_for(20ms);
      }
    };
    change(5, "0,0");
    if (mode != "record") {
      change(3, "3");
      change(4, "3");
    }
    if (mode != "replay") {
      change(1, "on");
      change(2, "on");
      change(0, "103,103");
    }
    guarded();
    if (mode == "record") {
      Child child({board.binary, "io-play", "trial.wav", "20"});
      finish(child);
    } else {
      Child input({board.binary, "io-capture", "capture.wav",
                   mode == "replay" ? "markers" : "16"});
      if (mode == "cable") {
        auto limit = Clock::now() + 1500ms;
        for (;;) {
          guarded();
          auto status = contents(capture);
          bool active = false, owner = false;
          for (auto &line : lines(status)) {
            active |= std::regex_match(line, std::regex("state: *RUNNING"));
            owner |=
                std::regex_match(line, std::regex("owner_pid *: *" +
                                                  std::to_string(input.pid())));
          }
          if (active && owner)
            break;
          check(input.poll() == -1 && Clock::now() < limit,
                "capture did not own running PCM");
          std::this_thread::sleep_for(10ms);
        }
        Child output({board.binary, "io-play", "trial.wav", "20"});
        finish(output);
      }
      finish(input);
    }
  } catch (...) {
    failure = std::current_exception();
  }
  restore(ticket);
  if (failure)
    std::rethrow_exception(failure);
  return 0;
}
} // namespace ea::safety
