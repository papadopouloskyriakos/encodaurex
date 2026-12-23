#include "benchmark.hpp"
#include "system.hpp"
#include <future>
#include <sched.h>
#include <sys/resource.h>

namespace ea::benchmark {
using namespace safety;
namespace {
double seconds(Clock::duration duration) {
  return std::chrono::duration<double>(duration).count();
}
void save(const Path &path, const Bytes &data) {
  Output output(path);
  output.write(data.data(), data.size());
  output.commit();
}
Bytes recover(const Path &path, const Path &output, const std::string &hash) {
  Wave source(path);
  auto result = ea::decode(source.signal, 2);
  check(digest_hex(result.bytes) == hash, "modem payload integrity mismatch");
  save(output, result.bytes);
  return std::move(result.bytes);
}
} // namespace
Json measure(Engine &engine, const Json &trial, const Path &dir, bool codec) {
  auto mode = trial.at("mode").get<std::string>(),
       name = trial.at("name").get<std::string>();
  Path source = trial.at("input").get<std::string>();
  Bytes data;
  std::future<Bytes> duplicate;
  auto first_modem = Clock::now();
  double modem_seconds = 0;
  if (mode == "concurrent") {
    auto hash = trial.at("ecdc_sha256").get<std::string>();
    data = recover(source, dir / (name + ".ecdc"), hash);
    modem_seconds = seconds(Clock::now() - first_modem);
    duplicate = std::async(std::launch::async, [=] {
      return recover(source, dir / (name + "-second.ecdc"), hash);
    });
  } else
    data = load(source, limit);
  auto music = inspect(data);
  check(music.samples <= 120 * rate,
        "benchmark input exceeds short trial limit");
  auto begin = Clock::now(), previous = begin;
  Output destination(dir / (name + ".wav"));
  Writer writer(destination);
  Fd trace;
  if (!codec) {
    trace.value = open((dir / (name + "-segments.jsonl")).c_str(),
                       O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    check(trace.value >= 0, "cannot create segment log");
  }
  size_t first = music.frames.front().tokens * 320;
  std::vector<float> weight(first), left(48000), right(48000),
      denominator(48000);
  for (size_t index = 0; index < first; ++index)
    weight[index] =
        .5f - std::abs(float(double(index + 1) / (first + 1)) - .5f);
  Json records = Json::array();
  std::vector<double> latencies;
  double peak = 0, squares = 0, compute = 0, wait = 0, sink = 0, max_late = 0;
  size_t clipped = 0, misses = 0, late_count = 0;
  for (auto &part : music.frames) {
    auto before = Clock::now();
    if (mode == "paced" && !records.empty())
      std::this_thread::sleep_until(previous + 990ms);
    auto started = previous = Clock::now();
    auto audio = engine.decode(data, part, music.books);
    size_t length = 320 * part.tokens;
    check(audio.size() == 2 * length, "wrong audio dimensions");
    for (auto &sample : audio) {
      sample *= part.scale;
      check(std::isfinite(sample), "invalid decoded sample");
    }
    double latency = seconds(Clock::now() - started);
    latencies.push_back(latency);
    for (size_t index = 0; index < part.count; ++index) {
      left[index] += audio[index] * weight[index];
      right[index] += audio[length + index] * weight[index];
      denominator[index] += weight[index];
    }
    auto frames = std::min<size_t>(47520, part.count);
    std::vector<int16_t> pcm(2 * frames);
    for (size_t index = 0; index < frames; ++index)
      for (int channel : {0, 1}) {
        float sample = (channel ? right : left)[index] / denominator[index];
        check(std::isfinite(sample), "invalid overlap-add value");
        peak = std::max(peak, double(std::abs(sample)));
        squares += double(sample) * sample;
        clipped += std::abs(sample) >= 1;
        pcm[2 * index + channel] =
            lrint(std::clamp(sample * 32768.f, -32768.f, 32767.f));
      }
    auto writing = Clock::now();
    writer.pcm(pcm.data(), frames);
    auto done = Clock::now();
    double waited = seconds(started - before),
           sink_time = seconds(done - writing),
           late = std::max(0., seconds(done - started) - .99);
    Json record = {{"index", records.size()},
                   {"offset", part.offset},
                   {"tokens", part.tokens},
                   {"samples", frames},
                   {"wall_seconds", latency},
                   {"started_seconds", seconds(started - begin)},
                   {"completed_seconds", seconds(done - begin)},
                   {"wait_seconds", waited},
                   {"sink_seconds", sink_time},
                   {"deadline_lateness_seconds", late},
                   {"cpu_before", engine.observed_before},
                   {"cpu_after", engine.observed_after}};
    if (trace.value >= 0)
      emit(trace.value, record.dump() + "\n");
    records.push_back(record);
    compute += latency;
    wait += waited;
    sink += sink_time;
    max_late = std::max(max_late, late);
    misses += latency > .99;
    late_count += late > 0;
    for (auto buffer : {&left, &right, &denominator}) {
      std::copy(buffer->begin() + 47520, buffer->end(), buffer->begin());
      std::fill(buffer->begin() + 480, buffer->end(), 0.f);
    }
  }
  writer.finish();
  auto wall = seconds(Clock::now() - begin);
  Json result = Json::object();
  if (duplicate.valid()) {
    check(duplicate.get() == data, "concurrent modem output changed");
    result = {{"first_modem_seconds", modem_seconds},
              {"concurrent_total_seconds", seconds(Clock::now() - begin)},
              {"payload_sha256", digest_hex(data)},
              {"modem_payload_bytes", data.size()}};
  }
  rusage usage{};
  check(!getrusage(RUSAGE_SELF, &usage), "RSS unavailable");
  double duration = double(music.samples) / rate;
  Json levels = {{"peak_float", peak},
                 {"rms_float", std::sqrt(squares / (2 * music.samples))},
                 {"clipped_samples", clipped}};
  result.update(Json{{"name", name},
                     {"mode", mode},
                     {"wall_seconds", wall},
                     {"audio_per_wall", duration / wall},
                     {"samples", writer.frames},
                     {"bytes", data.size()},
                     {"duration", duration},
                     {"peak_rss_kib", usage.ru_maxrss}});
  if (codec) {
    result.update(Json{{"state", "DECODED"},
                       {"trial", trial.at("trial")},
                       {"levels", levels}});
    return result;
  }
  std::sort(latencies.begin(), latencies.end());
  auto size = latencies.size();
  result.update(levels);
  result.update(Json{
      {"state", "DONE"},
      {"segments", size},
      {"serialized_kbit_s", data.size() * 8. / duration / 1000},
      {"inference_seconds", compute},
      {"max_segment_seconds", latencies.back()},
      {"stride_misses", misses},
      {"paced", mode == "paced"},
      {"pacing_wait_seconds", wait},
      {"sink_seconds", sink},
      {"deadline_misses", late_count},
      {"max_deadline_lateness_seconds", max_late},
      {"latencies", records},
      {"median_seconds", (latencies[(size - 1) / 2] + latencies[size / 2]) / 2},
      {"p95_seconds", latencies[(size * 95 + 99) / 100 - 1]}});
  return result;
}
} // namespace ea::benchmark
