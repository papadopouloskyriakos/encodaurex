# A733 idle thermal investigation

This guide preserves the initial DRAM-only campaign and its safety stop.
For subsequent A76 caps and long playback results, see the
[bounded playback profile](PLAYBACK.md).

This is a reversible benchmark profile for the tested Cubie A7Z release.
It is not a permanent system recommendation or a substitute for cooling.
The original DRAM governor is restored after every trial. No CPU policy,
thermal threshold, fan setting, driver or boot configuration is changed.

## Idle evidence

The running kernel was 6.6.98-8-aw2511. All eight thermal zones were readable.
The matched thermal source has five physical sensors, two CPU idle zones
that reuse CPU sensors and a derived skin zone. These are not eight
independent physical measurements. Calibration accuracy and ambient
temperature were not measured.

CPU governors were already `ondemand`. Over the first 120-second quiet
window, aggregate CPU use was 0.231% and I/O wait was 0.050%. The little
and big policies spent 98.54% and 99.86% of that window at 416 MHz.
PSCI idle and cluster sleep were active. No zombie worker was found.
Process context-switch counts were collected as activity indicators,
not as exact wakeup counts. GPU and NPU runtime power states were suspended
and their clocks were gated. The NPU interrupt count did not change.

The active DRAM clock was 1.8 GHz under `performance`. The installed
`sunxi-dmcfreq` driver supports its own `sunxi_actmon` governor and the
existing 400, 800, 1200 and 1800 MHz operating points. The vendor governor
requests maximum frequency when its busy or total counter is zero.
Its name alone therefore proves nothing about clock reduction.

The identified `pwm-fan` device already commanded 255 out of 255 and its
thermal cooling state was 4 out of 4. No tachometer reading was available.
This proves the command, not the presence or rotation of a physical fan.
HDMI and DisplayPort were disconnected. No valid power measurement was
available, so no wattage or energy saving is claimed.

## Reversible comparison

Only the DRAM governor changed. A rollback guardian was armed before the
write. All windows used the same lightweight five-second sampler.

| Window | Duration | CPU busy | Hottest-zone median | Final hottest zone | DRAM clock |
| --- | --- | --- | --- | --- | --- |
| Original quiet baseline | 120 s | 0.231% | 63.488 C | 63.178 C | 1800 MHz throughout |
| Vendor demand governor | 240 s | 0.446% | 59.830 C | 58.218 C | 400 MHz for 94.9% of the window |
| Restored baseline | 120 s | 0.338% | 60.698 C | 61.008 C | 1800 MHz throughout |

The final 120 seconds of the tuned window had a hottest-zone median of
58.838 C. Devfreq residence counters recorded 227904 ms at 400 MHz,
2340 ms at 800 MHz, 3016 ms at 1200 MHz and 6772 ms at 1800 MHz.
The fan command stayed unchanged. The restored window began with retained
cooling from the tuned window and was still warming. It is not a second
fully settled baseline. The observation supports DRAM clocking as a
contributor to idle heat without establishing an ambient-controlled
temperature reduction or a power saving.

## Bounded opt-in profile

`tools/thermal_probe.py` is a read-only standard-library sampler. It reports
process names and counter deltas without command lines or environment data.
Save its output outside the checkout.

```sh
python3 -I -B tools/thermal_probe.py --inventory
python3 -I -B tools/thermal_probe.py --seconds 120
```

`tools/thermal_lease.py` is intentionally narrow. It checks the board model,
driver, compatible string, available governor and original `performance`
setting. It refuses a different baseline. Use it only with explicit local
authorization for this system-wide, temporary DRAM setting.

```sh
sudo -n /usr/bin/python3 -I -B tools/thermal_lease.py --seconds 900
```

Keep its standard input open while the unprivileged benchmark controller
runs the guarded workload. A newline or EOF ends the lease. The independent
guardian restores and reads back the original value on normal close, owner
termination or the bounded deadline. The maximum lease is 1800 seconds.
The controller must collect the rollback result and remove its own temporary
workspace even if result fetching or parsing fails. No unattended scheduler
or persistent service is needed. A kernel failure or loss of power cannot
be recovered by a user-space guardian.

Allow low-activity dwell before workers. This campaign used a stricter 59 C
start target, three consecutive samples and post-preparation cooling.
Keep all eight sensors healthy, the independent 68 C stop, bounded process
timeouts and whole-worker-group cleanup. Stop the hardware campaign after
any actual safety cutoff. Passive admission expiry is a different outcome.
The demand governor is allowed to raise DRAM frequency during inference.
Do not cap it to the quiet clock or infer inference speed from idle clocks.

## Actual guarded inference

The tested source was `f32e89096a84924d6186fd86866685f3936a5986`.
Each candidate used the same original 6 kbit/s fixture with 190560 stereo
frames at 48 kHz. Four full 150-token segments each release 47520 frames.
A two-token CPU tail releases the final 480 frames. The sample-clocked
file sink used a 0.99-second starting reserve. No physical audio was played.
Calls were paced without catch-up bursts and had a separate warmup.

