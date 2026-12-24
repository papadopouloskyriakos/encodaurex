# Bounded A7Z playback profile

This opt-in foreground controller runs the verified full INT16 DFP13 decoder
on the A733 NPU. The CPU front and short tails run on A76 cores 6 and 7.
It accepts ordinary 48 kHz stereo ECDC files at 3 or 6 kbit/s without a
reference PCM hash. The existing modem and offline commands are unchanged.

This is a bounded experimental launch profile. It is not a boot service,
an unattended daemon or a substitute for confirmed physical cooling.

## Native C++20 worker

Set `"engine": "native"` to use C++ for ECDC parsing, CPU inference, VIPLite
inference, overlap-add, pacing and PCM output. The native package also uses
C++ for the foreground controller, independent thermal guard and bounded clock
lease. It does not import Python, NumPy or PyTorch. Use the retained reference
release for older profiles that do not explicitly select the native engine.
Never launch the worker directly or run the whole controller with sudo. The
browser's **Listen** action runs a separate CPU file job and plays in the
browser, not on the HAT.

Build on the target with the matching ONNX Runtime and VIPLite v2 SDK headers
described in [NPU playback](NPU-PLAYBACK.md). Install to a new owner-private
prefix, not over the active release. On the bench build leave the player
optional. On a player release require it so a missing SDK fails the build.

```sh
cmake -S . -B "$build" -DCMAKE_BUILD_TYPE=Release \
  -DENCODAUREX_NATIVE_PACKAGE=ON -DENCODAUREX_REQUIRE_PLAYER=ON \
  -DENCODAUREX_ORT_INCLUDE_DIR="$ort_headers" -DENCODAUREX_VIP_INCLUDE_DIR="$vip_headers"
cmake --build "$build" --parallel 2
cmake --install "$build" --prefix "$release"
"$build/encodaurex-package-test" "$release"
```

Keep `runtime/libonnxruntime.so.1.32.0` and its license notices in the
release prefix. Supply the matching private split graph, CPU fallback graph,
DFP13 candidate and vendor libraries via the configuration below. These
assets are not included in Git. The player finds its own decoder library
relative to its installed executable, not the build directory or caller's
working directory. No linker-cache or system Python changes are needed.

The board administrator installs the verified frequency lease under
`/usr/local/libexec/encodaurex-frequency-lease` in a root-controlled path.
No sudo rule should point into a user-writable release. Leave prior releases
and their root-owned safeguards intact. Do not start a native run while a
reference lease or another board workload is active.

Use the selected player's private profile and a new result directory. The dry
run must name the worker inside that release. Check the completed run against
the independently archived PCM. The receipt verifier only reads files.

```sh
"$release/bin/encodaurex-profile" "$config" --output "$ea_results" --dry-run
"$release/bin/encodaurex-profile" "$config" --output "$ea_results"
"$release/bin/encodaurex-profile-receipt" "$ea_results" "$input" "$reference" playback
```

Use `validation30` instead of `playback` for the clocked 30-minute run. Add
`--device hw:V3,0` for a normal direct HAT submission. The WAV and stream
digest are taken before software gain. Neither proves audibility. Stop on
a thermal safety abort or driver hang. Do not discard a degraded receipt or
weaken the profile to make a test pass. Change the foreground `current` link
only while idle and restored. Keep its previous target for rollback. This
link does not control `bench-current`, the HAT mixer guard or the web service.

On 23 December 2026 the native 6 kbit/s worker completed 454 fixture cycles
at the default 990 ms reserve. The clocked sink consumed 86,514,240 stereo
frames in media order. The combined PCM hash matched 454 repetitions of the
independently archived hardware WAV. There were 1,816 NPU blocks, 454 CPU
tails, 1,817 NPU interrupts including warmup, no missed deadlines and no
queue gaps. The hottest of eight zones reached 57.970 °C. The final thermal
bin qualified for equilibrium. Protection settings matched before and after,
the lease rolled back and the original CPU ceiling and DRAM governor were
read back. This is a sustained NPU and software sink result, not a sustained
ALSA, listening or tape result.

Separate short 3 and 6 kbit/s runs each returned all 190,560 stereo frames
byte-for-byte against their own archived hardware WAV. A direct `hw:V3,0`
check submitted 190,560 frames with software gain 1/16. The ALSA sink
drained and closed, with no XRUNs or suspends. All mixer controls matched
the baseline afterwards. This verifies submission, not sound at a speaker.

