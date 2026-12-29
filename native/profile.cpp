#include "alsa_write_pump.hpp"
#include "container.hpp"
#include "decode_api.hpp"
#include <alsa/asoundlib.h>
#include <chrono>
#include <csignal>
#include <condition_variable>
#include <deque>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <mutex>
#include <openssl/evp.h>
#include <regex>
#include <sched.h>
#include <sys/prctl.h>
#include <thread>
#include <unistd.h>

namespace {
using namespace ea;
using Clock = std::chrono::steady_clock;
double now() {
  return std::chrono::duration<double>(Clock::now().time_since_epoch()).count();
}
void until(double target) {
  std::this_thread::sleep_until(
      Clock::time_point(std::chrono::duration_cast<Clock::duration>(
          std::chrono::duration<double>(target))));
}
std::string hex(const Bytes &bytes) {
  static const char digits[] = "0123456789abcdef";
  std::string out;
  for (auto byte : bytes) {
    out += digits[byte >> 4];
    out += digits[byte & 15];
  }
  return out;
}
void log_file(const Path &path, const Json &value) {
  Output out(path);
  auto data = value.dump() + "\n";
  out.write(data.data(), data.size());
  out.commit();
}
void api(int result) {
  if (result)
    throw Error(ea_decode_error());
}
void alsa(int result) {
  if (result < 0)
    throw Error(snd_strerror(result));
}
struct Decoder {
  void *handle = nullptr;
  ~Decoder() {
    if (handle)
      ea_decode_destroy(handle);
  }
  void close() {
    auto saved = handle;
    handle = nullptr;
    api(ea_decode_destroy(saved));
  }
};
struct Hash {
  EVP_MD_CTX *state = nullptr;
  Hash() {
    state = EVP_MD_CTX_new();
    require(state && EVP_DigestInit_ex(state, EVP_sha256(), nullptr),
            "cannot start PCM digest");
  }
  ~Hash() { EVP_MD_CTX_free(state); }
  void append(const void *data, size_t size) {
    require(EVP_DigestUpdate(state, data, size), "PCM digest update failed");
  }
  std::string finish() {
    Bytes value(32);
    unsigned size;
    require(EVP_DigestFinal_ex(state, value.data(), &size) && size == 32,
            "PCM digest failed");
    return hex(value);
  }
};
struct Device {
  snd_pcm_t *pcm = nullptr;
  bool wide = false;
  double gain = .1;
  size_t frames = 0, xruns = 0, resets = 0;
  const unsigned char *chunk = nullptr;
  Path stop;
  double seconds() const { return now(); }
  bool stopping() const { return std::filesystem::exists(stop); }
  bool disconnected() const { return snd_pcm_state(pcm) == SND_PCM_STATE_DISCONNECTED; }
  int wait(int milliseconds) { return snd_pcm_wait(pcm, milliseconds); }
  int drop() { return snd_pcm_drop(pcm); }
  int prepare() { return snd_pcm_prepare(pcm); }
  int resume() { return snd_pcm_resume(pcm); }
  void pause() { std::this_thread::sleep_for(std::chrono::milliseconds(10)); }
  void event(std::string_view event, size_t offset) {
    if (event == "hardware_xrun") ++xruns;
    else if (event == "no_forward_progress" || event == "suspend_prepare") ++resets;
    std::cerr << "ALSA " << event << " accepted=" << frames << " chunk_offset=" << offset
              << " state=" << snd_pcm_state_name(snd_pcm_state(pcm)) << '\n';
  }
  [[noreturn]] void fail(const char *operation, long rc) {
    throw Error(std::string("ALSA ") + operation + ": " + snd_strerror(rc));
  }
  void check(const char *operation, int rc) { if (rc < 0) fail(operation, rc); }
  long write(size_t offset, size_t count) {
    return snd_pcm_writei(pcm, chunk + offset * (wide ? 8 : 4), count);
  }
  void open(const std::string &name, double factor, bool software) {
    require((name == "null" && software) ||
                std::regex_match(name, std::regex("hw:[A-Za-z0-9_]+,[0-9]+")),
            "select an explicit ALSA hardware device");
    require(factor > 0 && factor <= .25, "unsafe playback gain");
    gain = factor;
    alsa(snd_pcm_open(&pcm, name.c_str(), SND_PCM_STREAM_PLAYBACK,
                      SND_PCM_NONBLOCK));
    snd_pcm_hw_params_t *params;
    snd_pcm_hw_params_alloca(&params);
    alsa(snd_pcm_hw_params_any(pcm, params));
    wide =
        snd_pcm_hw_params_test_format(pcm, params, SND_PCM_FORMAT_S16_LE) < 0;
    alsa(snd_pcm_set_params(
        pcm, wide ? SND_PCM_FORMAT_S32_LE : SND_PCM_FORMAT_S16_LE,
        SND_PCM_ACCESS_RW_INTERLEAVED, 2, rate, 0, 100000));
  }
  template<class Record> void send(const int16_t *input, size_t count, Record record) {
    if (!pcm) {
      record(input, count);
      return;
    }
    require(count <= 480, "oversized ALSA chunk");
    std::array<int32_t, 960> out32;
    std::array<int16_t, 960> out16;
    for (size_t idx = 0; idx < count * 2; idx++) {
      out16[idx] = lrint(input[idx] * gain);
      out32[idx] = int32_t(out16[idx]) * 65536;
    }
    chunk = reinterpret_cast<const unsigned char *>(wide ? static_cast<const void *>(out32.data())
                                                         : static_cast<const void *>(out16.data()));
    ea::playback::write_frames(*this, count, [&](size_t first, size_t accepted) {
      frames += accepted;
      record(input + 2 * first, accepted);
    });
  }
  void close() {
    if (!pcm)
      return;
    int drain = snd_pcm_drain(pcm);
    if (drain != -EAGAIN)
      alsa(drain);
    double deadline = now() + 2;
    for (;;) {
      auto state = snd_pcm_state(pcm);
      if (state == SND_PCM_STATE_SETUP) {
        snd_pcm_sframes_t remaining;
        require(snd_pcm_delay(pcm, &remaining) < 0 || remaining == 0,
                "ALSA did not drain");
        break;
      }
      require(state == SND_PCM_STATE_DRAINING && now() < deadline,
              "ALSA drain failed");
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    auto handle = pcm;
    pcm = nullptr;
    alsa(snd_pcm_close(handle));
  }
  ~Device() {
    if (pcm) {
      snd_pcm_drop(pcm);
      snd_pcm_close(pcm);
    }
  }
};
using Block = std::vector<int16_t>;
struct Sink {
  std::mutex mutex;
  std::condition_variable changed;
  std::deque<Block> queue;
  std::exception_ptr error;
  bool finished = false, abort = false;
  size_t capacity, frames = 0, underruns = 0;
  double gap = 0;
  std::thread thread;
  Sink(double start, size_t slots,
       const std::function<void(const int16_t *, size_t)> &write)
      : capacity(slots) {
    thread = std::thread([this, start, write] {
      try {
        double scheduled = start;
        until(start);
        while (true) {
          Block block;
          {
            std::unique_lock lock(mutex);
            bool empty = queue.empty();
            changed.wait(lock,
                         [&] { return abort || finished || !queue.empty(); });
            if (abort || queue.empty())
              return;
            double available = now();
            if (empty && available > scheduled) {
              underruns++;
              gap += available - scheduled;
              scheduled = available;
            }
            block = std::move(queue.front());
            queue.pop_front();
            changed.notify_all();
          }
          for (size_t offset = 0; offset < block.size() / 2;) {
            size_t count = std::min<size_t>(480, block.size() / 2 - offset);
            until(scheduled);
            write(block.data() + 2 * offset, count);
            offset += count;
            frames += count;
            scheduled += double(count) / rate;
          }
          until(scheduled);
        }
      } catch (...) {
        std::lock_guard lock(mutex);
        error = std::current_exception();
        changed.notify_all();
      }
    });
  }
  void push(Block block) {
    std::unique_lock lock(mutex);
    changed.wait(lock, [&] { return error || queue.size() < capacity; });
    if (error)
      std::rethrow_exception(error);
    queue.push_back(std::move(block));
    changed.notify_all();
  }
  void drain() {
    {
      std::lock_guard lock(mutex);
      finished = true;
      changed.notify_all();
    }
    thread.join();
    if (error)
      std::rethrow_exception(error);
  }
  ~Sink() {
    if (thread.joinable()) {
      {
        std::lock_guard lock(mutex);
        abort = true;
        changed.notify_all();
      }
      thread.join();
    }
  }
};
struct Affinity {
  cpu_set_t original;
  Affinity() {
    cpu_set_t parent, chosen;
    require(sched_getaffinity(0, sizeof(original), &original) == 0 &&
                sched_getaffinity(getppid(), sizeof(parent), &parent) == 0 &&
                CPU_COUNT(&original) == 8 && CPU_EQUAL(&parent, &original),
            "expected unrestricted worker and independent guard");
    CPU_ZERO(&chosen);
    for (int core : {6, 7}) {
      std::ifstream midr("/sys/devices/system/cpu/cpu" + std::to_string(core) +
                         "/regs/identification/midr_el1");
      unsigned long value = 0;
      midr >> std::hex >> value;
      require(midr && ((value >> 4) & 0xfff) == 0xd0b &&
                  CPU_ISSET(core, &original),
              "expected A76 core");
      CPU_SET(core, &chosen);
    }
    require(sched_setaffinity(0, sizeof(chosen), &chosen) == 0 &&
                sched_getaffinity(0, sizeof(parent), &parent) == 0 &&
                CPU_EQUAL(&parent, &chosen),
            "worker affinity readback failed");
  }
  ~Affinity() { sched_setaffinity(0, sizeof(original), &original); }
};
Path variable(const char *name) {
  auto value = getenv(name);
  require(value && Path(value).is_absolute(),
          "launch through the guarded playback profile");
  return value;
}
int worker(const Json &config, const Path &out) {
  auto ready = variable("EA_READY_FILE"), go = variable("EA_GO_FILE"),
       progress = variable("EA_PROGRESS_FILE"), stop = variable("EA_STOP_FILE");
  require(!std::filesystem::exists(ready) && !std::filesystem::exists(go) &&
              !std::filesystem::exists(progress) &&
              !std::filesystem::exists(stop) &&
              ready.parent_path() == go.parent_path() &&
              ready.parent_path() == progress.parent_path() &&
              ready.parent_path() == stop.parent_path(),
          "invalid guard handshake");
  int death_signal = 0;
  require(geteuid() != 0 && prctl(PR_GET_PDEATHSIG, &death_signal) == 0 &&
              death_signal == SIGKILL,
          "worker lacks independent parent-death protection");
  Affinity affinity;
  bool validation = config.at("mode") == "validation30",
       buffered = config.value("buffered", false),
       hardware = config.contains("alsa_device");
  int seconds = config.at("seconds");
  require(
      (validation && seconds == 1800 && !hardware && !buffered) ||
          (config.at("mode") == "playback" && seconds >= 1 && seconds <= 1800),
      "invalid bounded playback mode");
  auto path = [&](const char *key) {
    return config.at(key).get<std::string>();
  };
  auto payload = load(path("input"), limit);
  require(hex(digest(payload)) == path("input_sha256"),
          "music file digest differs");
  auto music = inspect(payload);
  require(music.samples <= size_t(seconds) * rate,
          "input exceeds requested duration");
  Bytes reference;
  if (validation) {
    auto bytes = load(path("reference"), 1000000);
    require(hex(digest(bytes)) == path("reference_sha256"),
            "fixture reference digest differs");
    Wave wav(path("reference"));
    require(wav.bits == 16 && wav.signal.frames == music.samples,
            "reference dimensions differ");
    reference.resize(music.samples * 4);
    for (size_t idx = 0; idx < music.samples; idx++) {
      auto pair = wav.signal.sample(idx);
      int16_t pcm[] = {int16_t(pair[0]), int16_t(pair[1])};
      memcpy(reference.data() + 4 * idx, pcm, 4);
    }
  }
  require(std::filesystem::create_directory(out),
          "evidence directory must be new");
  auto prefix =
      std::filesystem::canonical("/proc/self/exe").parent_path().parent_path();
  auto runtime = prefix / "runtime/libonnxruntime.so.1.32.0";
  Decoder decoder;
  api(ea_decode_create(&decoder.handle, runtime.c_str(), path("split").c_str(),
                       path("fallback").c_str()));
  {
    Output flag(ready);
    flag.write("ready\n", 6);
    flag.commit();
  }
  double timeout = now() + 180;
  while (!std::filesystem::exists(go)) {
    require(now() < timeout, "guard did not admit playback");
    std::this_thread::sleep_for(std::chrono::milliseconds(40));
  }
  unsigned sequence = 0;
  double origin = 0;
  size_t frames = 0, blocks = 0, misses = 0, npu_blocks = 0, tail_blocks = 0;
  auto beat = [&](const char *phase) {
    auto temp = progress.parent_path() / "native-progress.tmp";
    Json value = {{"phase", phase},
                  {"sequence", ++sequence},
                  {"monotonic", now()},
                  {"origin_monotonic", origin ? Json(origin) : Json(nullptr)},
                  {"frames", frames},
                  {"blocks", blocks}};
    {
      std::ofstream file(temp);
      file << value << '\n';
      file.flush();
      require(bool(file), "progress write failed");
    }
    std::filesystem::rename(temp, progress);
  };
  beat("activation");
  api(ea_decode_activate(decoder.handle, path("library").c_str(),
                         path("candidate").c_str()));
  std::vector<float> audio(96000);
  unsigned profile;
  auto infer = [&](const Part &part) {
    api(ea_decode_segment(decoder.handle, payload.data() + part.begin + 4,
                          part.end - part.begin - 4, music.books, part.tokens,
                          part.scale, audio.data(), part.tokens * 640,
                          &profile));
  };
  infer(music.frames.front());
  Device device;
  device.stop = stop;
  if (hardware)
    device.open(path("alsa_device"), config.value("gain", .1),
                config.value("software_alsa_test", false));
  std::unique_ptr<Output> wav_out;
  std::unique_ptr<Writer> wav;
  if (!validation && (!hardware || config.value("capture_wav", false))) {
    wav_out = std::make_unique<Output>(out / "playback.wav");
    wav = std::make_unique<Writer>(*wav_out);
  }
  Hash stream;
  std::ofstream details(out / "blocks.jsonl");
  double reserve = buffered ? 1.98 : .99;
  origin = now();
  beat("playback");
  Sink sink(origin + reserve, buffered ? 3 : 2,
            [&](const int16_t *pcm, size_t count) {
              device.send(pcm, count, [&](const int16_t *accepted, size_t n) {
                stream.append(accepted, n * 4);
                if (wav)
                  wav->pcm(accepted, n);
              });
            });
  std::vector<float> weights(music.frames.front().tokens * 320);
  for (size_t idx = 0; idx < weights.size(); idx++)
    weights[idx] =
        .5f - std::abs(float(double(idx + 1) / (weights.size() + 1)) - .5f);
  size_t cycles = 0;
  do {
    std::vector<float> left(48000), right(48000), denominator(48000);
    for (auto &part : music.frames) {
      double due = origin + double(frames) / rate;
      until(due);
      auto began = now();
      infer(part);
      size_t length = part.tokens * 320;
      for (size_t idx = 0; idx < part.count; idx++) {
        left[idx] += audio[idx] * weights[idx];
        right[idx] += audio[length + idx] * weights[idx];
        denominator[idx] += weights[idx];
      }
      size_t count = std::min<size_t>(47520, part.count);
      Block pcm(2 * count);
      for (size_t idx = 0; idx < count; idx++) {
        for (int side : {0, 1}) {
          auto value = (side ? right[idx] : left[idx]) / denominator[idx];
          require(std::isfinite(value), "invalid overlap output");
          pcm[2 * idx + side] =
              lrint(std::clamp(value * 32768.f, -32768.f, 32767.f));
        }
      }
      if (validation)
        require(
            !memcmp(pcm.data(), reference.data() + part.offset * 4, count * 4),
            "native PCM differs from verified hardware fixture");
      sink.push(std::move(pcm));
      auto enqueued = now();
      if (enqueued > due + reserve)
        misses++;
      blocks++;
      frames += count;
      if (part.tokens == 150)
        npu_blocks++;
      else
        tail_blocks++;
      details << Json{{"block", blocks},
                      {"samples", count},
                      {"tokens", part.tokens},
                      {"nominal_monotonic", due},
                      {"started_monotonic", began},
                      {"enqueued_monotonic", enqueued},
                      {"profile_us", profile}}
              << '\n';
      details.flush();
      require(bool(details), "block log failed");
      beat("playback");
      for (auto buffer : {&left, &right, &denominator}) {
        std::copy(buffer->begin() + 47520, buffer->end(), buffer->begin());
        std::fill(buffer->begin() + 480, buffer->end(), 0.f);
      }
    }
    cycles++;
  } while (validation && frames < size_t(seconds) * rate);
  sink.drain();
  device.close();
  decoder.close();
  if (wav)
    wav->finish();
  require(sink.frames == frames, "sink frame count differs");
  Json result = {{"engine", "native VIPLite DFP13"},
                 {"status", misses || sink.underruns || device.xruns || device.resets ? "DEGRADED" : "COMPLETE"},
                 {"frames", frames},
                 {"cycles", cycles},
                 {"blocks", blocks},
                 {"npu_blocks", npu_blocks},
                 {"cpu_tail_blocks", tail_blocks},
                 {"origin_monotonic", origin},
                 {"end_monotonic", now()},
                 {"fixed_deadline_misses", misses},
                 {"stream_pcm_sha256", stream.finish()},
                 {"playout",
                  {{"samples", frames},
                   {"underruns", sink.underruns},
                   {"gap_seconds", sink.gap}}}};
  if (hardware)
    result["alsa"] = {{"device", path("alsa_device")},
                      {"frames", device.frames},
                      {"xruns", device.xruns},
                      {"resets", device.resets},
                      {"suspends", 0},
                      {"closed", true},
                      {"drained", true}};
  log_file(out / "summary.json", result);
  return result["status"] == "COMPLETE" ? 0 : 2;
}
} // namespace
int main(int argc, char **argv) {
  try {
    ea::require(argc == 3, "run through tools/playback_profile.py");
    auto config = ea::Json::parse(ea::load(argv[1], 16384));
    return worker(config, argv[2]);
  } catch (const std::exception &error) {
    std::cerr << "native playback: " << error.what() << '\n';
    return 1;
  }
}
