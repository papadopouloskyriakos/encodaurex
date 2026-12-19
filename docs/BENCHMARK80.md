# A733 benchmark-only thermal profile

These are short comparison windows. The later
[bounded playback profile](PLAYBACK.md) records sustained trials and ALSA
measurements, including their failures and remaining limits.

This separate campaign tests the four existing NPU paths with the vendor
DRAM demand governor. It preserves the earlier 68 C campaign and its stop.
The new explicit profile allows an 80 C benchmark stop on physical and CPU
idle zones. This is a project limit, not a chip rating or a cooling claim.
The standard guard still defaults to 68 C.

## Protection and admission

The profile requires the reviewed Cubie A7Z with kernel 6.6.98-8-aw2511.
It checks all eight zone identities, enabled thermal modes, `power_allocator`,
critical trips and CPU cooling bindings. Five zones represent physical
sensors. The two CPU idle zones reuse CPU readings and the skin zone is
derived. They are not eight independent physical measurements.

Physical critical trips remain 110 C. The little CPU idle trips remain
70 and 90 C and the big CPU idle trips remain 90 and 100 C. The lower
derived skin critical trip remains 50 C. The guard separately stops at
45 C on that zone. No kernel trip, cooling device, CPU governor, fan command
or power setting is changed. The kernel can throttle before the benchmark
stop, so this profile does not make a throttled run representative of an
unthrottled system.

Admission still requires three consecutive readings with every zone at or
below 62 C. These trials use a stricter 59 C target. Paced preparation runs
under the same independent monitor and is followed by another admission
check. Active sampling is approximately every 50 ms. Read-only CPU and
device telemetry is sampled every half second and protection maps are
rechecked every two seconds. A missing sensor, changed protection map,
expired worker deadline or cutoff kills and reaps the isolated worker group.
An actual safety failure ends the campaign. A passive admission timeout
without an admitted worker is a separate outcome.

Only the bounded [DRAM lease](THERMAL.md) changes a system setting. Its
independent guardian arms before selecting `sunxi_actmon` and restores
`performance` on close, termination or expiry. Each run verifies the lease
throughout and collects restoration readback before removing its staging.
No CPU-only load or physical audio playback is part of this comparison.

## Reproduce the guard

Stage the reviewed source and hash-checked private artifacts separately.
Keep the explicitly authorized lease open in the controller. Run this
unprivileged command while that lease is active.

```sh
python3 -B tools/guard_npu.py --profile a733-benchmark80 \
  --require-dram-demand --start 59 --cooldown 600 --timeout 20 \
  --output "$RESULTS/playback" -- \
  python3 -B -m encodaurex.hybrid "$ECDC" "$RESULTS/playback.wav" \
  --split "$SPLIT" --fallback "$CPU_MODEL" --library "$RUNTIME" \
  --candidate "$CANDIDATE" --pace --clocked --warmup --reserve 0.99
```

Use `--nbg "$FULL_FP16_NBG"` instead of `--candidate` for the original
full FP16 control. INT16 remains an explicit candidate with checked DFP13
metadata. The smoke checker must validate the exact binary, input hash,
target, shapes, datatype and output before playback. The controller must
collect reports and restore the lease even when fetching or parsing fails.
Do not invoke the lease without separate authorization for the temporary
system-wide setting.

## Comparable fixture and timing

Both rates use the same original synthetic stereo music lasting 3.97 seconds.
Each independent official reference contains 190560 frames at 48 kHz.
The 6 kbit/s stream uses four codebooks and the 3 kbit/s stream uses two.
Fresh official decoder checks reproduced both reference WAVs exactly.
Neither fixture is a resampled or relabelled reference for the other rate.

Four full 150-token calls release 47520 frames each. A two-token CPU tail
releases the remaining 480 frames. The tail is excluded from full-block
deadline statistics. The file sink uses a 990 ms starting reserve and a
48 kHz sample clock. Decoder starts are paced without catch-up bursts.
Warmup, setup, compute, sink waits and scheduler lateness are separate.
A first block that arrives after the reserve delays actual playback start.
A later block that misses the running sample clock causes an underrun.

The guard records `vipcore_0` interrupts and the runtime reports actual
NPU microseconds and cycles. CPU observations record the executing core
before and after front and remainder calls. Sampled policy bounds,
frequencies and time-in-state provide context. Policy residence counters
cover all tasks on that policy and are not per-worker CPU residence.
Endpoint core observations cannot identify every migration within a call.
The per-block `cpu_seconds` field is cumulative process CPU time since the
measured origin. Differences between successive values give interval CPU
costs, including reporting and sink work in that interval.

The compact results retain absolute monotonic phase markers and enqueue
times relative to measured playback origin. Temperature traces cover guard
release through worker completion, including warmup. Setup peaks are kept
separately. A short successful clip would still not prove sustained playback.

## Six kbit/s results

All four paths completed with 190560 stereo frames, no clipping and the
same independently checked reference. Each smoke call added one NPU
interrupt. Playback added five including warmup. The runtime identified
API `0x20003` and target `0x1000003b`, with no CPU fallback for NPU calls.
INT16 retained its checked DFP13 output.

