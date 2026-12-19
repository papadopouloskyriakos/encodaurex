# Sustained INT16 playback experiment

This guide preserves the first sustained attempt and its 80 °C safety stop.
The later [frequency experiment](FREQUENCY.md) and
[30-minute playback profile](PLAYBACK.md) use a lower A76 ceiling.

This opt-in experiment repeats the verified 3.97-second 6 kbit/s stereo
fixture through the full INT16 DFP13 NPU graph. It uses one warmed model,
one bounded clocked sink and one 990 ms startup reserve for the entire run.
It does not open a sound device or claim physical listening.

## Workload and clocks

Each repetition decodes four distinct full 150-token segments on the real
VIPLite device and one two-token CPU tail. Encoded tokens are reused, never
decoded PCM. The CPU front, scale, overlap-add and tail paths remain active.
The original fixture starts each repetition. Its overlap window ends at
that boundary, giving a byte concatenation of the verified clip without
inserting silence or resetting the sink. This is repeated music, not a
test of long-form musical variety or uninterrupted encoder context.

Production uses the absolute source clock
`origin + cumulative_source_frames / 48000`. An overdue call starts when
ready. A late tail or sleep overshoot can recover on the next release.
The bounded two-block queue prevents running ahead. The earlier comparison
mode and its scheduling remain unchanged.

Every producer block records its nominal and actual start, completion,
availability, actual sink enqueue, frame offset and count, CPU cost and
NPU profiling data. `blocks.jsonl` retains every producer event.
`sink.jsonl` retains every consumed block with the same true enqueue time,
its playback deadline, frame offset, cumulative gaps and scheduler lateness.
Neither file uses the sink's bounded 64-entry summary as its full history.

Fixed-origin deadline misses compare enqueue against the original sample
clock plus the one starting reserve. Sink underruns instead measure missing
data at the current playout deadline. Starvation shifts that deadline and
extends wall time without discarding samples. Scheduler lateness when data
is already queued is reported separately. Thermal equilibrium does not
require a successful audio deadline result.

Every completed repetition must match the earlier verified hardware PCM
hash exactly and must remain unclipped. A first, periodic and final WAV are
retained for independent inspection. The complete sink stream is hashed
incrementally. Model, fixture, capture and log files stay outside Git.

## Operational equilibrium rule

The rule is declared before the run. Use non-overlapping 30-second bins
from measured playback origin and take the median temperature in each bin.
Keep the latest ten bins, covering five minutes. Check the hottest of all
eight zones and each of the five physical zones independently.

Each must have an absolute least-squares slope no greater than 0.10 C per
minute. The difference between the mean of the first two bin medians and
the mean of the last two must be no greater than 0.5 C in magnitude.
All six series must pass on three consecutive 30-second checks. The final
check must be at or after 600 seconds of measured playback. The worker
must still be reporting actual block progress.

A sampling gap over three seconds invalidates the equilibrium series.
Every completed bin, its peak, slope and decision is retained in
`equilibrium.jsonl` and the guard's final `result.json`. Stability refers
to this operational window and workload. It is not a measurement of ambient
temperature, power, energy or an unlimited thermal equilibrium.

The active ceiling is 1320 seconds. A plateau or ceiling requests graceful
completion of the current fixture repetition. A separate 1350-second
guard timeout and a 15-second worker progress watchdog bound shutdown and
hangs. Playback is not stopped merely because it underruns.

## Guard and reproduction

The [reviewed guard profile](BENCHMARK80.md) retains all kernel protections.
It stops at 80 C on physical and CPU idle zones and 45 C on the derived
skin zone. Admission uses three consecutive readings at or below 59 C
before and after paced preparation. A separately recorded passive admission
retry may use the original 62 C ceiling. Sensor, policy, governor, monitor
or progress failure stops the isolated worker group. A real safety stop
ends the campaign.

Only the player worker and its new threads select CPUs 6 and 7 after
checking Cortex-A76 identity and allowed masks. Its parent guard must
remain allowed on CPUs 0 through 7. The worker restores its original mask
on normal exit or a Python exception. No other process scheduling changes.

Stage reviewed source, isolated runtime dependencies and hash-checked
artifacts in a private temporary directory. Verify the small hardware smoke
first. Keep the separately authorized [DRAM lease](THERMAL.md) active with
its independent rollback guardian. Retire the preparation lease and arm
a fresh bounded 1800-second lease before this trial. `LEASE_DEADLINE` is
that lease's absolute monotonic expiry on the target, recorded when armed.
The guard refuses release unless at least its full timeout plus 30 seconds
remain. It continuously verifies `sunxi_actmon` and the kernel maps.

```sh
python3 -B tools/guard_npu.py --profile a733-benchmark80 \
  --require-dram-demand --start 59 --cooldown 300 \
  --sustained-seconds 1320 --timeout 1350 --lease-deadline "$LEASE_DEADLINE" \
  --output "$RESULTS/guard" -- \
  python3 -B -m encodaurex.sustained \
  --input "$FIXTURE" --input-sha256 "$FIXTURE_SHA256" \
  --reference "$VERIFIED_WAV" --reference-sha256 "$VERIFIED_WAV_SHA256" \
  --output "$RESULTS/evidence" --split "$SPLIT" --fallback "$CPU_MODEL" \
  --library "$RUNTIME" --candidate "$INT16_CANDIDATE" --seconds 1320
```

The exact full INT16 graph SHA-256 is
`1c2e380cc218b8e9784702d20be3cd1f871e5735cb53566cd9c49d5187f8d684`.
The ECDC fixture SHA-256 is
`17d0306416b642471f496c9fc3c88a61cb77fbe17826acb963bccb11e0f4cce2`.
The earlier hardware WAV SHA-256 is
`46ba3b8ac99fac6386cb89207d7a5e21c81afc8897713bfe37dafbeb74f6abbf`.

