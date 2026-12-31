/* Direct interleaved S32 capture. The board supervisor owns the guard and
 * Audio1 lease. */
#define _GNU_SOURCE
#include <alsa/asoundlib.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum {
  rate = 48000,
  period = 2048,
  dma_frames = 16384,
  capacity = 131072,
  frame_bytes = 8
};
#define MAX_FRAMES (UINT64_C(48000) * 2340)
struct shared {
  _Atomic uint64_t queued, committed;
  _Atomic bool ended;
  _Atomic int write_error;
  _Atomic uint64_t *counter;
  int raw;
  bool challenge;
  uint64_t max_write_us, challenge_us, challenge_drain;
  int32_t samples[capacity][2];
};
static struct shared pipebuf;
static int32_t scratch[period][2];
static volatile sig_atomic_t stopping;
static void on_stop(int sig) {
  (void)sig;
  stopping = 1;
}
static int64_t usec(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}
static int write_all(int fd, const void *data, size_t n) {
  const char *p = data;
  while (n) {
    ssize_t wrote = write(fd, p, n);
    if (wrote < 0 && errno == EINTR)
      continue;
    if (wrote <= 0)
      return wrote ? errno : EIO;
    p += wrote;
    n -= (size_t)wrote;
  }
  return 0;
}
static void sleep_ns(long ns) {
  struct timespec rem = {.tv_nsec = ns};
  while (nanosleep(&rem, &rem) < 0 && errno == EINTR) {
  }
}
static void *persist(void *v) {
  struct shared *s = v;
  uint64_t done = 0;
  for (;;) {
    /* Observe the end flag before the producer index so the final span drains.
     */
    bool end = atomic_load_explicit(&s->ended, memory_order_acquire);
    uint64_t ready =
        atomic_load_explicit(&s->queued, memory_order_acquire) - done;
    if (!ready) {
      if (end)
        break;
      sleep_ns(2000000);
      continue;
    }
    if (s->challenge && !s->challenge_us && done >= rate * 5) {
      int64_t before = usec();
      const uint64_t prior = atomic_load(&s->queued);
      sleep_ns(456000000);
      s->challenge_us = (uint64_t)(usec() - before);
      s->challenge_drain = atomic_load(&s->queued) - prior;
    }
    size_t pos = done % capacity,
           count = ready < capacity - pos ? (size_t)ready : capacity - pos;
    int64_t before = usec();
    int err = write_all(s->raw, s->samples[pos], count * frame_bytes);
    uint64_t elapsed = (uint64_t)(usec() - before);
    if (elapsed > s->max_write_us)
      s->max_write_us = elapsed;
    if (err) {
      atomic_store(&s->write_error, err);
      break;
    }
    done += count;
    atomic_store_explicit(s->counter, done, memory_order_relaxed);
    atomic_store_explicit(&s->committed, done, memory_order_release);
  }
  return NULL;
}
static bool line(const char *path, char *out, size_t n) {
  FILE *f = fopen(path, "r");
  if (!f)
    return false;
  bool ok = fgets(out, n, f) != NULL;
  fclose(f);
  if (ok)
    out[strcspn(out, "\r\n")] = 0;
  return ok;
}
static bool guarded(pid_t parent) {
  char armed[100], ready[100], owner[32], pid[32], play[64];
  struct stat a, b;
  snprintf(pid, sizeof pid, "%d", parent);
  return geteuid() != 0 &&
         line("/run/encodaurex-bench-guard/armed", armed, sizeof armed) &&
         strlen(armed) == 36 &&
         line("/run/encodaurex-bench-guard/ready", ready, sizeof ready) &&
         !strcmp(armed, ready) && !fstat(8, &a) &&
         !stat("/run/encodaurex-bench-guard/lock", &b) &&
         a.st_ino == b.st_ino && a.st_dev == b.st_dev &&
         line("supervisor.pid", owner, sizeof owner) && !strcmp(owner, pid) &&
         line("/proc/asound/V3/pcm0p/sub0/status", play, sizeof play) &&
         !strcmp(play, "closed");
}
static int open_counter(const char *raw) {
  char name[4096];
  if (strlen(raw) + 7 >= sizeof name)
    return EINVAL;
  strcpy(name, raw);
  char *slash = strrchr(name, '/');
  if (!slash || strcmp(slash + 1, "primary.wav"))
    return EINVAL;
  strcpy(slash + 1, "frames");
  int fd = open(name, O_RDWR | O_NOFOLLOW | O_CLOEXEC);
  struct stat st;
  if (fd < 0)
    return errno;
  if (fstat(fd, &st) || st.st_uid != geteuid() || st.st_size != 8 ||
      !S_ISREG(st.st_mode)) {
    close(fd);
    return EINVAL;
  }
  pipebuf.counter = mmap(NULL, 8, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  close(fd);
  if (pipebuf.counter == MAP_FAILED)
    return errno;
  if (!atomic_is_lock_free(pipebuf.counter) ||
      !atomic_is_lock_free(&pipebuf.queued) ||
      atomic_load(pipebuf.counter) != 0)
    return EINVAL;
  return 0;
}
static void wav_header(uint8_t h[44], uint32_t frames) {
#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "S32_LE capture requires a little-endian target"
#endif
  memcpy(h, "RIFF    WAVEfmt ", 16);
  uint32_t len = frames * 8, riff = len + 36, fmt = 16, hz = rate,
           speed = rate * 8;
  uint16_t pcm = 1, ch = 2, stride = 8, bits = 32;
  memcpy(h + 4, &riff, 4);
  memcpy(h + 16, &fmt, 4);
  memcpy(h + 20, &pcm, 2);
  memcpy(h + 22, &ch, 2);
  memcpy(h + 24, &hz, 4);
  memcpy(h + 28, &speed, 4);
  memcpy(h + 32, &stride, 2);
  memcpy(h + 34, &bits, 2);
  memcpy(h + 36, "data", 4);
  memcpy(h + 40, &len, 4);
}

// Seal the board WAV with the measured size after the ADC and guard have
// closed.
static int finalize(void) {
  struct stat st;
  int input = open("capture.part", O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
  if (input < 0 || fstat(input, &st) || !S_ISREG(st.st_mode) ||
      st.st_size < 44 || (st.st_size - 44) % 8 ||
      (uint64_t)(st.st_size - 44) / 8 > MAX_FRAMES)
    return 1;
  uint8_t header[44], expected[44];
  wav_header(expected, MAX_FRAMES);
  if (read(input, header, sizeof header) != (ssize_t)sizeof header ||
      memcmp(header, expected, sizeof header))
    return 1;
  int out = open("capture.building",
                 O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
  if (out < 0)
    return 1;
  wav_header(header, (uint32_t)((st.st_size - 44) / 8));
  int err = write_all(out, header, sizeof header);
  uint8_t buf[65536];
  off_t remaining = st.st_size - 44;
  while (!err && remaining > 0) {
    size_t requested =
        remaining < (off_t)sizeof buf ? (size_t)remaining : sizeof buf;
    ssize_t n = read(input, buf, requested);
    if (n < 0 && errno == EINTR)
      continue;
    if (n <= 0) {
      err = EIO;
      break;
    }
    err = write_all(out, buf, (size_t)n);
    remaining -= n;
  }
  if (read(input, buf, 1) != 0 || fdatasync(out) || close(input))
    err = EIO;
  if (close(out))
    err = EIO;
  if (err || link("capture.building", "capture.wav"))
    return 1;
  return unlink("capture.building") != 0;
}
#define SET(call)                                                              \
  do {                                                                         \
    int e = (call);                                                            \
    if (e < 0) {                                                               \
      fprintf(stderr, "%s: %s\n", #call, snd_strerror(e));                     \
      goto cleanup;                                                            \
    }                                                                          \
  } while (0)
int main(int argc, char **argv) {
  umask(077);
  if (argc == 2 && !strcmp(argv[1], "finalize"))
    return finalize();
  if (argc != 4 || (strcmp(argv[1], "live") && strcmp(argv[1], "fixture")))
    return 64;
  bool live = !strcmp(argv[1], "live"), fail_fixture = !strcmp(argv[3], "xrun");
  pipebuf.challenge = !strcmp(argv[3], "writer-delay");
  if (strcmp(argv[3], "normal") && !pipebuf.challenge &&
      !(fail_fixture && !live))
    return 64;
  pid_t parent = getppid();
  if (parent <= 1 || prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid() != parent ||
      (live && !guarded(parent)))
    return 65;
  if (live && pipebuf.challenge)
    return 65;
  signal(SIGUSR1, on_stop);
  uint64_t target = MAX_FRAMES;
  if (!live) {
    struct stat st;
    if (stat("input.s32", &st) || !S_ISREG(st.st_mode) || st.st_size % 8 ||
        st.st_size <= 0 || (uint64_t)st.st_size / 8 > target)
      return 65;
    target = (uint64_t)st.st_size / 8;
  }
  if (open_counter(argv[2])) {
    fputs("invalid progress counter\n", stderr);
    return 1;
  }
  pipebuf.raw =
      open(argv[2], O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
  if (pipebuf.raw < 0) {
    perror("primary");
    return 1;
  }
  uint8_t header[44];
  wav_header(header, MAX_FRAMES);
  int header_error = write_all(pipebuf.raw, header, sizeof header);
  if (header_error) {
    fprintf(stderr, "primary header: %s\n", strerror(header_error));
    close(pipebuf.raw);
    return 1;
  }
  int result = 1;
  snd_pcm_t *pcm = NULL;
  snd_config_t *config = NULL;
  snd_pcm_hw_params_t *hw;
  snd_pcm_hw_params_alloca(&hw);
  snd_pcm_sw_params_t *sw;
  snd_pcm_sw_params_alloca(&sw);
  if (live) {
    SET(snd_pcm_open(&pcm, "hw:V3,0", SND_PCM_STREAM_CAPTURE,
                     SND_PCM_NONBLOCK));
  } else {
    const char *cfg = "pcm.side { type file slave.pcm { type null } file "
                      "\"/dev/null\" infile \"input.s32\" format raw }";
    SET(snd_config_load_string(&config, cfg, strlen(cfg)));
    SET(snd_pcm_open_lconf(&pcm, "side", SND_PCM_STREAM_CAPTURE,
                           SND_PCM_NONBLOCK, config));
  }
  SET(snd_pcm_hw_params_any(pcm, hw));
  SET(snd_pcm_hw_params_set_access(pcm, hw, SND_PCM_ACCESS_RW_INTERLEAVED));
  SET(snd_pcm_hw_params_set_format(pcm, hw, SND_PCM_FORMAT_S32_LE));
  SET(snd_pcm_hw_params_set_channels(pcm, hw, 2));
  SET(snd_pcm_hw_params_set_rate(pcm, hw, rate, 0));
  SET(snd_pcm_hw_params_set_period_size(pcm, hw, period, 0));
  SET(snd_pcm_hw_params_set_buffer_size(pcm, hw, dma_frames));
  SET(snd_pcm_hw_params(pcm, hw));
  snd_pcm_uframes_t actual_ring = 0, actual_period = 0;
  SET(snd_pcm_get_params(pcm, &actual_ring, &actual_period));
  if (actual_ring != dma_frames || actual_period != period)
    goto cleanup;
  SET(snd_pcm_sw_params_current(pcm, sw));
  SET(snd_pcm_sw_params_set_avail_min(pcm, sw, period));
  SET(snd_pcm_sw_params(pcm, sw));
  pthread_t writer;
  pthread_attr_t attrs;
  if (pthread_attr_init(&attrs))
    goto cleanup;
  if (pthread_attr_setstacksize(&attrs, 128 * 1024) ||
      pthread_create(&writer, &attrs, persist, &pipebuf))
    goto cleanup;
  pthread_attr_destroy(&attrs);
  if (mlockall(MCL_CURRENT | MCL_FUTURE)) {
    perror("lock capture working set");
    goto finish_writer;
  }
  struct rusage r0, r1;
  getrusage(RUSAGE_THREAD, &r0);
  fprintf(stderr,
          "locked=1 scheduler=%d period=%lu buffer=%lu avail_min=%d "
          "queue_frames=%d rate=48000 format=S32_LE channels=2\n",
          sched_getscheduler(0), actual_period, actual_ring, period, capacity);
  if (snd_pcm_start(pcm) < 0)
    goto finish_writer;
  uint64_t done = 0, max_gap = 0, max_success_gap = 0, peak_queue = 0,
           max_avail = 0, max_wait = 0, max_read = 0;
  uint64_t slow_frame = 0, successful_reads = 0;
  int err = 0;
  const char *op = "read";
  int64_t begin = usec(), last = begin, last_success = begin;
  while (done < target && !stopping) {
    int64_t now = usec();
    uint64_t gap = (uint64_t)(now - last);
    last = now;
    if (gap > max_gap) {
      max_gap = gap;
      slow_frame = done;
    }
    if (now - begin > 2345LL * 1000000) {
      err = -ETIMEDOUT;
      break;
    }
    if (atomic_load(&pipebuf.write_error)) {
      op = "persist";
      err = -atomic_load(&pipebuf.write_error);
      break;
    }
    snd_pcm_sframes_t available = snd_pcm_avail_update(pcm);
    if (available < 0) {
      op = "avail";
      err = (int)available;
      break;
    }
    if ((uint64_t)available > max_avail)
      max_avail = (uint64_t)available;
    size_t ask = (size_t)(target - done < period ? target - done : period);
    now = usec();
    snd_pcm_sframes_t n = snd_pcm_readi(pcm, scratch, ask);
    uint64_t took = (uint64_t)(usec() - now);
    if (took > max_read)
      max_read = took;
    if (fail_fixture && done >= rate)
      n = -EPIPE;
    if (n == -EAGAIN || !n) {
      now = usec();
      int rc = snd_pcm_wait(pcm, 100);
      took = (uint64_t)(usec() - now);
      if (took > max_wait)
        max_wait = took;
      if (rc < 0 && rc != -EINTR) {
        op = "wait";
        err = rc;
        break;
      }
      continue;
    }
    if (n == -EINTR)
      continue;
    if (n < 0) {
      op = "readi";
      err = (int)n;
      break;
    }
    now = usec();
    took = (uint64_t)(now - last_success);
    last_success = now;
    if (took > max_success_gap)
      max_success_gap = took;
    successful_reads++;
    uint64_t in_use =
        done - atomic_load_explicit(&pipebuf.committed, memory_order_acquire);
    if (in_use + (uint64_t)n > capacity) {
      op = "writer-queue-full";
      err = -ENOBUFS;
      break;
    }
    size_t pos = done % capacity,
           first = (size_t)n < capacity - pos ? (size_t)n : capacity - pos;
    memcpy(pipebuf.samples[pos], scratch, first * frame_bytes);
    if (first < (size_t)n)
      memcpy(pipebuf.samples, scratch[first],
             ((size_t)n - first) * frame_bytes);
    done += (uint64_t)n;
    atomic_store_explicit(&pipebuf.queued, done, memory_order_release);
    if (in_use + (uint64_t)n > peak_queue)
      peak_queue = in_use + (uint64_t)n;
    if (!live) {
      int64_t until = begin + (int64_t)(done * 1000000 / rate);
      int64_t delay = until - usec();
      if (delay > 0)
        sleep_ns(delay * 1000);
    }
  }
  if (live && !stopping && done == target && !err) {
    op = "capture-limit";
    err = -ETIMEDOUT;
  }
  if (!err && snd_pcm_state(pcm) == SND_PCM_STATE_XRUN)
    err = -EPIPE;
  if (!err) {
    int rc = (int)snd_pcm_avail_update(pcm);
    if (rc < 0)
      err = rc;
  }
  int drop = snd_pcm_drop(pcm);
  if (!err && drop < 0)
    err = drop;
  getrusage(RUSAGE_THREAD, &r1);
  fprintf(stderr,
          "adc_frames=%" PRIu64 " max_loop_gap_us=%" PRIu64 " at_frame=%" PRIu64
          " max_success_gap_us=%" PRIu64 " max_sampled_avail=%" PRIu64
          " queue_peak_frames=%" PRIu64 " max_wait_us=%" PRIu64
          " max_read_us=%" PRIu64 " successful_reads=%" PRIu64
          " major_faults=%ld minor_faults=%ld involuntary_switches=%ld\n",
          done, max_gap, slow_frame, max_success_gap, max_avail, peak_queue,
          max_wait, max_read, successful_reads, r1.ru_majflt - r0.ru_majflt,
          r1.ru_minflt - r0.ru_minflt, r1.ru_nivcsw - r0.ru_nivcsw);
  if (err)
    fprintf(stderr, "fatal operation=%s errno=%d error=%s\n", op, err,
            snd_strerror(err));
  result = err ? 1 : 0;
finish_writer:
  atomic_store_explicit(&pipebuf.ended, true, memory_order_release);
  pthread_join(writer, NULL);
  if (atomic_load(&pipebuf.write_error) ||
      atomic_load(&pipebuf.queued) != atomic_load(&pipebuf.committed))
    result = 1;
  if (fdatasync(pipebuf.raw)) {
    perror("primary fdatasync");
    result = 1;
  }
  fprintf(stderr,
          "persisted=%" PRIu64 " max_write_us=%" PRIu64
          " injected_writer_delay_us=%" PRIu64
          " adc_frames_during_delay=%" PRIu64 "\n",
          atomic_load(&pipebuf.committed), pipebuf.max_write_us,
          pipebuf.challenge_us, pipebuf.challenge_drain);
  if (!result)
    printf("transferred=%" PRIu64 " xruns=0\n",
           atomic_load(&pipebuf.committed));
  munlockall();
cleanup:
  if (pcm)
    snd_pcm_close(pcm);
  if (config)
    snd_config_delete(config);
  if (close(pipebuf.raw)) {
    perror("primary close");
    result = 1;
  }
  return result;
}
