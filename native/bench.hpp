#pragma once
#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <functional>
#include <memory>
#include <nlohmann/json.hpp>
#include <numbers>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

namespace ea {
using Bytes = std::vector<uint8_t>;
using Pair = std::array<double, 2>;
using Json = nlohmann::json;
using Path = std::filesystem::path;
constexpr int rate = 48000;
constexpr size_t limit = 16 * 1024 * 1024;
constexpr double pi = std::numbers::pi;
struct Error : std::runtime_error {
  using std::runtime_error::runtime_error;
};
inline void require(bool ok, const char *message) {
  if (!ok)
    throw Error(message);
}
class Output {
  Path tmp, destination;
  FILE *handle = nullptr;

public:
  explicit Output(const Path &path);
  Output(const Output &) = delete;
  ~Output();
  void write(const void *data, size_t count);
  void rewind();
  void commit();
};
struct Writer {
  Output &out;
  uint64_t frames = 0;
  explicit Writer(Output &target);
  void pcm(const int16_t *stereo, size_t count);
  void silence(size_t count);
  void finish();
};
struct Signal {
  size_t frames;
  std::function<Pair(size_t)> sample;
  Pair at(double pos) const;
};
class Wave {
  size_t length = 0;
  const uint8_t *mapped = nullptr;

public:
  Signal signal{};
  int bits = 0;
  std::span<const uint8_t> pcm() const { return samples; }
  explicit Wave(const Path &path);
  Wave(const Wave &) = delete;
  ~Wave();

private:
  std::span<const uint8_t> samples;
};
Bytes load(const Path &path, size_t bound);
Bytes digest(const Bytes &data);
void encode(Writer &writer, const Bytes &data, int version, bool fec = true);
struct Decoded {
  Bytes bytes;
  Json report;
};
Decoded decode(const Signal &signal, int version, bool recover = true);
Json scan(const Signal &signal);
void calibration(Writer &writer);
Bytes fixture();
struct Packet {
  int kind, slot;
  unsigned group, seq;
  Bytes stream, body;
  double start, end;
};
using Packets = std::vector<std::optional<Packet>>;
struct Reception {
  Packets seen;
  Bytes manifest;
  size_t frames = 0;
  int rejected = 0;
};
Reception receive(const Signal &signal);
Decoded assemble(const Reception &rx);
Json stream_transport(const std::function<void(const Bytes &)> &render);
Bytes verified_block(const Bytes &block, size_t index, size_t total);
void prepare(Writer &writer, const Bytes &payload = fixture());
Json analyze(const Signal &signal, const Bytes &expected = fixture(),
             Reception *save = nullptr);
Json combine(const Signal &first, const Signal &second, const Bytes &expected,
             Bytes *output = nullptr);
Json effects(const std::vector<std::string> &args);
Json music_command(const std::vector<std::string> &args);
Json virtual_player(const std::vector<std::string> &args);
int guarded_music(const std::vector<std::string> &args,
                  const std::function<int()> &work);
void audio_io(bool playback, const Path &path, unsigned seconds,
              bool replay = false);
int console(const Path &token_file, int port);
} // namespace ea
