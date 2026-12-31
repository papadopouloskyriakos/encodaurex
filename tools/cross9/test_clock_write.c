/* Limit fault injection to the selected test process and descriptor. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static atomic_uint calls;

unsigned cross9_test_write_calls(void) {
    return atomic_load(&calls);
}

int clock_gettime(clockid_t id, struct timespec *tp) {
    int (*actual)(clockid_t, struct timespec *) = dlsym(RTLD_NEXT, "clock_gettime");
    const char *gate = getenv("CROSS9_TEST_CLOCK_GATE");
    static _Thread_local int passed;
    if (!passed && gate && id == CLOCK_MONOTONIC) {
        char name[16] = {0}, token;
        pthread_getname_np(pthread_self(), name, sizeof(name));
        if (!strcmp(name, "cross9-primary") ||
            (!strcmp(name, "cross9-standby") && getenv("CROSS9_TEST_GATE_BOTH"))) {
            ssize_t n;
            do { n = read(atoi(gate), &token, 1); } while (n < 0 && errno == EINTR);
            passed = 1;
        }
    }
    return actual(id, tp);
}

ssize_t pwrite64(int fd, const void *buf, size_t size, off64_t offset) {
    ssize_t (*actual)(int, const void *, size_t, off64_t) = dlsym(RTLD_NEXT, "pwrite64");
    const char *target = getenv("CROSS9_TEST_WRITE_FD");
    const char *mode = getenv("CROSS9_TEST_WRITE_MODE");
    if (!target || fd != atoi(target) || !mode) return actual(fd, buf, size, offset);
    atomic_fetch_add(&calls, 1);
    if (!strcmp(mode, "count")) return actual(fd, buf, size, offset);
    if (!strcmp(mode, "short")) return actual(fd, buf, size - 1, offset);
    ssize_t rc = actual(fd, buf, size, offset);
    struct timespec delay = {.tv_nsec = 35000000};
    nanosleep(&delay, NULL);
    return rc;
}