The first installed 3 kbit/s check finished playback and rolled back the
lease, but failed its 120-second final CPU readback. The kernel still showed
416 MHz at the deadline. A separate read then observed 2002 MHz, DRAM
performance, unchanged mixer values and both PCMs closed. That run remains
failed. The controller now allows up to 180 seconds of **read-only** final
observation after closing the lease. It still fails unless it actually sees
the full ceiling. No lease, thermal limit or active playback window was extended.

## Prepare a private configuration

Use the verified model bundles and isolated CPU runtime described in the
[NPU guide](NPU-OPTIMIZATION.md) and [CPU guide](CPU-INFERENCE.md).
The profile requires the exact tested full INT16 graph and DFP fractional
position 13. It refuses incompatible manifests, dimensions and graph hashes.
Keep models, input audio, configuration and results outside Git.

Create a JSON file in that private workspace. Paths are relative to the
configuration file or absolute. Replace the input hash with the SHA-256
of your ECDC file. No reference WAV or known decoded checksum is needed.

```json
{
  "mode": "playback",
  "input": "music.ecdc",
  "input_sha256": "REPLACE_WITH_THE_INPUT_SHA256",
  "split": "split",
  "fallback": "cpu",
  "candidate": "candidate",
  "library": "lib",
  "seconds": 1800,
  "alsa_device": "hw:allwinnerhdmi,0",
  "gain": 0.1
}
```

Choose the hardware PCM only after checking the actual card, connector and
receiver. This example does not select a mixer route or establish that a
monitor is connected. The controller never changes mixer levels. Software
gain defaults to one tenth and cannot exceed one quarter. The unattenuated
PCM checksum remains available for comparison.

For a configured ULTRA V3, select `hw:V3,0` instead. The sink chooses the
native sample width. Do not substitute `plughw` or change the system default.

Omit `alsa_device` for a silent clocked file sink. For an explicit software
test, use `alsa_device` set to `null` and `software_alsa_test` set to `true`.
The null plugin is never counted as hardware playback.

Ordinary ALSA playback does not retain a decoded audio file. Set
`capture_wav` to `true` to retain an unattenuated WAV for a controlled check.
The silent file sink always creates a WAV. Failed output is not published as
a complete WAV. Every mode records checksums, block timing and sink events.

## Invoke the controller

Run as the normal user. The existing authorized noninteractive `sudo` path
is used only for the fixed, reviewed lease helper. The player and thermal
guard remain unprivileged. There is no password prompt or account change.

```sh
"$release/bin/encodaurex-profile" "$ea_config" --output "$ea_results" --dry-run
"$release/bin/encodaurex-profile" "$ea_config" --output "$ea_results"
```

The dry run validates configuration, input integrity and bounds without
opening devices, reading board controls or invoking privilege. The output
directory must be new. These commands need no Python environment. For the
older reference controller use `tools/playback_profile.py` in the retained
reference release, never alongside a native lease.

The configured duration is a hard playback bound from 1 through 1800 seconds.
The file must fit that duration. The controller never silently truncates a
longer file. It uses a single model, a single 990 ms startup reserve, absolute
media-clock release and a two-block software queue. A missed release can
recover its schedule rather than accumulating sleep overshoot.

For normal playback only, set `buffered` to `true` in the configuration.
This selects exactly 1.98 seconds of startup reserve and three queue slots.
The direct worker equivalent is `python3 -m encodaurex.live --buffered` with
the other required arguments. No arbitrary reserve or queue size is accepted.
The default remains 990 ms and two slots. `validation30` rejects this option.
There is no automatic switch after a gap. Heartbeats, fixed deadlines and
profile results record the selected reserve and queue capacity.

This option passed real-model file and ALSA-null parity checks on the host.
It also eliminated the recorded long-run gap in an offline timing replay.
That is a modeled mitigation for the observed delay, not another board run
or evidence that filesystem or scheduling stalls have been eliminated.

## Temporary controls and rollback

The profile observes the original 2002000 kHz ceiling before it requests
1014000 kHz on policy6. It leaves `ondemand`, minimum frequencies, LITTLE
policy, online cores, fan commands and all kernel thermal protections alone.
Kernel cooling remains free to lower the effective maximum. DRAM uses
`sunxi_actmon` only during the lease.

An independent guardian arms before either write. Its separate `playback30`
profile lasts exactly 2700 seconds. It never renews or extends a live lease.
The older 1800-second lease mode and default 68 C guard remain unchanged.
The controller restores the original requested CPU ceiling and DRAM
`performance` on completion, failure, interruption, parent loss or timeout.
It verifies restoration and separately observes the unrestricted ceiling.
If that bounded CPU observation times out, the result records the observed
effective ceilings and an explicit failed verification. DRAM and protection
readbacks still run. The controller exits nonzero and preserves the audio
verdict and verified guardian rollback separately from the cleanup failure.

