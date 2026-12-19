# Bounded A76 frequency experiment

This guide records cap selection and the 1083.81-second validation window.
The subsequent [bounded playback profile](PLAYBACK.md) reports the full
30-minute run and the gap observed with its original 990 ms reserve.

This separate experiment lowers the requested maximum for the two A76
cores while repeating the verified full INT16 DFP13 6 kbit/s decoder.
It preserves the [previous sustained result](SUSTAINED.md) and its safety
stop. It never repeats that uncapped workload as a new control.

## Scope and safeguards

Only `policy6/scaling_max_freq` and the previously reviewed DRAM governor
may change temporarily. The A76 governor stays `ondemand`. CPU minimums,
the little-core policy, online cores, fan commands and all kernel thermal
protections remain unchanged. The worker selects only cores 6 and 7.
The independent guard remains allowed on all eight cores.

The combined [lease helper](../tools/frequency_lease.py) checks the board,
DRAM interface, exact CPU set, driver, governor and supported operating
points. It refuses to save a thermally reduced effective maximum as the
original. Immediately before applying a cap, a fresh readback must equal both
`cpuinfo_max_freq` and the highest available operating point.

A bounded DRAM-only lease can cool the board passively. If the effective
ceiling remains reduced during cooldown, acquisition can instead observe
the original ceiling while DRAM retains its original setting. This is a
read-only wait without inference. The helper rechecks that exact ceiling
immediately before lowering the requested maximum. It does not write an
unthrottling probe. Thermal admission remains separate and still requires
three readings at or below 59 C before and after preparation. The original
requested maximum is 2002000 kHz on the tested board.

An independent guardian arms before either write. It restores both saved
settings on normal close, owner death or hard timeout, including failure
after only the first setting changed. It attempts both restoration writes
even if one fails. A restoration readback can remain below the original
requested maximum while kernel cooling is active. The controller therefore
also observes the original unrestricted ceiling after restoration if available.
It never raises the requested maximum above the verified original.

CPUFreq applies changed frequency constraints through scheduled policy work.
The helper therefore allows up to two seconds for two consecutive readbacks
within the new maximum before reporting acquisition complete. It makes no
extra writes during this wait. The independent guardian is already armed.
Failure to settle restores both settings without launching a worker.

Stage `frequency_lease.py` beside the exact reviewed `thermal_lease.py`.
The isolated interpreter loads only that named sibling through an explicit
file loader. It does not add a directory to `sys.path`. Validate the exact
staged pair before dispatch.

```sh
python3 -I -B frequency_lease.py --help
```

The authorized controller invokes the helper with `sudo -n`, keeps its
standard input open and closes it in a `finally` block. An 1800-second
guardian deadline remains effective if the controller or SSH disappears.
There is no background schedule or persistent profile.

## Guarded screens and validation

The [explicit 80 C profile](BENCHMARK80.md) keeps the separate 45 C skin
limit and all fail-closed checks. Admission uses three cool samples before
and after preparation. Every telemetry sample verifies that the effective
A76 maximum and reported current frequency do not exceed the requested
cap. Kernel cooling may lower them further. Policy minimums, CPU sets and
governors must remain unchanged, and DRAM must remain on `sunxi_actmon`.

Screening is explicitly limited to 60 through 90 seconds. It uses the same
absolute production clock, two-block sink, exact fixture and single 990 ms
reserve as sustained playback. Each completed clip must reproduce the
verified hardware PCM exactly. Every true enqueue time and consumed-block
deadline is retained, including the short tail in each repetition.

With a separately authorized combined lease already armed, a screen uses
the following guard options around the existing sustained worker command.
`LEASE_DEADLINE` is the recorded target monotonic lease expiry.

```sh
python3 -B tools/guard_npu.py --profile a733-benchmark80 \
  --require-dram-demand --max-a76-khz 1014000 --start 59 --cooldown 300 \
  --screen-seconds 90 --timeout 120 --lease-deadline "$LEASE_DEADLINE" \
  --output "$RESULTS/guard" -- \
  python3 -B -m encodaurex.sustained \
  --input "$FIXTURE" --input-sha256 "$FIXTURE_SHA256" \
  --reference "$VERIFIED_WAV" --reference-sha256 "$VERIFIED_WAV_SHA256" \
  --output "$RESULTS/evidence" --split "$SPLIT" --fallback "$CPU_MODEL" \
  --library "$RUNTIME" --candidate "$INT16_CANDIDATE" --screen --seconds 90
```

