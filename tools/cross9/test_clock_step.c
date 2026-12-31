/* Test-only interposition for one subprocess. Leave system clocks untouched. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

int clock_gettime(clockid_t id, struct timespec *t) {
    static int (*actual)(clockid_t, struct timespec *);
    if (!actual) actual = dlsym(RTLD_NEXT, "clock_gettime");
    int rc = actual(id, t);
    if (rc == 0 && id == CLOCK_REALTIME && getenv("CROSS9_TEST_SHIFT"))
        t->tv_sec++;
    return rc;
}

ssize_t read(int fd, void *buf, size_t bytes) {
    static ssize_t (*actual)(int, void *, size_t);
    if (!actual) actual = dlsym(RTLD_NEXT, "read");
    const char *timer = getenv("CROSS9_TEST_CANCELED_FD");
    if (timer && fd == atoi(timer)) {
        errno = ECANCELED;
        return -1;
    }
    return actual(fd, buf, bytes);
}
