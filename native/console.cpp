#include "bench.hpp"
#include <atomic>
#include <fcntl.h>
#include <fstream>
#include <httplib.h>
#include <mutex>
#include <openssl/crypto.h>
#include <openssl/rand.h>
#include <spawn.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>

extern char **environ;
namespace ea {
namespace {
constexpr size_t max_upload = 47 * 1024 * 1024;
template <size_t count> std::string random_hex() {
  std::array<uint8_t, count> random;
  require(RAND_bytes(random.data(), random.size()) == 1,
          "cannot generate random identifier");
  std::string value;
  for (auto byte : random) {
    value += "0123456789abcdef"[byte >> 4];
    value += "0123456789abcdef"[byte & 15];
  }
  return value;
}
std::string token(const Path &path) {
  if (!std::filesystem::exists(path)) {
    auto value = random_hex<32>();
    Output file(path);
    file.write(value.data(), value.size());
    file.commit();
  }
  int fd = open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
  require(fd >= 0, "cannot open owner key");
  struct stat info {};
  std::string value(64, ' ');
  bool ok = !fstat(fd, &info) && S_ISREG(info.st_mode) && info.st_size == 64 &&
            info.st_uid == geteuid() && !(info.st_mode & 077) &&
            read(fd, value.data(), 64) == 64;
  close(fd);
  require(ok, "owner key must be a private 64-character file");
  return value;
}
std::string text(const Path &path, size_t bound) {
  auto bytes = load(path, bound);
  return {bytes.begin(), bytes.end()};
}
struct Temp {
  Path path;
  Temp() {
    Path parent = std::filesystem::temp_directory_path();
    std::string name = (parent / "encodaurex-trial-XXXXXX").string();
    require(mkdtemp(name.data()), "cannot create private workspace");
    path = name;
  }
  ~Temp() {
    std::error_code error;
    std::filesystem::remove_all(path, error);
  }
};
struct Capture {
  int fd = -1;
  size_t size = 0;
  std::string id;
  Capture() = default;
  Capture(const Capture &) = delete;
  ~Capture() {
    if (fd >= 0)
      close(fd);
  }
  static std::shared_ptr<const Capture> retain(const Path &path) {
    auto file = std::make_shared<Capture>();
    file->fd =
        open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    struct stat info {};
    if (file->fd < 0 || fstat(file->fd, &info) || !S_ISREG(info.st_mode) ||
        info.st_size < 44 || static_cast<uint64_t>(info.st_size) > max_upload)
      return {};
    if (!Wave(path).signal.frames)
      return {};
    file->size = static_cast<size_t>(info.st_size);
    file->id = random_hex<16>();
    return file;
  }
  bool send(size_t offset, size_t length, httplib::DataSink &sink) const {
    std::array<char, 64 * 1024> buffer;
    while (length) {
      auto count =
          pread(fd, buffer.data(), std::min(length, buffer.size()), offset);
      if (count < 0 && errno == EINTR)
        continue;
      if (count <= 0 || !sink.write(buffer.data(), count))
        return false;
      length -= count;
      offset += count;
    }
    return true;
  }
};
void json_reply(httplib::Response &res, const Json &value, int status = 200) {
  res.status = status;
  res.set_content(value.dump(), "application/json");
}
class Jobs {
  std::mutex mutex;
  std::thread thread;
  pid_t child = -1;
  bool stopping = false, running = false, recorded = false;
  unsigned sequence = 0;
  Path root, stimulus;
  std::shared_ptr<Temp> last_music;
  std::shared_ptr<const Capture> last_capture;
  Json state;
  int execute(std::vector<std::string> args, const Path &log) {
    std::vector<char *> pointers;
    for (auto &arg : args)
      pointers.push_back(arg.data());
    pointers.push_back(nullptr);
    posix_spawn_file_actions_t files;
    posix_spawn_file_actions_init(&files);
    posix_spawn_file_actions_addopen(&files, 1, log.c_str(),
                                     O_WRONLY | O_CREAT | O_APPEND, 0600);
    posix_spawn_file_actions_adddup2(&files, 1, 2);
    posix_spawnattr_t attr;
    posix_spawnattr_init(&attr);
    posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP);
    posix_spawnattr_setpgroup(&attr, 0);
    pid_t pid = -1;
    int error = 0;
    {
      std::lock_guard lock(mutex);
      if (stopping)
        error = ECANCELED;
      else
        error = posix_spawn(&pid, pointers[0], &files, &attr, pointers.data(),
                            environ);
      child = pid;
    }
    posix_spawnattr_destroy(&attr);
    posix_spawn_file_actions_destroy(&files);
    require(!error, "could not start job");
    int status;
    pid_t waited;
    do {
      waited = waitpid(pid, &status, 0);
    } while (waited < 0 && errno == EINTR);
    {
      std::lock_guard lock(mutex);
      child = -1;
      require(!stopping, "stopped by operator");
    }
    return waited == pid && WIFEXITED(status) ? WEXITSTATUS(status) : 2;
  }

public:
  Jobs(Path prefix, Path wav, bool hardware)
      : root(std::move(prefix)), stimulus(std::move(wav)),
        state({{"phase", "ready"},
               {"source", "none"},
               {"sequence", 0},
               {"hardware", hardware}}) {
#ifdef EA_ORT
    state["music_available"] =
        std::filesystem::is_regular_file(root /
                                         "models/encoder/manifest.json") &&
        std::filesystem::is_regular_file(root / "models/decoder/manifest.json");
#endif
  }
  ~Jobs() {
    stop();
    if (thread.joinable())
      thread.join();
  }
  Json get() {
    std::lock_guard lock(mutex);
    auto result = state;
    result["replay_available"] = recorded;
    return result;
  }
  std::shared_ptr<const Capture> capture(const std::string &id) {
    std::lock_guard lock(mutex);
    return last_capture && last_capture->id == id ? last_capture : nullptr;
  }
  void stop() {
    std::lock_guard lock(mutex);
    if (running) {
      stopping = true;
      state["phase"] = "stopping";
      if (child > 0)
        kill(-child, SIGTERM);
    }
  }
  std::shared_ptr<Temp> artifact(const std::string &id,
                                 const std::string &name) {
    std::lock_guard lock(mutex);
    if (id != std::to_string(sequence) || !last_music ||
        !state.contains("music_files"))
      return {};
    for (const auto &item : state["music_files"])
      if (item == name)
        return last_music;
    return {};
  }
  bool start(std::string mode, std::string upload, std::string second = {},
             std::string bandwidth = "6") {
    std::lock_guard lock(mutex);
    if (running)
      return false;
    if (mode == "replay" && !recorded)
      throw Error("record the trial before replay");
    bool music = mode == "master" || mode == "listen" || mode == "sides";
    if (music)
      require(state.value("music_available", false),
              "install the verified music models first");
    if (thread.joinable())
      thread.join();
    bool hardware = mode == "record" || mode == "cable" || mode == "replay";
    if (hardware)
      require(state["hardware"] == true, "ULTRA V3 is not available");
    if (mode == "record")
      recorded = false;
    running = true;
    stopping = false;
    state.erase("detail");
    state.erase("report");
    state.erase("music_files");
    last_music.reset();
    state.erase("capture_id");
    last_capture.reset();
    state["phase"] = "running";
    state["operation"] = mode;
    state["source"] = music                ? "Music file"
                      : mode == "simulate" ? "Simulation"
                      : mode == "import"   ? "Imported WAV"
                      : mode == "cable"    ? "Cable"
                                           : "Tape · operator selected";
    state["sequence"] = ++sequence;
    thread = std::thread([this, mode, upload = std::move(upload),
                          second = std::move(second), bandwidth, hardware,
                          music]() {
      Json result;
      std::shared_ptr<Temp> music_output;
      std::vector<std::string> files;
      std::string detail, phase = "complete";
      std::optional<Temp> temp;
      try {
        auto dir = temp.emplace().path;
        auto input = dir / "capture.wav", log = dir / "io.log";
        if (music) {
          auto save = [&](const Path &path, const std::string &body) {
            Output file(path);
            file.write(body.data(), body.size());
            file.commit();
          };
          auto run = [&](std::vector<std::string> command) {
            command.insert(command.begin(), (root / "bin/encodaurex").string());
            require(execute(command, log) == 0,
                    "Music job failed. Check the file format, side pairing and "
                    "board temperature.");
          };
          music_output = std::make_shared<Temp>();
          auto out = music_output->path / "music";
          auto decoder = (root / "models/decoder").string();
          save(input, upload);
          if (mode == "master") {
            Wave wav(input);
            require(wav.signal.frames && wav.signal.frames <= 12 * rate,
                    "choose a music clip up to 12 seconds");
            run({"player", "record", input.string(), out.string(), "--model",
                 decoder, "--encoder", (root / "models/encoder").string(),
                 "--bandwidth", bandwidth});
            files = {"clean-codec.wav", "side-a.wav", "side-b.wav",
                     "clean.ecdc", "report.json"};
          } else if (mode == "listen") {
            auto layout = music_command({"codec", "inspect", input.string()});
            require(layout.at("duration").get<double>() <= 12,
                    "choose a music clip up to 12 seconds");
            std::filesystem::create_directory(out);
            run({"cpu", "decode", input.string(),
                 (out / "reconstructed.wav").string(), "--model", decoder});
            files = {"reconstructed.wav"};
          } else {
            auto other = dir / "second.wav";
            save(other, second);
            for (auto &path : {input, other}) {
              Wave wav(path);
              require(wav.signal.frames && wav.signal.frames <= rate * 24,
                      "choose two side captures up to 24 seconds each");
            }
            run({"player", "replay", input.string(), other.string(),
                 out.string(), "--model", decoder});
            files = {"reconstructed.wav", "recovered.ecdc", "report.json"};
          }
        } else if (mode == "import") {
          Output file(input);
          file.write(upload.data(), upload.size());
          file.commit();
        } else if (mode == "simulate")
          input = stimulus;
        else if (hardware) {
          std::filesystem::copy_file(stimulus, dir / "trial.wav");
          int code = execute(
              {(root / "libexec/bench-io").string(), mode, dir.string()}, log);
          if (code) {
            detail = "Hardware preflight, I/O or mixer restoration failed";
            throw Error(detail);
          }
        }
        if (!music && mode != "record") {
          auto report = dir / "report.json";
          int code =
              execute({(root / "bin/encodaurex").string(), "trial", "analyze",
                       input.string(), "--report", report.string()},
                      log);
          require(code < 2 && std::filesystem::exists(report),
                  "invalid or unsupported capture");
          result = Json::parse(text(report, 1024 * 1024));
          if (code)
            phase = "failed";
        } else if (!music)
          phase = "recorded";
      } catch (const std::exception &error) {
        detail = error.what();
        phase = "failed";
      }
      std::shared_ptr<const Capture> capture;
      if (temp && (mode == "import" || mode == "cable" || mode == "replay")) {
        try {
          capture = Capture::retain(temp->path / "capture.wav");
        } catch (const std::exception &) {
          if (detail.empty())
            detail = "Capture WAV is unavailable.";
        }
      }
      std::lock_guard done(mutex);
      if (stopping)
        phase = "stopped";
      else if (capture) {
        last_capture = std::move(capture);
        state["capture_id"] = last_capture->id;
      }
      if (music && phase == "complete") {
        last_music = std::move(music_output);
        state["music_files"] = files;
      }
      if (mode == "record" && phase == "recorded")
        recorded = true;
      if (!result.is_null()) {
        result["source"] = state["source"];
        state["report"] = result;
      }
      if (!detail.empty())
        state["detail"] = detail;
      state["phase"] = phase;
      running = false;
    });
    return true;
  }
};
} // namespace
int serve_console(const Path &prefix, bool hardware, const Path &token_file,
                  int port) {
  require(port >= 1024 && port <= 65535, "invalid local console port");
  auto secret = token(token_file);
  Temp temp;
  Path wav = temp.path / "trial.wav";
  {
    Output output(wav);
    Writer writer(output);
    prepare(writer);
    writer.finish();
  }
  auto assets = prefix / "share/encodaurex";
  require(std::filesystem::is_regular_file(assets / "index.html"),
          "install the console assets first");
  Jobs jobs(prefix, wav, hardware);
  httplib::Server server;
  server.new_task_queue = []() { return new httplib::ThreadPool(3); };
  server.set_payload_max_length(max_upload);
  server.set_read_timeout(12);
  server.set_write_timeout(12);
  server.set_default_headers(
      {{"Cache-Control", "no-store"},
       {"X-Content-Type-Options", "nosniff"},
       {"Referrer-Policy", "no-referrer"},
       {"Content-Security-Policy",
        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'; media-src 'self' blob:"}});
  server.set_pre_routing_handler(
      [&](const httplib::Request &req, httplib::Response &res) {
        auto host = req.get_header_value("Host");
        auto suffix = ":" + std::to_string(port);
        bool ok = host == "127.0.0.1" + suffix || host == "localhost" + suffix;
        if (req.has_header("Origin"))
          ok = ok && req.get_header_value("Origin") == "http://" + host;
        if (!ok) {
          json_reply(res, {{"error", "invalid console origin"}}, 403);
          return httplib::Server::HandlerResponse::Handled;
        }
        if (req.path.starts_with("/api/")) {
          auto auth = req.get_header_value("Authorization");
          if (auth.size() != 71 || !auth.starts_with("Bearer ") ||
              CRYPTO_memcmp(auth.data() + 7, secret.data(), 64) != 0) {
            json_reply(res, {{"error", "owner key required"}}, 401);
            return httplib::Server::HandlerResponse::Handled;
          }
        }
        return httplib::Server::HandlerResponse::Unhandled;
      });
  for (auto [url, name, mime] :
       {std::tuple{"/", "index.html", "text/html; charset=utf-8"},
        {"/bench.css", "bench.css", "text/css"},
        {"/bench.js", "bench.js", "application/javascript"},
        {"/mark.svg", "mark-on-dark.svg", "image/svg+xml"}}) {
    auto data = text(assets / name, 1024 * 1024);
    server.Get(url, [data = std::move(data), mime](const auto &, auto &res) {
      res.set_content(data, mime);
    });
  }
  server.Get("/api/state",
             [&](const auto &, auto &res) { json_reply(res, jobs.get()); });
  server.Get("/api/stimulus", [&](const auto &, auto &res) {
    res.set_content(text(wav, 4 * 1024 * 1024), "audio/wav");
  });
  server.Get(R"(/api/capture/([0-9a-f]{32})\.wav)", [&](const auto &req,
                                                        auto &res) {
    auto file = jobs.capture(req.matches[1]);
    if (!file) {
      json_reply(res, {{"error", "This capture is no longer available."}}, 404);
      return;
    }
    res.set_header("Content-Disposition",
                   "attachment; filename=\"capture.wav\"");
    res.set_content_provider(
        file->size, "audio/wav",
        [file](size_t offset, size_t length, httplib::DataSink &sink) {
          return file->send(offset, length, sink);
        });
  });
  server.Post("/api/stop", [&](const auto &, auto &res) {
    jobs.stop();
    json_reply(res, jobs.get());
  });
  server.Get(R"(/api/music/([0-9]+)/([a-z.-]+))", [&](const auto &req,
                                                      auto &res) {
    std::string name = req.matches[2];
    auto workspace = jobs.artifact(req.matches[1], name);
    if (!workspace) {
      json_reply(res, {{"error", "this music result is no longer available"}},
                 404);
      return;
    }
    res.set_content(text(workspace->path / "music" / name, 47 * 1024 * 1024),
                    name.ends_with(".wav")    ? "audio/wav"
                    : name.ends_with(".json") ? "application/json"
                                              : "application/octet-stream");
  });
  server.Post(R"(/api/music/(master|listen|sides))", [&](const auto &req,
                                                         auto &res) {
    try {
      std::string mode = req.matches[1],
                  bandwidth = req.get_header_value("X-Codec-Rate"), first,
                  second;
      if (mode == "master")
        require(bandwidth == "3" || bandwidth == "6", "choose 3 or 6 kbit/s");
      if (mode == "sides") {
        require(req.files.size() == 2 && req.has_file("first") &&
                    req.has_file("second"),
                "choose both side recordings");
        first = req.get_file_value("first").content;
        second = req.get_file_value("second").content;
      } else
        first = req.body;
      require(!first.empty() && first.size() <= 10 * 1024 * 1024 &&
                  second.size() <= 10 * 1024 * 1024,
              "music upload is empty or too large");
      bool started =
          jobs.start(mode, std::move(first), std::move(second), bandwidth);
      json_reply(
          res, started ? jobs.get() : Json{{"error", "another job is running"}},
          started ? 202 : 409);
    } catch (const Error &error) {
      json_reply(res, {{"error", error.what()}}, 400);
    }
  });
  server.Post(
      R"(/api/run/(simulate|import|cable|record|replay))",
      [&](const auto &req, auto &res) {
        try {
          std::string mode = req.matches[1];
          if (mode == "import")
            require(req.body.size() >= 44, "select a stereo WAV capture");
          else
            require(req.body.empty(), "unexpected action body");
          if (mode == "record" || mode == "replay" || mode == "cable")
            require(req.get_header_value("X-Bench-Arm") == mode,
                    "hardware action was not armed");
          bool started = jobs.start(mode, req.body);
          json_reply(res,
                     started ? jobs.get()
                             : Json{{"error", "another job is running"}},
                     started ? 202 : 409);
        } catch (const Error &error) {
          json_reply(res, {{"error", error.what()}}, 400);
        }
      });
  require(server.listen("127.0.0.1", port), "cannot listen on console port");
  return 0;
}
int console(const Path &token_file, int port) {
  return serve_console(
      std::filesystem::canonical("/proc/self/exe").parent_path().parent_path(),
      std::filesystem::exists("/proc/asound/V3"), token_file, port);
}
} // namespace ea
