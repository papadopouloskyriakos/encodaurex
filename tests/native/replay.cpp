#include "bench.hpp"
#include "system.hpp"
#include <arpa/inet.h>
#include <httplib.h>

namespace ea {
int serve_console(const Path &, bool, const Path &, int);
}
using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
int free_port() {
  Fd listener(socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0));
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  socklen_t size = sizeof(addr);
  check(listener.value >= 0 &&
            !bind(listener.value, reinterpret_cast<sockaddr *>(&addr), size) &&
            !getsockname(listener.value, reinterpret_cast<sockaddr *>(&addr),
                         &size),
        "no available listener");
  return ntohs(addr.sin_port);
}
void run(const Path &native) {
  char pattern[] = "/tmp/ea-fake-deck-XXXXXX";
  check(mkdtemp(pattern), "test dir unavailable");
  Path root = pattern;
  struct Cleanup {
    Path root;
    ~Cleanup() {
      std::error_code error;
      fs::remove_all(root, error);
    }
  } cleanup{root};
  for (auto &dir : {root / "share/encodaurex", root / "bin", root / "libexec",
                    root / "tmp"})
    fs::create_directories(dir);
  store(root / "share/encodaurex/index.html", "test console");
  for (const auto *asset : {"bench.js", "bench.css", "mark-on-dark.svg"})
    store(root / "share/encodaurex" / asset, "test asset");
  fs::create_symlink(native, root / "bin/encodaurex");
  auto self = fs::canonical("/proc/self/exe");
  fs::create_symlink(self, root / "libexec/bench-io");
  {
    ea::Output out(root / "fixture.wav");
    ea::Writer writer(out);
    writer.silence(5 * 48000);
    writer.finish();
  }
  auto original = contents(root / "fixture.wav");
  int port = free_port();
  Child server({self, "server", root, std::to_string(port)});
  httplib::Client client("127.0.0.1", port);
  client.set_connection_timeout(1);
  client.set_read_timeout(5);
  auto until = [](auto ready) {
    auto end = Clock::now() + 15s;
    while (!ready()) {
      check(Clock::now() < end, "bench test timeout");
      std::this_thread::sleep_for(20ms);
    }
  };
  until([&] {
    auto response = client.Get("/");
    return response && response->status == 200;
  });
  httplib::Headers headers{
      {"Authorization", "Bearer " + trim(contents(root / "owner.key"))}};
  auto state = [&] {
    auto response = client.Get("/api/state", headers);
    check(response && response->status == 200, "state failed");
    return ea::Json::parse(response->body);
  };
  auto start = [&](std::string mode) {
    auto auth = headers;
    auth.emplace("X-Bench-Arm", mode);
    auto response = client.Post("/api/run/" + mode, auth, "", "text/plain");
    check(response && response->status == 202, "job not accepted");
  };
  auto finish = [&] {
    ea::Json result;
    until([&] {
      result = state();
      return result["phase"] != "running" && result["phase"] != "stopping";
    });
    return result;
  };
  start("record");
  auto record = finish();
  check(record["phase"] == "recorded" && !record.contains("capture_id"),
        "record-only is not a capture");
  std::string endpoint;
  for (std::string mode : {"cable", "replay", "fault"}) {
    if (mode == "fault")
      store(root / "fault", "1");
    start(mode == "fault" ? "replay" : mode);
    auto failed = finish();
    check(failed["phase"] == "failed", "failed audio received a pass");
    if (mode == "fault")
      check(!failed.contains("report"), "helper error should have no verdict");
    else
      check(failed.at("report").at("verdict") == "fail",
            "invalid failure report");
    endpoint =
        "/api/capture/" + failed.at("capture_id").get<std::string>() + ".wav";
    auto audio = client.Get(endpoint, headers);
    check(audio && audio->status == 200 && audio->body == original,
          "original audio was lost");
  }
  store(root / "interrupt", "1");
  start("replay");
  until([&] { return fs::exists(root / "waiting"); });
  auto response = client.Post("/api/stop", headers, "", "text/plain");
  check(response && response->status == 200, "could not stop");
  auto stopped = finish();
  check(stopped["phase"] == "stopped" && !stopped.contains("capture_id"),
        "cancelled capture published");
  auto expired = client.Get(endpoint, headers);
  check(expired && expired->status == 404, "stale capture exposed");
}
} // namespace
int main(int argc, char **argv) {
  try {
    umask(0077);
    Path exe = argv[0];
    if (exe.filename() == "bench-io") {
      check(argc == 3, "bad I/O arguments");
      auto root = exe.parent_path().parent_path();
      if (std::string(argv[1]) == "record")
        return 0;
      fs::copy_file(root / "fixture.wav", Path(argv[2]) / "capture.wav");
      if (fs::exists(root / "interrupt")) {
        store(root / "waiting", "1");
        std::this_thread::sleep_for(20s);
      }
      return fs::exists(root / "fault") ? 1 : 0;
    }
    if (argc == 4 && std::string(argv[1]) == "server") {
      Path root = argv[2];
      setenv("TMPDIR", (root / "tmp").c_str(), 1);
      return ea::serve_console(root, true, root / "owner.key",
                               integer(argv[3]));
    }
    check(argc == 2, "expected native binary");
    run(fs::canonical(argv[1]));
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
