/* Submit small PCM writes on absolute monotonic timers. The two kernel socket
 * timestamps bracket each write, even if the collecting process is descheduled. */
#define _GNU_SOURCE
#include <errno.h>
#include <liburing.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

enum { WINDOW = 25, PERIOD_BYTES = 480 * 4, STEPS = 4 };
static const int64_t billion = 1000000000;

struct offset_range { int64_t low, high; };
struct period {
    uint64_t marker[2];
    int64_t deadline, stamps[2], write_seen;
    struct offset_range offset;
    struct __kernel_timespec timer;
    unsigned bytes, completed, marked;
    char pcm[PERIOD_BYTES];
};
struct clock_queue {
    struct io_uring ring;
    int file, pair[2], wall_timer;
    unsigned outstanding;
    uint64_t next, oldest, invalid_stamps_until;
    struct period slots[WINDOW];
};

static int64_t nanos(struct timespec t) { return t.tv_sec * billion + t.tv_nsec; }

static int sample_offset(struct offset_range *range) {
    struct timespec before, wall, after;
    if (clock_gettime(CLOCK_MONOTONIC, &before) || clock_gettime(CLOCK_REALTIME, &wall) ||
        clock_gettime(CLOCK_MONOTONIC, &after)) return -errno;
    range->low = nanos(wall) - nanos(after);
    range->high = nanos(wall) - nanos(before);
    return 0;
}

static int arm_step_detector(int fd) {
    struct itimerspec alarm = {.it_value = {.tv_sec = INT64_C(4102444800)}};
    if (timerfd_settime(fd, TFD_TIMER_ABSTIME | TFD_TIMER_CANCEL_ON_SET, &alarm, NULL))
        return -errno;
    return 0;
}

int cross9_clock_open(int file, struct clock_queue **out) {
    struct clock_queue *q = calloc(1, sizeof(*q));
    if (!q) return -ENOMEM;
    q->file = file;
    int rc = io_uring_queue_init(WINDOW * STEPS, &q->ring, 0);
    if (rc < 0) goto no_ring;
    if (socketpair(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0, q->pair)) {
        rc = -errno;
        goto no_pair;
    }
    int on = 1;
    if (setsockopt(q->pair[1], SOL_SOCKET, SO_TIMESTAMPNS, &on, sizeof(on))) {
        rc = -errno;
        goto no_timer;
    }
    q->wall_timer = timerfd_create(CLOCK_REALTIME, TFD_NONBLOCK | TFD_CLOEXEC);
    if (q->wall_timer < 0) {
        rc = -errno;
        goto no_timer;
    }
    /* Socket timestamps are realtime. Reject a discontinuous clock change even
     * if an operator steps the clock twice between submission and collection. */
    rc = arm_step_detector(q->wall_timer);
    if (rc < 0) {
        close(q->wall_timer);
        goto no_timer;
    }
    *out = q;
    return WINDOW;
no_timer:
    close(q->pair[0]);
    close(q->pair[1]);
no_pair:
    io_uring_queue_exit(&q->ring);
no_ring:
    free(q);
    return rc;
}

int cross9_clock_put(struct clock_queue *q, uint64_t seq, int64_t deadline,
                    int64_t offset, const void *data, unsigned bytes) {
    if (seq != q->next || q->next - q->oldest >= WINDOW || bytes == 0 ||
        bytes > PERIOD_BYTES || bytes % 4 || offset < 0 || deadline < 0) return -EINVAL;
    if (io_uring_sq_space_left(&q->ring) < STEPS) return -ENOSPC;
    struct period *p = &q->slots[seq % WINDOW];
    p->bytes = bytes;
    p->deadline = deadline;
    p->completed = p->marked = 0;
    int rc = sample_offset(&p->offset);
    if (rc < 0) return rc;
    memcpy(p->pcm, data, bytes);
    p->timer.tv_sec = deadline / billion;
    p->timer.tv_nsec = deadline % billion;
    p->marker[0] = 2 * seq;
    p->marker[1] = 2 * seq + 1;

    struct io_uring_sqe *s = io_uring_get_sqe(&q->ring);
    io_uring_prep_timeout(s, &p->timer, 0, IORING_TIMEOUT_ABS | IORING_TIMEOUT_ETIME_SUCCESS);
    s->flags = IOSQE_IO_LINK;
    s->user_data = STEPS * seq;
    s = io_uring_get_sqe(&q->ring);
    io_uring_prep_send(s, q->pair[0], &p->marker[0], sizeof(uint64_t), MSG_DONTWAIT);
    s->flags = IOSQE_IO_LINK;
    s->user_data = STEPS * seq + 1;
    s = io_uring_get_sqe(&q->ring);
    io_uring_prep_write(s, q->file, p->pcm, bytes, offset);
    s->flags = IOSQE_IO_LINK;
    s->user_data = STEPS * seq + 2;
    s = io_uring_get_sqe(&q->ring);
    io_uring_prep_send(s, q->pair[0], &p->marker[1], sizeof(uint64_t), MSG_DONTWAIT);
    s->user_data = STEPS * seq + 3;
    q->next++;
    do {
        rc = io_uring_submit(&q->ring);
        if (rc > 0) q->outstanding += (unsigned)rc;
    } while (rc == -EINTR || (rc > 0 && io_uring_sq_ready(&q->ring)));
    return rc > 0 ? 0 : rc < 0 ? rc : -EIO;
}