The unrestricted guard monitors all eight sensors, CPU cap, governor,
kernel protection maps, worker progress, lease process identity and deadline.
Admission requires three readings at or below 59 C both before and after
paced preparation. Active stops are 80 C for SoC and idle zones and 45 C for
the skin zone. Invalid sensors, a lost lease or monitor, changed protections
and stalled progress fail closed. Worker groups are reaped before rollback.
The profile reserves teardown time before the independent lease expires.

## Thirty-minute validation

Set `mode` to `validation30`, set `seconds` to 1800 and provide `reference`
and `reference_sha256` for the verified 3.97-second fixture. Omit ALSA.
This explicit mode repeatedly decodes the original codes with no PCM cache.
It checks every clip against the verified hardware output and retains small
periodic snapshots. It does not stop when equilibrium is first detected.
The ceiling finishes the current clip and drains the one continuous queue.

The [previous equilibrium rule](SUSTAINED.md) is unchanged. Thirty-second
medians over the latest five minutes must have absolute fitted slope at most
0.10 C per minute and early-to-late change at most 0.5 C for all five physical
zones and the hottest of eight. Three consecutive checks must pass, with a
qualifying check at or after ten minutes. Later failures remain recorded.
Thermal equilibrium and gapless audio are separate results.

## Measured thirty-minute result

The original 990 ms trial completed 1802.38 seconds of decoded audio in
1803.873 seconds of measured wall time. It produced 2270 blocks across 454
repeated clips. Every clip and the entire sink stream matched the previously
verified INT16 PCM. There were no clipped samples. The NPU interrupt count
increased by 1817, covering warmup and 1816 full-segment calls.

Audio was degraded. Two fixed deadlines were missed and one software queue
underrun added 501.715 ms. Full-segment inference had a 459.670 ms median,
503.865 ms P95 and 518.262 ms maximum. The final five minutes had no new
misses. These compute results do not erase the observed gap.

The hottest zone peaked at 76.464 C and the NPU zone at 73.042 C. The thermal
rule first qualified at 1290 seconds. Qualifying checks continued through
1470 seconds and recurred from 1590 through 1650 seconds. The final check at
1800 seconds failed because the five-minute temperatures were still falling
faster than the rule permits. A final settled plateau was not established.
All kernel protections remained enabled. Rollback restored DRAM performance
and the original requested 2002 MHz ceiling, with a separate unrestricted
readback. The target staging was removed.

The queue gap starts at media time 343.4 seconds, on zero-based block 432.
The preceding block recorded completion at 342.913618 seconds. The next
pacer was not entered until 344.381393 seconds. Its pacing wait was zero.
Block 432 then spent 237.370 ms in the CPU front and 260.248 ms in the NPU,
with 502.311 ms total inference. Block 433 inherited the delay and also
missed its fixed deadline. The short tail then helped recover the source
schedule. There was no second queue gap.

The unexplained 1.468-second interval includes logging, heartbeat writes,
overlap bookkeeping and possible descheduling. It is not measured as a
pacer sleep, inference or periodic clip snapshot. Sampled policy6 limits
fell from 1014 to 416 MHz during that interval, with the CPU frequency cooling
state changing from 0 to 11. The sampled current frequency was 416 MHz.
Only two worker CPU ticks accumulated between two coincident samples.
These observations do not identify a blocking syscall or establish that
kernel cooling caused the delay. New normal-playback records include the
previous log and heartbeat durations to narrow that distinction next time.

The fixed recorded-arrival replay reproduces the gap. A bounded model using
the same measured service and inter-block delays gives about 6.666 ms of gap
at a 1.485-second reserve, and no gap at 1.98 seconds with three slots or
2.97 seconds with four slots. Only the fixed 1.98-second option is exposed
for normal playback. The reported board trials retain 990 ms throughout.

## ALSA evidence and limits

The optional sink uses the installed ALSA library for nonblocking 48 kHz
stereo output. It prefers native `S16_LE`. On a device that rejects that
format but supports `S32_LE`, it puts each signed 16-bit sample in the high
16 bits of a 32-bit word. Channel order and level stay unchanged. No ALSA
format conversion or resampling is requested. `alsa.parameters.format`
records the hardware width. `submitted_pcm_sha256` still covers the quiet
16-bit PCM supplied to the sink. The sink checks negotiated parameters,
handles partial writes and backpressure, bounds waits and drain, and records ALSA state,
delay, availability and readable kernel hardware pointers. It never opens
capture devices. A busy output is an error rather than something to seize.