| Path | Four full-block times in ms | Waveform SNR | Underruns | Total gap | Active hottest zone |
| --- | --- | --- | --- | --- | --- |
| Full FP16 | 2209.88, 2141.23, 2183.46, 2202.92 | 55.50 dB | 3 | 3.587 s | 63.550 C |
| Full INT16 | 422.32, 1244.84, 1276.53, 1250.62 | 63.15 dB | 3 | 0.832 s | 64.604 C |
| Stage-3 FP16 | 1134.51, 1142.31, 1205.68, 1179.18 | 67.70 dB | 3 | 0.567 s | 67.909 C |
| Stage-2 FP16 | 1847.85, 1371.04, 1771.69, 2133.78 | 70.20 dB | 3 | 2.331 s | 64.914 C |

None passed the short-window real-time check. The active temperature column
includes warmup and excludes earlier preparation. NPU-zone peaks were
61.752, 62.000, 63.116 and 63.426 C in table order. These are distinct from
the hottest-zone peaks. No power or energy measurement was available.

The INT16 NPU calls took 260 to 263 ms. Its first CPU front took 156 ms
on a big core. Later fronts took 977 to 1006 ms, with a recorded move to
CPU 4 and subsequent endpoints there. The full FP16 fronts all had CPU 1
endpoints and took 909 to 946 ms. Both trials sampled a big-policy maximum
of 416 MHz during much of playback. These are measured placement and
policy observations, not proof of the clock at every operation.

Stage-3 front and remainder endpoints stayed on CPUs 6 and 7. Its fronts
took 148 to 155 ms and remainders 115 to 134 ms, while NPU calls took
829 to 922 ms. Even this favorable CPU placement did not fit the complete
990 ms budget. Stage-2 endpoints moved between clusters and its CPU costs
varied substantially. There was no affinity restriction in these four trials.

Changing only the project stop limit did not establish real-time playback.
The earlier cutoff remains valid evidence from its own campaign. Different
placement and kernel cooling states prevent a causal speed comparison from
one short run per configuration.

## Three kbit/s results

All four 3 kbit/s paths also completed with the same sample count, no clipping,
one smoke interrupt and five playback interrupts. They used their own
official 3 kbit/s reference. All protection and lease checks passed.

| Path | Four full-block times in ms | Waveform SNR | Underruns | Total gap | Active hottest zone |
| --- | --- | --- | --- | --- | --- |
| Full FP16 | 2170.41, 2190.30, 2163.04, 2156.03 | 55.40 dB | 3 | 3.564 s | 63.116 C |
| Full INT16 | 418.37, 1170.24, 804.24, 486.52 | 57.04 dB | 1 | 0.194 s | 64.170 C |
| Stage-3 FP16 | 1192.20, 1120.31, 1176.46, 1145.51 | 67.56 dB | 3 | 0.482 s | 66.552 C |
| Stage-2 FP16 | 1975.77, 1378.38, 2181.75, 2200.66 | 69.88 dB | 3 | 2.816 s | 64.108 C |

None passed the short-window real-time check. Full FP16 front endpoints
stayed on CPU 5 and stage-3 endpoints on CPU 7. INT16 and stage-2 endpoints
moved between clusters. These observations prevent a clean ranking of
bitrate efficiency from the elapsed times alone.

The 3 kbit/s INT16 result has a localized precision limitation. Its maximum
error is 795 PCM counts at frame 49549 on the left channel. Eighteen sample
values differ by more than 100 counts. The second block has 51.94 dB SNR,
while the other full blocks exceed 62.9 dB. The corresponding unscaled
reference peaks at 3.935889, below the DFP13 output range. That does not
establish the cause of the outlier or rule out internal quantization effects.
No additional hardware test was made to diagnose it. Aggregate waveform SNR
and absence of PCM clipping do not certify artifact-free audio.

## Separate big-core diagnostic

After all eight primary trials completed without a safety stop, one additional
6 kbit/s INT16 trial restricted only the player worker to CPUs 6 and 7.
An unprivileged wrapper checked the current allowed set and Cortex-A76
identification before using `os.sched_setaffinity`. The parent guard's mask
was read back as all eight CPUs. No other process affinity or priority was
changed. Worker threads inherited the mask and the original worker mask was
restored on exit. The ordinary unrestricted player remains the default.

This four-block window passed. Times were 425.783, 423.226, 424.977 and
416.407 ms. Median was 424.101 ms and the nearest-rank p95 was the maximum,
425.783 ms, from only four observations. NPU calls took 260 to 262 ms and
CPU fronts took 153 to 160 ms. All front and remainder endpoint observations
and active worker samples were on CPU 6. The sampled big-policy maximum
stayed at 2002 MHz while actual clock samples varied with demand. Kernel
thermal protections remained enabled.