static int take_completion(struct clock_queue *q) {
    struct io_uring_cqe *c;
    int rc;
    do { rc = io_uring_wait_cqe(&q->ring, &c); } while (rc == -EINTR);
    if (rc < 0) return rc;
    uint64_t seq = c->user_data / STEPS;
    unsigned step = c->user_data % STEPS;
    int res = c->res;
    io_uring_cqe_seen(&q->ring, c);
    q->outstanding--;
    if (seq < q->oldest || seq >= q->next) return -EPROTO;
    struct period *p = &q->slots[seq % WINDOW];
    if (p->completed & (1u << step)) return -EPROTO;
    p->completed |= 1u << step;
    int expected = step == 0 ? -ETIME : step == 2 ? (int)p->bytes : (int)sizeof(uint64_t);
    if (res != expected) return res < 0 ? res : -EIO;
    if (step == 2) {
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now)) return -errno;
        p->write_seen = nanos(now);
    }
    return 0;
}

static int take_stamp(struct clock_queue *q) {
    uint64_t id;
    struct iovec io = {.iov_base = &id, .iov_len = sizeof(id)};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(struct timespec))]; } ancillary;
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1,
                         .msg_control = ancillary.bytes, .msg_controllen = sizeof(ancillary.bytes)};
    ssize_t got;
    do { got = recvmsg(q->pair[1], &msg, MSG_DONTWAIT); } while (got < 0 && errno == EINTR);
    if (got < 0) return -errno;
    if (got != sizeof(id) || (msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC))) return -EPROTO;
    uint64_t seq = id / 2;
    if (seq < q->oldest || seq >= q->next) return -EPROTO;
    struct period *p = &q->slots[seq % WINDOW];
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!c || c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_TIMESTAMPNS ||
        c->cmsg_len != CMSG_LEN(sizeof(struct timespec)) || (p->marked & (1u << (id % 2)))) return -EPROTO;
    struct timespec stamp;
    memcpy(&stamp, CMSG_DATA(c), sizeof(stamp));
    p->stamps[id % 2] = nanos(stamp);
    p->marked |= 1u << (id % 2);
    return 0;
}

int cross9_clock_take(struct clock_queue *q, uint64_t seq, int64_t *wake, int64_t *accepted) {
    if (seq != q->oldest || seq >= q->next) return -EINVAL;
    struct period *p = &q->slots[seq % WINDOW];
    int rc;
    while (p->completed != (1u << STEPS) - 1) {
        if ((rc = take_completion(q)) < 0) return rc;
    }
    while (p->marked != 3) {
        if ((rc = take_stamp(q)) < 0) return rc;
    }
    struct offset_range after;
    if ((rc = sample_offset(&after)) < 0) return rc;
    uint64_t expired;
    ssize_t size;
    do { size = read(q->wall_timer, &expired, sizeof(expired)); } while (size < 0 && errno == EINTR);
    if (size >= 0 || errno == ECANCELED) {
        /* Even two clock steps that cancel out can invalidate queued stamps. */
        q->invalid_stamps_until = q->next;
        if ((rc = arm_step_detector(q->wall_timer)) < 0) return rc;
    } else if (errno != EAGAIN) {
        return -errno;
    }
    int64_t low = after.low > p->offset.low ? after.low : p->offset.low;
    int64_t high = after.high < p->offset.high ? after.high : p->offset.high;
    /* The lower offset gives an upper bound on both monotonic event times. */
    *wake = p->stamps[0] - low;
    *accepted = p->stamps[1] - low;
    if (p->write_seen < p->deadline) return -EPROTO;
    if (seq >= q->invalid_stamps_until && low <= high &&
        *wake >= p->deadline && *accepted >= *wake && p->write_seen >= *wake) {
        /* Both observations independently prove that the complete write
         * returned. A delayed trailing datagram need not hide an earlier CQE. */
        if (p->write_seen < *accepted) *accepted = p->write_seen;
        q->oldest++;
        return 0;
    }
    /* The verified write CQE also bounds its preceding timer and send. */
    *accepted = *wake = p->write_seen;
    q->oldest++;
    return 1;
}

void cross9_clock_close(struct clock_queue *q) {
    /* Error paths can still have short, already submitted timers and writes. */
    while (q->outstanding) {
        struct io_uring_cqe *event;
        int rc = io_uring_wait_cqe(&q->ring, &event);
        if (rc == -EINTR) continue;
        if (rc < 0) break;
        io_uring_cqe_seen(&q->ring, event);
        q->outstanding--;
    }
    io_uring_queue_exit(&q->ring);
    close(q->pair[0]);
    close(q->pair[1]);
    close(q->wall_timer);
    /* If the kernel ring itself failed, keep its buffers valid until the
     * isolated clock process exits. */
    if (!q->outstanding) free(q);
}