This campaign's sustained validation removes the worker's `--screen`, uses
`--seconds 1080` and changes the guard to
`--sustained-seconds 1080 --timeout 1110`. The 18-minute ceiling leaves room
for preparation, thermal admission, cooldown and rollback inside the unchanged
1800-second lease. The guard checks the remaining lease margin before release.
The same declared equilibrium rule and minimum ten-minute observation apply.
A real safety cutoff ends this campaign. A passive cooling timeout without
an admitted worker is recorded separately.

## Interpretation

Selection uses observed deadlines, queue slack, PCM integrity and matched
elapsed thermal windows. A lower frequency is not automatically better.
`scaling_cur_freq` commonly reports the last requested operating point.
It is not a continuous independent measurement of hardware frequency.
Policy time-in-state counters cover all work on the policy, while sampled
worker cores and per-call endpoints only establish observed placement.
Sample counts are not durations. Temperatures do not measure power or watts.
The optional `cpuinfo_cur_freq` files on this board are not readable by the
unprivileged monitor. This is recorded explicitly. Mandatory policy limits,
`scaling_cur_freq` and policy time-in-state remain monitored.

The historical uncapped run is a saved comparison at matched elapsed time.
Different initial conditions, kernel caps and heat soak limit causal claims.
Operational equilibrium and audio success are separate decisions. A short
screen cannot establish sustained stability or physical audio playback.

## Screening evidence

Each cap completed 91.31 seconds of audio in 92.301 seconds of wall time.
That is 23 repetitions of the same 3.97-second 6 kbit/s fixture, with 92 full
segments and 23 short tails. Every run had zero fixed deadline misses,
zero sink underruns and zero clipped samples. Every completed clip matched
the previously verified hardware PCM exactly. The startup reserve was
990 ms once, with a two-block queue and an absolute production clock.

| A76 maximum | Full segment median / P95 / maximum | Minimum enqueue slack | Active hottest peak | Final 30 s hottest median | Process CPU time |
| --- | --- | --- | --- | --- | --- |
| 1196 MHz | 450.3 / 488.0 / 501.4 ms | 481.3 ms | 67.732 C | 64.976 C | 20.143 s |
| 1014 MHz | 460.9 / 506.8 / 517.3 ms | 467.2 ms | 66.906 C | 64.959 C | 21.095 s |
| 780 MHz | 483.7 / 515.0 / 525.9 ms | 456.1 ms | 67.319 C | 65.018 C | 23.185 s |

The selected sustained candidate is 1014 MHz. It retained ample measured
deadline margin and had the lowest screening peak. The final medians differ
by less than 0.06 C, so this is not evidence of a unique optimum. The 780 MHz
screen used more CPU time without showing a further thermal improvement.
These were sequential single screens, without an ambient or power measurement.

Each screen recorded 93 playback NPU interrupts, including one warmup, plus
one separate smoke interrupt. The runtime reported no CPU fallback for the
NPU graph. NPU segment medians remained near 262 ms. Every sampled A76 limit
and reported current frequency stayed within its requested cap. Policy
time-in-state counters recorded no residency above that cap.

The complete stereo output has 63.145 dB SNR against the official FP32
reference, 2.395 PCM-count RMS error, maximum absolute error of 52 counts
and peak magnitude of 12178 counts. This preserves the earlier INT16 result.
It does not measure subjective listening quality.

Early attempts exposed two pre-worker issues. An optional hardware frequency
file was not readable without privilege, and CPUFreq constraint updates
could return the old maximum briefly after a write. The monitor now records
the unavailable optional readout, while the lease waits for bounded stable
readback. Both paths have regression tests. Those attempts ran no inference
and restored their settings. A separate passive cooling wait expired while
the kernel retained a lower effective CPU ceiling. No safety cutoff occurred
in these attempts. One sustained launch also refused to proceed when the
original ceiling changed between validation and acquisition. It restored
both settings without running inference. A fresh acquisition used the same
checks and succeeded without weakening them.

## Sustained candidate result

At 1014 MHz, the persistent player completed 1083.81 seconds of stereo audio
in 1084.801 seconds of measured wall time. The 1080-second ceiling requested
a graceful stop, which finished the current clip and drained the sink.
It decoded 1092 full segments and 273 short tails across 273 repetitions.
All 1365 producer records have matching sink records. Independent replay of
the actual enqueue clock agrees exactly with the sink report.

