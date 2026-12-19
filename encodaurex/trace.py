"""Offline replay of a fixed measured arrival trace with a bounded queue."""

import math

from .modem import ModemError
from .playback import audio_verdict


def replay(arrivals, buffered=False):
    if type(buffered) is not bool:
        raise ModemError('buffered must be a boolean')
    reserve, capacity = (1.98, 3) if buffered else (.99, 2)
    end = reserve
    frames = misses = underruns = peak = 0
    gap = pressure = 0.0
    dequeue = []
    previous = 0.0
    for index, (ready, count) in enumerate(arrivals):
        if (index >= 10000 or type(ready) not in (int, float) or not math.isfinite(ready) or ready < previous
                or type(count) is not int or not 1 <= count <= 47520):
            raise ModemError('invalid bounded arrival trace')
        previous = ready
        enqueued = max(ready, dequeue[index - capacity] if index >= capacity else ready)
        pressure += enqueued - ready
        misses += enqueued > reserve + frames / 48000 + 1e-8
        if not index:
            end = max(reserve, enqueued)
        elif enqueued > end + 1e-8:
            underruns += 1
            gap += enqueued - end
            end = enqueued
        dequeue.append(max(enqueued, end - min(.01, count / 48000)) if index else enqueued)
        peak = max(peak, sum(x > enqueued + 1e-9 for x in dequeue[max(0,index-capacity):index]) + 1)
        frames += count
        end += count / 48000
    if not frames:
        raise ModemError('empty arrival trace')
    playout = {'underruns': underruns, 'gap_seconds': gap}
    return dict(audio_verdict(playout, misses), modeled=True, samples=frames,
                startup_reserve_seconds=reserve, queue_capacity=capacity,
                fixed_deadline_misses=misses, playout=playout,
                queue_peak_blocks=peak, queue_backpressure_seconds=pressure,
                producer_model='fixed measured availability, no new inference or scheduling prediction')