On 2026-12-23 the project sink wrote directly to `hw:V3,0` on the Cubie
A7Z with kernel `6.6.98-8-aw2511`. A separate native capture read the I²S
controller's internal loop. With capture opened first and then with playback
opened first, each run matched all 354,904 stereo marker and modem frames
and all 288,000 frames of a six-second decoded stereo music clip at one
eighth level. The v2 transport returned all 4,640 compressed bytes with no
repairs. Both runs completed drain with zero reported XRUNs. With the loop
off the marker was absent. Outputs were muted and the previous mixer settings
were restored. This tests the sink, not live neural decoding, the analog
headphone and line jacks, or tape.

EPIPE and suspend events are counted. Recovery is bounded and explicitly
marks that queued frames may have been lost. A recovered event produces a
degraded top-level result and a nonzero exit. Failed drain or close is a
failure. Software queue starvation and ALSA XRUNs are separate measurements.
ALSA buffer delay is separate from the 990 ms software startup reserve.

Nonblocking drain is requested once. The sink then observes `DRAINING` until
the PCM reaches `SETUP`, with the final delay and hardware pointer recorded.
It does not repeatedly issue drain or count drop and close as completion.
XRUN, suspension, disconnect, pending frames or timeout fail this check.

The first 80-second hardware attempt accepted all 3840000 stereo frames and
showed advancing hardware pointers. It had no queue gaps or reported ALSA
XRUNs, but failed the drain timeout. Its implementation incorrectly waited
for repeated nonblocking drain calls to return zero. Linux can return
`EAGAIN` after successful drain initialization, so that was not a valid
completion test. The failed attempt remains failed and its incomplete WAV
was not retained. The corrected state-based path has separate regression
tests for completion and bad terminal states.

One corrected 80-second retry completed with the same 990 ms reserve and
the real `allwinnerhdmi` hardware PCM. All 81 blocks and 3840000 frames were
accepted with no fixed misses, queue underruns or ALSA XRUNs. Drain was
requested once and returned `EAGAIN`. Over 191.511 ms the hardware pointer
reached 3840000, the state changed from `DRAINING` to `SETUP` and kernel
delay reached zero. Close returned zero and no drop was used. The NPU
interrupt count increased by 81. Full-segment inference median/P95/max was
462.626/468.359/475.927 ms. Hottest and NPU peaks were 68.440 and 65.224 C.

The retained unattenuated PCM hash matches the stream hash from attempt A.
Against the clean FP32 codec WAV, SNR was 57.403 dB, RMS error was 4.651 PCM
counts and maximum error was 1127 counts. Peak magnitude was 13569 with no
clipped samples. The hardware submission used software gain 0.1. These
numerical checks do not replace listening or establish lossless inference.

Both HDMI and DP remained disconnected and no valid receiver capability
was exposed. The retry proves hardware PCM progress and completed drain,
with no claim of downstream sound. Guardian rollback restored the requested
2002 MHz ceiling and DRAM performance. The retry's controller timed out
waiting to observe the unrestricted effective ceiling and exited nonzero.
That original error remains in the evidence. A later independent read-only
check observed 2002 MHz after 76.027 seconds and confirmed unchanged
protections, closed PCM and no remaining worker or staging. The kernel
remained free to lower its effective cap again.

Driver acceptance, advancing hardware pointers, a connected receiver and
human audibility are different checks. A disconnected HDMI PCM can exercise
the hardware interface without proving that sound reached a speaker.

## References

- [ALSA PCM interface and transfer behavior](https://www.alsa-project.org/alsa-doc/alsa-lib/pcm.html)
- [ALSA PCM API](https://www.alsa-project.org/alsa-doc/alsa-lib/group___p_c_m.html)
- [ALSA 1.2.14 public interface](https://github.com/alsa-project/alsa-lib/blob/v1.2.14/include/pcm.h)
- [ALSA hardware drain implementation](https://github.com/alsa-project/alsa-lib/blob/v1.2.14/src/pcm/pcm_hw.c)
- [Linux nonblocking drain state handling](https://code.googlesource.com/linux/torvalds/linux/+/23eb7901811a06805ec7d6e766dd82f083d03204/sound/core/pcm_native.c)
- [Linux 6.6 CPU frequency controls](https://docs.kernel.org/6.6/admin-guide/pm/cpufreq.html)
- [Radxa VIPLite execution and profiling](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-vpm-run)
