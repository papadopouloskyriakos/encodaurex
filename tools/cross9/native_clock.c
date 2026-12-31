/* Pace queued PCM writes independently of Python and the backing WAV. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum { WINDOW = 25, PERIOD_BYTES = 480 * 4, STANDBY_DELAY_MS = 2 };
static const int64_t billion = 1000000000;

struct period {
    int64_t deadline, offset, wake, accepted;
    unsigned size;
    int used_standby;
    char pcm[PERIOD_BYTES];
};

struct clock_thread {
    struct pcm_writer *writer;
    pthread_t id;
    int standby;
    int64_t cpu_ns;
};

struct pcm_writer {
    struct clock_thread primary, standby;
    int standby_started;
    pthread_mutex_t mutex;
    pthread_cond_t changed;
    int file, closing, error;
    int64_t lead;
    uint64_t submitted, written, collected;
    struct period slots[WINDOW];
};

static int64_t nanoseconds(struct timespec ts) {
    return ts.tv_sec * billion + ts.tv_nsec;
}

static int wait_until(int64_t target, int64_t lead) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return errno;
    int64_t start = target - lead;
    if (start > nanoseconds(now)) {
        struct timespec alarm = {.tv_sec = start / billion, .tv_nsec = start % billion};
        int rc;
        do { rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &alarm, NULL); }
        while (rc == EINTR);
        if (rc) return rc;
    }
    while (nanoseconds(now) < target)
        if (clock_gettime(CLOCK_MONOTONIC, &now)) return errno;
    return 0;
}

static int write_period(int fd, struct period *p) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return errno;
    p->wake = nanoseconds(now);
    if (p->wake < p->deadline) return EPROTO;
    ssize_t bytes;
    do { bytes = pwrite(fd, p->pcm, p->size, p->offset); }
    while (bytes < 0 && errno == EINTR);
    if (bytes < 0) return errno;
    if ((unsigned)bytes != p->size) return EIO;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return errno;
    p->accepted = nanoseconds(now);
    return 0;
}

static void *write_queued(void *arg) {
    struct clock_thread *thread = arg;
    struct pcm_writer *writer = thread->writer;
    pthread_setname_np(pthread_self(), thread->standby ? "cross9-standby" : "cross9-primary");
    pthread_mutex_lock(&writer->mutex);
    for (;;) {
        while (writer->written == writer->submitted && !writer->closing && !writer->error)
            pthread_cond_wait(&writer->changed, &writer->mutex);
        if (writer->written == writer->submitted || writer->error) break;
        uint64_t seq = writer->written;
        struct period *p = &writer->slots[seq % WINDOW];
        int64_t target = p->deadline;
        if (thread->standby) target += STANDBY_DELAY_MS * INT64_C(1000000);
        pthread_mutex_unlock(&writer->mutex);
        int err = wait_until(target, thread->standby ? 0 : writer->lead);
        pthread_mutex_lock(&writer->mutex);
        /* The other thread may already have written and recycled this slot. */
        if (writer->written != seq || writer->error) continue;
        if (!err) err = write_period(writer->file, p);
        if (err) {
            writer->error = err;
            pthread_cond_broadcast(&writer->changed);
            break;
        }
        p->used_standby = thread->standby;
        writer->written++;
        pthread_cond_broadcast(&writer->changed);
    }
    struct timespec cpu;
    if (!clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu)) thread->cpu_ns = nanoseconds(cpu);
    pthread_mutex_unlock(&writer->mutex);
    return NULL;
}

int cross9_writer_open(int fd, int lead_ms, struct pcm_writer **out) {
    if (lead_ms < 0 || lead_ms > 10) return -EINVAL;
    struct pcm_writer *writer = calloc(1, sizeof(*writer));
    if (!writer) return -ENOMEM;
    writer->file = fd;
    writer->lead = lead_ms * INT64_C(1000000);
    int rc = pthread_mutex_init(&writer->mutex, NULL);
    if (rc) goto free_writer;
    rc = pthread_cond_init(&writer->changed, NULL);
    if (rc) goto destroy_mutex;
    writer->primary.writer = writer;
    rc = pthread_create(&writer->primary.id, NULL, write_queued, &writer->primary);
    if (rc) goto destroy_cond;
    *out = writer;
    return WINDOW;
destroy_cond:
    pthread_cond_destroy(&writer->changed);
destroy_mutex:
    pthread_mutex_destroy(&writer->mutex);
free_writer:
    free(writer);
    return -rc;
}

/* Called by the sole producer before any PCM is submitted. */
int cross9_writer_add_standby(struct pcm_writer *writer) {
    if (writer->standby_started || writer->submitted) return -EINVAL;
    writer->standby.writer = writer;
    writer->standby.standby = 1;
    int rc = pthread_create(&writer->standby.id, NULL, write_queued, &writer->standby);
    if (rc) return -rc;
    writer->standby_started = 1;
    return STANDBY_DELAY_MS;
}

int cross9_writer_put(struct pcm_writer *writer, uint64_t seq, int64_t deadline,
                     int64_t offset, const void *pcm, unsigned size) {
    if (size == 0 || size > PERIOD_BYTES || size % 4 || offset < 0 ||
        deadline < 0 || deadline > INT64_MAX - STANDBY_DELAY_MS * INT64_C(1000000)) return -EINVAL;
    pthread_mutex_lock(&writer->mutex);
    int err = writer->error;
    if (!err && (seq != writer->submitted || writer->closing)) err = EINVAL;
    if (!err && writer->submitted - writer->collected >= WINDOW) err = ENOSPC;
    if (!err) {
        struct period *p = &writer->slots[seq % WINDOW];
        p->size = size;
        p->deadline = deadline;
        p->offset = offset;
        memcpy(p->pcm, pcm, size);
        writer->submitted++;
        pthread_cond_broadcast(&writer->changed);
    }
    pthread_mutex_unlock(&writer->mutex);
    return -err;
}

int cross9_writer_take(struct pcm_writer *writer, uint64_t seq, int64_t *wake, int64_t *accepted) {
    pthread_mutex_lock(&writer->mutex);
    int err = 0;
    int standby = 0;
    if (seq != writer->collected || seq >= writer->submitted) err = EINVAL;
    else {
        while (seq >= writer->written && !writer->error)
            pthread_cond_wait(&writer->changed, &writer->mutex);
        if (seq >= writer->written) err = writer->error;
        else {
            const struct period *p = &writer->slots[seq % WINDOW];
            *wake = p->wake;
            *accepted = p->accepted;
            standby = p->used_standby;
            writer->collected++;
        }
    }
    pthread_mutex_unlock(&writer->mutex);
    return err ? -err : standby;
}

int64_t cross9_writer_close(struct pcm_writer *writer) {
    pthread_mutex_lock(&writer->mutex);
    writer->closing = 1;
    pthread_cond_broadcast(&writer->changed);
    pthread_mutex_unlock(&writer->mutex);
    pthread_join(writer->primary.id, NULL);
    if (writer->standby_started) pthread_join(writer->standby.id, NULL);
    int64_t cpu = writer->primary.cpu_ns + writer->standby.cpu_ns;
    pthread_cond_destroy(&writer->changed);
    pthread_mutex_destroy(&writer->mutex);
    free(writer);
    return cpu;
}
