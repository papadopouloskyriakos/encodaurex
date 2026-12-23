#pragma once
#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <poll.h>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <vector>

namespace ea::safety {
using Path = std::filesystem::path;
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;
inline void check(bool condition, const std::string &message) {
  if (!condition)
    throw std::runtime_error(message);
}
struct Fd {
  int value;
  explicit Fd(int descriptor = -1) : value(descriptor) {}
  Fd(const Fd &) = delete;
  ~Fd() { reset(); }
  void reset() {
    if (value >= 0) {
      close(value);
      value = -1;
    }
  }
};
inline void pair(Fd &reader, Fd &writer) {
  int values[2];
  check(!pipe2(values, O_CLOEXEC), "cannot create control pipe");
  reader.value = values[0];
  writer.value = values[1];
}
inline void emit(int fd, const std::string &data) {
  for (size_t offset = 0; offset < data.size();) {
    auto count = write(fd, data.data() + offset, data.size() - offset);
    if (count < 0 && errno == EINTR)
      continue;
    check(count > 0, "write failed");
    offset += count;
  }
}
inline std::string contents(const Path &path, size_t bound = 1024 * 1024,
                            bool missing_ok = false) {
  Fd fd(open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOFOLLOW));
  if (fd.value < 0 && errno == ENOENT && missing_ok)
    return {};
  check(fd.value >= 0, "cannot read " + path.string());
  std::string result;
  std::array<char, 4096> buffer;
  for (;;) {
    auto count = read(fd.value, buffer.data(), buffer.size());
    if (count < 0 && errno == EINTR)
      continue;
    check(count >= 0 && result.size() + size_t(count) <= bound,
          "failed or unbounded read of " + path.string());
    if (!count)
      return result;
    result.append(buffer.data(), count);
  }
}
inline void store(const Path &path, const std::string &data,
                  bool create = true) {
  Fd fd(
      open(path.c_str(),
           O_WRONLY | O_TRUNC | O_NOFOLLOW | O_CLOEXEC | (create ? O_CREAT : 0),
           0600));
  check(fd.value >= 0, "cannot write " + path.string());
  emit(fd.value, data);
}
inline std::string trim(std::string text) {
  while (!text.empty() &&
         (text.back() == '\n' || text.back() == '\r' || text.back() == '\0'))
    text.pop_back();
  return text;
}
inline int integer(const std::string &text) {
  int number = 0;
  auto result = std::from_chars(text.data(), text.data() + text.size(), number);
  check(result.ec == std::errc{} && result.ptr == text.data() + text.size(),
        "expected integer");
  return number;
}
inline volatile sig_atomic_t interrupted = 0;
inline void signal_handler(int) { interrupted = 1; }
inline void watch_signals() {
  struct sigaction action {};
  action.sa_handler = signal_handler;
  sigemptyset(&action.sa_mask);
  for (int sig : {SIGINT, SIGTERM, SIGHUP})
    check(!sigaction(sig, &action, nullptr), "cannot install signal handler");
  signal(SIGPIPE, SIG_IGN);
}
inline void running() { check(!interrupted, "interrupted"); }
inline void owned_directory(const Path &dir) {
  struct stat info {};
  check(dir.is_absolute() && !lstat(dir.c_str(), &info) &&
            S_ISDIR(info.st_mode) && info.st_uid == geteuid() &&
            !(info.st_mode & 0022),
        "unsafe job directory");
}
inline std::vector<std::string> lines(const std::string &data) {
  std::istringstream input(data);
  std::vector<std::string> result;
  for (std::string line; std::getline(input, line);)
    result.push_back(line);
  return result;
}
class Child {
  pid_t child = -1;

public:
  Child(const std::vector<std::string> &args, int out = -1, int input = -1,
        int error = -1) {
    check(!args.empty() && Path(args.front()).is_absolute(),
          "absolute executable required");
    std::vector<char *> argv;
    for (auto &arg : args)
      argv.push_back(const_cast<char *>(arg.c_str()));
    argv.push_back(nullptr);
    pid_t owner = getpid();
    child = fork();
    check(child >= 0, "cannot fork");
    if (!child) {
      if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != owner ||
          (out >= 0 && dup2(out, STDOUT_FILENO) < 0) ||
          (input >= 0 && dup2(input, STDIN_FILENO) < 0) ||
          (error >= 0 && dup2(error, STDERR_FILENO) < 0))
        _exit(126);
      execv(argv.front(), argv.data());
      _exit(127);
    }
  }
  Child(const Child &) = delete;
  pid_t pid() const { return child; }
  int poll() {
    check(child > 0, "child has already been reaped");
    int status;
    pid_t result;
    do {
      result = waitpid(child, &status, WNOHANG);
    } while (result < 0 && errno == EINTR);
    check(result >= 0, "child status unavailable");
    if (!result)
      return -1;
    child = -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
  }
  void finish(Clock::time_point deadline, bool cancel = true) {
    for (;;) {
      if (cancel)
        running();
      int status = poll();
      if (status >= 0) {
        check(!status, "helper returned " + std::to_string(status));
        return;
      }
      check(Clock::now() < deadline, "helper timed out");
      std::this_thread::sleep_for(5ms);
    }
  }
  ~Child() {
    if (child > 0) {
      kill(child, SIGKILL);
      while (waitpid(child, nullptr, 0) < 0 && errno == EINTR) {
      }
    }
  }
};
inline std::string command(const std::vector<std::string> &args,
                           bool cancel = true) {
  Fd reader, writer;
  pair(reader, writer);
  Child child(args, writer.value);
  writer.reset();
  check(fcntl(reader.value, F_SETFL, O_NONBLOCK) >= 0,
        "nonblocking pipe required");
  auto deadline = Clock::now() + 4s;
  std::string result;
  std::array<char, 4096> buffer;
  for (;;) {
    if (cancel)
      running();
    check(Clock::now() < deadline, "command timed out");
    auto count = read(reader.value, buffer.data(), buffer.size());
    if (!count)
      break;
    if (count > 0) {
      check(result.size() + count <= 1024 * 1024, "command output too large");
      result.append(buffer.data(), count);
      continue;
    }
    if (errno == EINTR)
      continue;
    check(errno == EAGAIN || errno == EWOULDBLOCK, "command output failed");
    pollfd channel{reader.value, POLLIN, 0};
    ::poll(&channel, 1, 30);
  }
  child.finish(deadline, cancel);
  return result;
}
inline std::string optional_text(const Path &path) {
  return trim(contents(path, 1024 * 1024, true));
}
} // namespace ea::safety
