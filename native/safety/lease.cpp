#include "lease.hpp"

int main(int argc, char **argv) {
  using namespace ea::safety;
  try {
    umask(0077);
    watch_signals();
    constexpr bool frequency = EA_FREQUENCY_LEASE;
    std::map<std::string, std::string> args;
    for (int index = 1; index < argc; index += 2) {
      std::string key = argv[index];
      check(index + 1 < argc &&
                (key == "--seconds" ||
                 (frequency && (key == "--cap-khz" || key == "--profile"))) &&
                args.emplace(key, argv[index + 1]).second,
            "invalid lease options");
    }
    int seconds = args.contains("--seconds") ? integer(args.at("--seconds"))
                                             : (frequency ? 1800 : 900);
    int cap = frequency ? integer(args.at("--cap-khz")) : 0;
    check(!frequency || cap > 0, "invalid CPU cap");
    auto mode = args.contains("--profile") ? args.at("--profile") : "bounded";
    check((mode == "bounded" && seconds >= 30 && seconds <= 1800) ||
              (mode == "playback30" && cap == 1014000 && seconds == 2700),
          "invalid bounded lease");
    check(geteuid() == 0, "authorized root helper required");
    Fd lock(open("/run/encodaurex-clock-lease.lock",
                 O_CREAT | O_NOFOLLOW | O_CLOEXEC | O_RDWR, 0600));
    check(lock.value >= 0 && !flock(lock.value, LOCK_EX | LOCK_NB),
          "clock lease already active or unavailable");
    return run_lease(lease_profile("/sys", cap), std::chrono::seconds(seconds));
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