| Check | NPU call | Waveform SNR | Hardware evidence | Outcome |
| --- | --- | --- | --- | --- |
| Stage-3 isolated invocation | 882.94 ms | 68.26 dB through CPU remainder | One new NPU interrupt | Passed |
| Stage-3 four-block playback | 866.06–912.24 ms per full block | 67.70 dB for complete WAV | Five new interrupts including warmup | Correct, below real time |
| Stage-2 isolated invocation | 521.93 ms | 71.21 dB through CPU remainder | One new NPU interrupt | Passed |
| Stage-2 playback attempt | No completed measured block | No completed WAV | Two new interrupts | Stopped at 68.617 C |

Stage-3 full-block decoder times were 1526.35, 1851.19, 2028.01 and
2016.21 ms. Enqueue times relative to measured playback origin were
1539.04, 3398.38, 5434.12, 7458.33 and 7515.56 ms including the tail.
All four full calls missed the 990 ms stride. The sink started after
1.53911 seconds and recorded three underruns totaling 2.94926 seconds.
Scheduler lateness was only 0.663 ms. This was a byte-producing functional
test, not a real-time pass disguised by a longer initial queue.

The complete stage-3 WAV has SHA-256
`aa66911b33dd6f4a30ec80d90c4b684f11e85f7cf3bdbe8d8573faae923f20d7`.
It lasts 3.97 seconds with no clipping and maximum error of nine PCM counts
against the usual decoder. Measured wall time including the file sink was
8.49622 seconds and process CPU time was 4.05482 seconds. Peak RSS was
286180 KiB. Setup took 14.94217 seconds under the paced preparation guard,
followed by cooldown. Warmup took 2.16192 seconds. These costs are separate
from the measured segment times.

The stage-3 active phase began at a hottest-zone reading of 58.776 C,
peaked at 64.542 C and finished at 63.612 C. The stage-2 attempt began at
58.714 C. Its warmup completed in 974.80 ms, then the independent monitor
observed 68.617 C on the big-CPU zone and killed the worker group. The NPU
zone read 59.396 C at that sample and peaked at 61.380 C during the active
attempt. The 68.617 C value is not an NPU temperature. No
measured block completed. A short warmup is not a real-time playback result.
The last read after termination was 61.814 C. The transient cutoff is
retained as a safety event despite the subsequent lower reading.

This ended all hardware workloads for the campaign. INT16 and the original
full-FP16 demand-governor control were not run. Their offline preparation
does not constitute hardware evidence. The private rerun commands now refuse
hardware contact after the recorded campaign stop. No hot retry was made.
Both leases restored `performance` with successful readback and both
temporary workspaces were removed.
The final read-only verification confirmed both workspaces absent, DRAM
back at 1800 MHz under `performance`, both CPU governors still `ondemand`
and the fan command still 255. No NPU interrupt occurred during its
30-second observation. No further inference followed the safety cutoff.

## CPU attribution limits

The CPU front increased from 258.57 ms in the first stage-3 block to
633.24, 751.47 and 738.10 ms. The CPU remainder stayed between 313.36 and
353.68 ms. NPU profiles remained between 865236 and 911830 microseconds,
with cycle counts consistent with about 1008 MHz. The slow complete calls
cannot be explained by NPU time alone.

Read-only snapshots confirmed a little-CPU maximum of 416 MHz and cooling
state 8 out of 8 near the existing 60 C CPU thermal trip. CPU governors
remained `ondemand`. Before stage-3 preparation the sampled little/big clocks
were 416/2002 MHz and after playback they were 1014/416 MHz. Those are
endpoint samples, not the clock or core used by each convolution.
The completed trial did not log decoder placement or per-segment CPU
residence. Throttling and migration remain plausible contributors, not
measured explanations of each slowdown. No CPU cap or protection was changed.

A private instrumented guard was prepared and tested offline to record
worker placement, policy limits and time-in-state every half second.
Its actual use was cancelled after the cutoff. The next comparison needs
confirmed cooling and a newly authorized campaign. Keep identical inputs,
trace those fields across each segment and include the full-FP16 control
before separating partition cost from clocking or placement effects.

## Validation and sources

Offline tests exercise telemetry arithmetic, PID reuse, normal rollback,
owner termination and lease timeout with disposable files. They require no
root privileges or board contact. The private controller also exercises
collection, parsing and staging failures with a fake SSH transport.
The final optional suite passed 97 tests. The dependency-free suite retains
15 optional skips. Additional offline tests reject an ended campaign before
any SSH process and check private controller cleanup after errors.

- [Matched DRAM driver](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/devfreq/sun55iw3-devfreq.c)
- [Matched thermal driver](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/thermal/sunxi_thermal.c)
- [Linux devfreq](https://docs.kernel.org/driver-api/devfreq.html)
- [Linux CPU frequency](https://docs.kernel.org/admin-guide/pm/cpufreq.html)
- [Linux CPU idle](https://docs.kernel.org/admin-guide/pm/cpuidle.html)
- [Linux runtime power management](https://docs.kernel.org/power/runtime_pm.html)
- [Radxa fan interface](https://docs.radxa.com/en/cubie/a7z/hardware-use/fan)
- [Linux pwm-fan interface](https://docs.kernel.org/hwmon/pwm-fan.html)

The [partition report](NPU-OPTIMIZATION.md) documents the candidate graphs.
The [hardware playback report](NPU-PLAYBACK.md) retains earlier results.
The later [benchmark-only campaign](BENCHMARK80.md) uses an explicitly
authorized 80 C guard profile and preserves this campaign's stop record.
