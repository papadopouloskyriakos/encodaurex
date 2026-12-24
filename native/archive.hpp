#pragma once
#include "bench.hpp"
#include <chrono>
#include <fcntl.h>
#include <openssl/rand.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

namespace ea {
inline bool archive_id(const std::string &id) {
  return id.size() == 32 && id.find_first_not_of("0123456789abcdef") == id.npos;
}
inline std::string new_id() {
  std::array<unsigned char, 16> bytes;
  require(RAND_bytes(bytes.data(), bytes.size()) == 1,
          "could not generate take ID");
  std::string id;
  for (auto byte : bytes) {
    id += "0123456789abcdef"[byte >> 4];
    id += "0123456789abcdef"[byte & 15];
  }
  return id;
}
inline Bytes take_payload(const std::string &id) {
  require(archive_id(id), "invalid take ID");
  auto bytes = fixture();
  std::copy(id.begin(), id.end(), bytes.begin());
  return bytes;
}
inline void save_json(const Path &path, const Json &data) {
  auto text = data.dump(2);
  Output output(path);
  output.write(text.data(), text.size());
  output.commit();
}
inline Json read_json(const Path &path) {
  return Json::parse(load(path, 1024 * 1024));
}
inline auto timestamp() {
  return std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
}
class Archive {
  Path root;
  int lock = -1;
  uintmax_t quota, reserve;
  Path fresh(const Path &parent) const {
    auto path = parent / new_id();
    require(!mkdir(path.c_str(), 0700), "cannot create private archive entry");
    return path;
  }

public:
  explicit Archive(Path path, uintmax_t cap = 1ULL << 30,
                   uintmax_t floor = 512ULL << 20)
      : root(std::move(path)), quota(cap), reserve(floor) {
    require(!mkdir(root.c_str(), 0700) || errno == EEXIST,
            "cannot create take archive");
    struct stat statbuf {};
    require(!lstat(root.c_str(), &statbuf) && S_ISDIR(statbuf.st_mode) &&
                statbuf.st_uid == geteuid() && !(statbuf.st_mode & 077),
            "take archive must be private");
    lock = open(root.c_str(), O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (lock < 0 || flock(lock, LOCK_EX | LOCK_NB)) {
      if (lock >= 0)
        close(lock);
      throw Error("archive in use");
    }
  }
  Archive(const Archive &) = delete;
  ~Archive() { close(lock); }
  void room(uintmax_t need) const {
    uintmax_t used = 0;
    for (auto &entry : std::filesystem::recursive_directory_iterator(root)) {
      require(!entry.is_symlink(), "unexpected link in take archive");
      used += 4096 + (entry.is_regular_file() ? entry.file_size() : 0);
    }
    require(used <= quota && need <= quota - used &&
                std::filesystem::space(root).available >= reserve + need,
            "archive full or free-space reserve reached; no evidence deleted");
  }
  Path take(const std::string &id) const {
    require(archive_id(id) &&
                std::filesystem::is_regular_file(root / id / "take.json"),
            "unknown take");
    return root / id;
  }
  Path attempt(const std::string &id, const std::string &pass) const {
    auto dir = take(id);
    require(archive_id(pass) &&
                std::filesystem::is_regular_file(dir / pass / "attempt.json"),
            "unknown replay attempt");
    return dir / pass;
  }
  Bytes expected(const std::string &id) const {
    auto bytes = load(take(id) / "expected.bin", 4097);
    require(bytes == take_payload(id), "archived reference is damaged");
    return bytes;
  }
  Path create(const std::string &side, const std::string &source) const {
    require(side == "A" || side == "B", "choose side A or B");
    room(20ULL << 20);
    auto dir = fresh(root);
    auto id = dir.filename().string();
    auto bytes = take_payload(id);
    {
      Output out(dir / "expected.bin");
      out.write(bytes.data(), bytes.size());
      out.commit();
    }
    {
      Output out(dir / "stimulus.wav");
      Writer writer(out);
      prepare(writer, bytes);
      writer.finish();
    }
    save_json(dir / "take.json", {{"schema", 1},
                                  {"take_id", id},
                                  {"side", side},
                                  {"source", source},
                                  {"created", timestamp()},
                                  {"hat_output_mixer", 103},
                                  {"stimulus_attenuation", 0.5}});
    return dir;
  }
  Path begin(const std::string &id, const std::string &source,
             const std::string &volume, size_t max_bytes) const {
    auto dir = take(id);
    require(!volume.empty() && volume.size() <= 64,
            "enter the deck playback knob position");
    room(max_bytes + (2ULL << 20));
    auto pass = fresh(dir);
    save_json(pass / "attempt.json", {{"schema", 1},
                                      {"take_id", id},
                                      {"attempt", pass.filename().string()},
                                      {"source", source},
                                      {"deck_playback_volume", volume},
                                      {"started", timestamp()}});
    return pass;
  }
  void report(const Path &pass, Json value) const {
    value["schema"] = 1;
    value["analyzed"] = timestamp();
    save_json(pass / ("report-" + new_id() + ".json"), value);
  }
  Json list() const {
    Json takes = Json::array();
    for (auto &dir : std::filesystem::directory_iterator(root)) {
      if (!std::filesystem::exists(dir.path() / "take.json"))
        continue;
      auto item = read_json(dir.path() / "take.json");
      item["sent"] = std::filesystem::exists(dir.path() / "sent.json");
      item["attempts"] = Json::array();
      for (auto &sub : std::filesystem::directory_iterator(dir)) {
        auto meta = sub.path() / "attempt.json";
        if (!std::filesystem::exists(meta))
          continue;
        auto pass = read_json(meta);
        pass["saved"] = std::filesystem::exists(sub.path() / "capture.wav");
        pass["reports"] = Json::array();
        std::vector<std::pair<std::filesystem::file_time_type, std::string>>
            versions;
        for (auto &entry : std::filesystem::directory_iterator(sub))
          if (entry.path().filename().string().starts_with("report-"))
            versions.emplace_back(entry.last_write_time(),
                                  entry.path().filename().string());
        std::sort(versions.rbegin(), versions.rend());
        for (const auto &version : versions)
          pass["reports"].push_back(version.second);
        item["attempts"].push_back(pass);
      }
      takes.push_back(item);
    }
    std::sort(takes.begin(), takes.end(), [](auto &lhs, auto &rhs) {
      return lhs.at("created") > rhs.at("created");
    });
    return takes;
  }
};
} // namespace ea