- Zero fixed deadline misses, sink underruns, gaps or clipped samples.
- Full segment median 463.558 ms, P95 507.319 ms and maximum 518.972 ms.
- CPU front median 197.284 ms and NPU median 261.647 ms.
- Minimum enqueue margin 418.861 ms, with 455.534 ms in the final five minutes.
- Every completed clip matched the verified PCM, with the same 63.145 dB
  SNR against the official FP32 reference.
- Playback recorded 1093 NPU interrupts including warmup, plus one separate
  smoke interrupt. The NPU graph reported no CPU fallback.
- Process CPU time was 257.220 seconds and peak RSS was 221444 KiB.

Preparation took 11.215 seconds in the worker and 15.872 seconds under the
paced setup guard. Warmup took 457.754 ms. These are separate from measured
playback. The measured origin left 1598.897 seconds before lease expiry,
including 518.897 seconds beyond the declared active ceiling. The lease
was not extended.

The hottest recorded zone peaked at 75.107 C, NPU at 72.629 C and skin at
39.021 C. All A76 policy residency above 1014 MHz was zero. Sampled limits,
reported current frequencies and worker placement remained within the
declared policy and CPU mask. Kernel cooling continued to lower effective
limits when requested by the kernel.

The final two 30-second equilibrium checks passed, but the declared rule
requires three consecutive passes. **Thermal equilibrium was not established.**
At 1080 seconds, the hottest-zone fitted slope was +0.0758 C/min over the
latest five minutes, and its early-to-late median difference was +0.2655 C.
The NPU values were +0.0704 C/min and +0.2360 C. The ceiling remained binding.

| Saved comparison window | Hottest median / peak | NPU median / peak |
| --- | --- | --- |
| Historical uncapped first 591.681 s | 70.859 / 80.712 C | 68.735 / 75.933 C |
| Capped first 591.681 s | 68.558 / 74.281 C | 66.611 / 70.977 C |
| Historical final 300 s before cutoff | 71.980 / 80.712 C | 70.033 / 75.933 C |
| Capped matching 291.681 through 591.681 s | 69.974 / 74.281 C | 68.027 / 70.977 C |
| Capped final 300 s | 71.331 / 75.107 C | 69.443 / 72.629 C |

The historical 80.712 C peak was the CPU big idle zone. Its physical CPU big
peak was 78.411 C. Neither transient is discarded. Performance comparisons
include only blocks started and completed within their stated time window.
The complete matched object, all enqueue records, 30-second thermal and
frequency bins, policy residency deltas and exact guard verdicts are retained
privately for independent review.

After passive cooldown, the guardian restored the original 2002000 kHz
requested ceiling and DRAM `performance`. A separate read-only check saw
that unrestricted ceiling again. CPU governors, minimums, fan command and
kernel protection maps were unchanged. All eight campaign workspaces were
removed, no owned worker remained and the NPU was suspended. The complete
campaign added 1376 NPU interrupts, exactly matching its smoke, warmup and
full-segment calls. No further board workload followed.

This establishes uninterrupted real NPU-assisted inference for this bounded
repeated-music test with a clocked software sink. It does not establish an
indefinite thermal plateau, physical listening, tape transport integration,
an optimum cap for all workloads or a measured power saving.

## Local checks

The host suite passed 126 tests with optional real models enabled. The
standard-library run passed with 16 optional tests skipped out of 126.
The nine new frequency tests cover supported operating points, original
ceiling validation, cap loss, policy changes, unavailable optional readouts,
bounded screens, isolated helper loading, asynchronous readback, rollback
after partial failure, owner death and timeout.

```sh
python3 -B -m unittest discover -s tests -v
python3 -I -B tools/frequency_lease.py --help
git diff --check
```

## References

- [Linux 6.6 CPU frequency interface](https://docs.kernel.org/6.6/admin-guide/pm/cpufreq.html)
- [Linux 6.6 CPUFreq constraint updates](https://github.com/torvalds/linux/blob/v6.6/drivers/cpufreq/cpufreq.c)
- [Bounded DRAM investigation](THERMAL.md)
- [Clocked playback and equilibrium rule](SUSTAINED.md)
- [Radxa VIPLite execution and profiling](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-vpm-run)
