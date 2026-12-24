#include "bench.hpp"
#include "replay_window.hpp"
#include <alsa/asoundlib.h>
#include <chrono>
#include <fcntl.h>
#include <iostream>
#include <thread>
#include <unistd.h>

namespace ea {
using Steady = std::chrono::steady_clock;
void salvage_replay(const Path &dir) {
  auto raw = dir / "replay.pcm", wav = dir / "capture.wav";
  if (!std::filesystem::exists(raw))
    return;
  if (!std::filesystem::exists(wav)) {
    auto bytes = load(raw, rate * 32 * 4);
    require(bytes.size() >= 4, "no replay samples");
    Output out(wav);
    Writer writer(out);
    std::array<int16_t, 960> chunk;
    for (size_t idx = 0; idx + 4 <= bytes.size();) {
      size_t count = std::min(sizeof(chunk), (bytes.size() - idx) / 4 * 4);
      memcpy(chunk.data(), bytes.data() + idx, count);
      writer.pcm(chunk.data(), count / 4);
      idx += count;
    }
    writer.finish();
  }
  std::filesystem::remove(raw);
}
void audio_io(bool playback, const Path &path, unsigned seconds, bool replay) {
  require(seconds > 0 &&
              (replay ? (!playback && seconds == 32) : seconds <= 30),
          "hardware duration must be 1 to 30 seconds");
  std::unique_ptr<Wave> wave;
  std::unique_ptr<Output> sink;
  std::unique_ptr<Writer> writer;
  std::unique_ptr<FILE, decltype(&fclose)> spool(nullptr, fclose);
  ReplayWindow window;
  size_t total = seconds * rate;
  if (playback) {
    wave = std::make_unique<Wave>(path);
    require(wave->signal.frames > 0 && wave->signal.frames <= total,
            "playback exceeds hardware time limit");
    total = wave->signal.frames;
  } else if (replay) {
    require(path.filename() == "capture.wav", "unexpected replay filename");
    int fd = open((path.parent_path() / "replay.pcm").c_str(),
                  O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    require(fd >= 0, "cannot create replay spool");
    spool.reset(fdopen(fd, "wb"));
    require(bool(spool), "cannot spool capture");
    setvbuf(spool.get(), nullptr, _IONBF, 0);
  } else {
    sink = std::make_unique<Output>(path);
    writer = std::make_unique<Writer>(*sink);
  }
  snd_pcm_t *raw = nullptr;
  auto check = [](int value) {
    if (value < 0)
      throw Error(std::string("ALSA: ") + snd_strerror(value));
  };
  check(
      snd_pcm_open(&raw, "hw:V3,0",
                   playback ? SND_PCM_STREAM_PLAYBACK : SND_PCM_STREAM_CAPTURE,
                   SND_PCM_NONBLOCK));
  std::unique_ptr<snd_pcm_t, decltype(&snd_pcm_close)> device(raw,
                                                              snd_pcm_close);
  check(snd_pcm_set_params(raw, SND_PCM_FORMAT_S32_LE,
                           SND_PCM_ACCESS_RW_INTERLEAVED, 2, rate, 0, 100000));
  if (!playback)
    check(snd_pcm_start(raw));
  if (replay) {
    Output ready(path.parent_path() / "capture.ready");
    ready.commit();
  }
  std::array<int32_t, 960> samples;
  std::array<int16_t, 960> reduced;
  size_t done = 0;
  auto deadline = Steady::now() + std::chrono::seconds(seconds + 4);
  while (done < total) {
    require(Steady::now() < deadline, "hardware I/O timeout");
    size_t count = std::min<size_t>(480, total - done);
    if (playback) {
      for (size_t idx = 0; idx < count; idx++) {
        auto frame = wave->signal.sample(done + idx);
        for (int side = 0; side < 2; side++) {
          require(std::abs(frame[side]) <= 8192,
                  "stimulus exceeds bench level");
          samples[2 * idx + side] = int32_t(lrint(frame[side] * 32768));
        }
      }
    }
    auto transferred = playback ? snd_pcm_writei(raw, samples.data(), count)
                                : snd_pcm_readi(raw, samples.data(), count);
    if (transferred == -EAGAIN || transferred == 0) {
      check(snd_pcm_wait(raw, 200));
      continue;
    }
    check(int(transferred));
    if (!playback) {
      for (long idx = 0; idx < transferred * 2; idx++)
        reduced[idx] =
            std::clamp<long>(lrint(samples[idx] / 65536.), -32768, 32767);
      if (replay) {
        require(fwrite(reduced.data(), 4, transferred, spool.get()) ==
                    size_t(transferred),
                "replay spool failed");
        if (window.feed(reduced.data(), transferred))
          total = done + transferred;
      } else
        writer->pcm(reduced.data(), transferred);
    }
    done += transferred;
  }
  if (playback) {
    int result = snd_pcm_drain(raw);
    if (result != -EAGAIN)
      check(result);
    snd_pcm_status_t *status = nullptr;
    snd_pcm_status_alloca(&status);
    for (;;) {
      check(snd_pcm_status(raw, status));
      auto state = snd_pcm_status_get_state(status);
      if (state == SND_PCM_STATE_SETUP) {
        snd_pcm_sframes_t pending = 0;
        if (snd_pcm_delay(raw, &pending) >= 0)
          require(!pending, "pending audio after drain");
        break;
      }
      require(state == SND_PCM_STATE_DRAINING, "unexpected ALSA drain state");
      require(Steady::now() < deadline, "hardware drain timeout");
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
  } else {
    check(snd_pcm_drop(raw));
    if (replay) {
      spool.reset();
      salvage_replay(path.parent_path());
      require(window.complete(), "start or end marker timed out");
    } else
      writer->finish();
  }
  std::cout << Json({{"hardware_frames", done},
                     {"direction", playback ? "playback" : "capture"},
                     {"xruns", 0}})
                   .dump()
            << '\n';
}
} // namespace ea
