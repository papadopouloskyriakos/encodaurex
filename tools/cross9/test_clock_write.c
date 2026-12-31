/* Limit fault injection to the selected test process and descriptor. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

ssize_t pwrite64(int fd, const void *buf, size_t size, off64_t offset) {
    ssize_t (*actual)(int, const void *, size_t, off64_t) = dlsym(RTLD_NEXT, "pwrite64");
    const char *target = getenv("CROSS9_TEST_WRITE_FD");
    const char *mode = getenv("CROSS9_TEST_WRITE_MODE");
    if (!target || fd != atoi(target) || !mode) return actual(fd, buf, size, offset);
    if (!strcmp(mode, "short")) return actual(fd, buf, size - 1, offset);
    ssize_t rc = actual(fd, buf, size, offset);
    struct timespec delay = {.tv_nsec = 35000000};
    nanosleep(&delay, NULL);
    return rc;
}