Enqueues occurred at 436.524, 1423.444, 2412.590, 3393.333 and 3982.498 ms
from measured origin, including the tail. The unchanged 990 ms reserve
gave 990 ms startup, zero missed strides, zero missed deadlines and zero
underruns. Queue peak was one block. Maximum measured sink scheduler
lateness was 3.982 ms and did not cause an audio gap.

The 190560-frame WAV is byte-identical to the unrestricted INT16 6 kbit/s
result. Its SHA-256 is
`46ba3b8ac99fac6386cb89207d7a5e21c81afc8897713bfe37dafbeb74f6abbf`.
It has 63.145 dB waveform SNR, maximum error of 52 PCM counts and no clipping.
There was one smoke interrupt and five playback interrupts, including warmup.
The smoke NPU call took 258.870 ms. Device profiling reported 258277 us and
260118218 cycles with API `0x20003`, target `0x1000003b` and no CPU fallback.
Its INT16 output retained 13 fractional bits. The tested NBG SHA-256 is
`1c2e380cc218b8e9784702d20be3cd1f871e5735cb53566cd9c49d5187f8d684`.
The active phase began at 58.590 C, peaked at 66.611 C on the big-CPU zone
and ended with a hottest-zone reading of 63.674 C. The NPU-zone peak was
62.248 C. The sensor values are not power or energy measurements.

Guarded setup took 6.019 s and warmup 0.422 s. Measured wall time was 5.018 s
including startup and the clocked sink, with 0.767 s process CPU time.
Decoder compute across all five calls was 1.710 s and explicit pacing waits
were 2.241 s. Peak RSS was 219828 KiB. No cooling pauses were inserted in
the measured stream. This is a successful 3.97-second playback window.
It does not prove a sustained thermal equilibrium, longer-track quality,
physical listening or concurrent modem performance.

The exact diagnostic wrapper is retained as [a76_worker.py](../tools/a76_worker.py).
Its bytes match the source used on the board. It selects only the current
worker before importing the hybrid runtime, so subsequently created runtime
threads inherit CPUs 6 and 7. The guard must retain CPUs 0 through 7.
Do not wrap the guard in `taskset` or apply the worker mask to the controller.
The wrapper restores the original worker mask on normal exit or a Python
exception. Process termination discards that process-local mask.

After the same artifact verification, smoke check, preparation and admission
under an explicitly authorized bounded DRAM lease, run from the source root.
The environment must already provide the optional runtime and dependencies.

```sh
python3 -B tools/guard_npu.py --profile a733-benchmark80 \
  --require-dram-demand --start 59 --cooldown 600 --timeout 20 \
  --output "$RESULTS/playback" -- \
  python3 -B -m tools.a76_worker "$ECDC" "$RESULTS/playback.wav" \
  --split "$SPLIT" --fallback "$CPU_MODEL" --library "$RUNTIME" \
  --candidate "$INT16_CANDIDATE" --pace --clocked --warmup --reserve 0.99
```

Use the reviewed full INT16 DFP13 candidate and the 6 kbit/s fixture for
this reproduction. The command opts in to worker placement and does not
change ordinary decoder scheduling. Collect guard and worker stderr records
and verify mask restoration, lease rollback and removal of temporary staging.
Offline tests cover unavailable cores, incorrect core identification, a
restricted or changed parent guard, failed mask readback and worker failure.
They mock all affinity operations and never change the test process mask.
General model selection and loading remain unchanged.

## Verification and remaining work

The dependency-free suite ran 107 tests with 15 optional skips. The optional
real-model suite passed all 107. Separate offline controller checks cover
staging, fetching, parsing, cleanup and ended-campaign handling. The new
profile tests cover exact 80 C and 45 C boundaries, invalid readings,
protection mismatches and worker termination. Staged Python files matched
the tested checkout. Documentation links and whitespace checks passed.

All nine leases restored `performance` with readback and all nine temporary
target workspaces were confirmed absent. A final read-only comparison found
unchanged detailed protection maps, CPU governors and fan command. DRAM was
again at 1800 MHz under `performance`. GPU and NPU runtime states were
suspended. The NPU interrupt count increased by exactly 54 across the nine
smoke-plus-playback trials. No new safety cutoff occurred and no further
workload followed the diagnostic. Earlier campaign stop records were retained.
The highest recorded temperature across this campaign was 67.909 C.
No run reached the old 68 C stop, so the raised limit itself cannot explain
the successful diagnostic.

The next evidence needed is a separately guarded longer run with adequate
cooling and the same explicit worker placement, plus broader INT16 precision
checks. The localized 3 kbit/s error needs investigation before treating the
quantized path as generally suitable for music. No persistent thermal or
affinity setting is recommended from these short measurements.

## Sources

- [Linux thermal interface](https://docs.kernel.org/driver-api/thermal/sysfs-api.html)
- [Radxa VIPLite execution and profiling](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-vpm-run)
- [Matched DRAM governor](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/devfreq/sun55iw3-devfreq.c)
- [Candidate graphs and precision checks](NPU-OPTIMIZATION.md)
- [Earlier thermal evidence](THERMAL.md)
