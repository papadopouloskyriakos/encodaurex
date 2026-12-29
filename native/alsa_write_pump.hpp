#pragma once
#include <cerrno>
#include <cstddef>
#include <stdexcept>

namespace ea::playback {
// IO methods have snd_pcm_* return semantics. A successful prepare discards
// the device queue. Only a positive write advances the source and both tees.
template<class IO, class Accepted>
void write_frames(IO &io, std::size_t frames, Accepted accepted) {
    auto deadline = io.seconds() + 0.75;
    std::size_t offset = 0;
    int recoveries = 0;

    auto prepare = [&](const char *why, bool drop) {
        if (++recoveries > 3) io.fail("recovery budget", -ETIMEDOUT);
        io.event(why, offset);
        if (drop) io.check("drop", io.drop());
        io.check("prepare", io.prepare());
        deadline = io.seconds() + 0.75;
    };

    while (offset < frames) {
        if (io.stopping()) io.fail("stopped", -ECANCELED);
        if (io.seconds() >= deadline) {
            // The deadline tracks accepted frames, even when poll returns
            // ready repeatedly. Sample state before changing the PCM.
            if (io.disconnected()) io.fail("disconnected", -ENODEV);
            prepare("no_forward_progress", true);
        }
        long rc = io.write(offset, frames - offset);
        if (rc > 0) {
            if (static_cast<std::size_t>(rc) > frames - offset)
                io.fail("invalid ALSA frame count", -EIO);
            accepted(offset, static_cast<std::size_t>(rc));
            offset += rc;
            deadline = io.seconds() + 0.75;
            continue;
        }
        if (rc == 0 || rc == -EAGAIN) {
            rc = io.wait(25);
            if (rc >= 0 || rc == -EAGAIN) continue;
        }
        if (rc == -EINTR) continue;
        if (rc == -EPIPE) {
            prepare("hardware_xrun", false);
            continue;
        }
        if (rc == -ESTRPIPE) {
            io.event("suspend", offset);
            const double until = io.seconds() + 0.25;
            do {
                if (io.stopping()) io.fail("stopped", -ECANCELED);
                rc = io.resume();
                if (rc == -EAGAIN || rc == -EINTR) io.pause();
                else break;
            } while (io.seconds() < until);
            if (!rc) continue;
            if (rc == -EAGAIN || rc == -EINTR || rc == -ENOSYS || rc == -ENOTSUP)
                prepare("suspend_prepare", false);
            else io.fail("resume", rc);
            continue;
        }
        io.fail("write/wait", rc);
    }
}
}
