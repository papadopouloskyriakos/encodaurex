#include "mixer.hpp"
int main(int argc, char **argv) {
  using namespace ea::safety;
  try {
    check(argc == 3, "usage: bench-io cable|record|replay|watchdog DIRECTORY");
    umask(0077);
    setenv("LC_ALL", "C", 1);
    setenv("PATH", "/usr/bin:/bin", 1);
    if (std::string(argv[1]) != "watchdog") {
      Path runtime = Path("/run/user") / std::to_string(geteuid());
      owned_directory(runtime);
      check(!setenv("XDG_RUNTIME_DIR", runtime.c_str(), 1) &&
                !setenv("DBUS_SESSION_BUS_ADDRESS",
                        ("unix:path=" + (runtime / "bus").string()).c_str(), 1),
            "cannot select the owner's systemd user bus");
    }
    watch_signals();
    struct utsname info {};
    check(!uname(&info), "cannot identify kernel");
    auto prefix = std::filesystem::canonical("/proc/self/exe")
                      .parent_path()
                      .parent_path();
    return mixer_job(
        {"/run/encodaurex-bench-guard", "/proc/asound/V3",
         "/proc/device-tree/model", "/sys/bus/i2c/devices/7-001a/driver",
         "/proc/sys/kernel/random/boot_id", "/proc/sys/kernel/random/uuid",
         "/usr/bin/amixer", "/usr/bin/systemctl", prefix / "bin/encodaurex",
         info.release},
        argv[1], argv[2]);
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