The controller must collect evidence, close the lease with restoration
readback and remove its owned temporary workspace on every exit. Parent
death and independent lease expiry protect against controller or SSH loss.
No unattended background job or persistent setting is part of this test.

## Measured result

The one on-board trial stopped at 591.681 seconds from measured playback
origin. The guard observed 80.712 C on `cpub_idle_zone` and immediately
terminated the worker. No workload was retried. The ten-minute minimum
and equilibrium rule were not satisfied.

Both admission checks passed the 59 C gate. The hottest readings were
58.404 C before preparation and 58.900 C afterward. Paced preparation
took 13.143 seconds. Device activation and the single warmup took another
0.496 seconds before measured origin. The one startup reserve was 990 ms.

| Completed work | Measured result |
| --- | --- |
| Repetitions | 149 verified 3.97-second clips |
| Produced stereo frames | 28,393,440, representing 591.53 seconds |
| Producer records | 596 full blocks and 149 short tails |
| Full-block compute median / p95 / maximum | 427.880 / 487.858 / 504.952 ms |
| CPU front median | 162.920 ms |
| NPU call median | 260.979 ms |
| Tail compute median / maximum | 19.313 / 35.654 ms |
| Fixed-origin deadline misses | 0 |
| Reported sink underruns and starvation gaps | 0 and 0 seconds before termination |
| Largest sampled sink scheduler lateness | 19.339 ms |
| CPU process time through last completed block | 118.849 seconds |
| Hardware interrupts | 597, matching 596 full calls plus warmup |

The last 300 seconds had a full-block median of 429.955 ms, p95 of
491.959 ms and maximum of 504.952 ms. This was real repeated inference
with a clocked local sink, without a sound device or a decoded PCM cache.
The first smoke check separately produced one hardware interrupt and took
258.733 ms with a 258374 us device profile and 260314792 cycles.

Every completed clip matched the earlier hardware PCM byte for byte.
All ten periodic WAV snapshots match the recorded hardware WAV hash.
That fixture has 63.145 dB waveform SNR against its official FP32 reference,
maximum PCM deviation 52 counts and no clipping. This does not resolve
the previously documented INT16 precision limitation on other material.

Forced termination left 743 completed sink records covering 28,345,440
frames. The last heartbeat reported 28,346,400 consumed frames. The exact
final partial block count is unavailable because the worker was killed.
All 745 true enqueue times remain in the producer trace. The final two
rows have no completed sink deadline or lateness measurement. Independent
clock replay of the completed sink records matches exactly, and all known
enqueue times meet the original fixed deadlines. This is successful timing
up to the safety stop, not successful completion of the sustained campaign.

The largest sampling gap was 0.121 seconds across 10,209 active thermal
samples. NPU temperature peaked at 75.933 C and the physical CPU big zone
peaked at 78.411 C. The last complete 30-second bin ended at 570 seconds.
Its hottest-zone median was 72.983 C. The latest five-minute fitted slope
was still +0.340 C per minute and the early-to-late change was +1.416 C.
Those values fail the declared equilibrium thresholds.

The saved matched driver uses CPU sensor index 3 for both the physical
CPU big zone and its separate idle-control zone. It reads the register
again for each request with the same conversion. The guard reads zone
files sequentially, so a row is not a simultaneous sensor snapshot.
At the cutoff row the physical CPU big zone read 71.744 C while the idle
zone read 80.712 C and the NPU read 71.449 C. This supports treating the
two CPU zones as related readings, not independent sensors. It does not
establish why that transient differed or justify discarding the cutoff.

Only worker CPU endpoints and sampled placement were observed on cores
6 and 7. Both policies showed temporary maximum-frequency caps below
their verified normal maxima of 2002 MHz for big cores and 1794 MHz for
little cores. The saved per-bin cap counts are samples, not time at a
frequency or evidence that a specific cap caused a block delay. DRAM
samples showed all four 400, 800, 1200 and 1800 MHz operating points with
`sunxi_actmon` active throughout the trial.

The independent lease restored `performance` with readback. The owned
temporary workspace was removed. A final read-only check confirmed
unchanged kernel protection maps, CPU governors and fan command, and
the NPU was runtime suspended. Kernel-controlled frequency caps remained
free to change during cooldown. No attempt was made to override them.

## Verification

The complete host suite passed 117 tests with optional real-model checks
enabled. Without optional models it passed with 16 expected skips.
Ten sustained-mode checks cover absolute-clock recovery after repeated
slow tails and oversleep, one persistent model and reserve, full enqueue
history beyond 64 blocks, real starvation, affinity restoration, hash
rejection, watchdog expiry and thermal-rule boundaries. Guard failure
tests and a controller check-only run also passed before dispatch.

Private evidence retains every producer event, completed sink event,
thermal sample, clock sample, equilibrium bin and verified snapshot.
Numeric export uses integer microseconds for block times relative to
measured origin. Missing final sink measurements are null. The complete
series includes short tails. Recomputed 30-second thermal bins agree
with the guard's decision bins. No capture, model, runtime or raw machine
log belongs in this repository.

## References

- [Earlier short-window measurements](BENCHMARK80.md)
- [Linux thermal interface](https://docs.kernel.org/driver-api/thermal/sysfs-api.html)
- [Python process affinity](https://docs.python.org/3/library/os.html#os.sched_setaffinity)
- [Radxa VIPLite execution and profiling](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-vpm-run)
- [Matched thermal driver](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/thermal/sunxi_thermal.c)
