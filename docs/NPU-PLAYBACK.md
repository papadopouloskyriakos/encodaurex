# Guarded NPU playback

This guide records the first FP16 hardware milestone. For the later INT16
configuration, long-run results and explicit ALSA output, see the
[bounded playback profile](PLAYBACK.md).

The optional hybrid decoder runs the real four-stage EnCodec suffix through
VIPLite on the A733. The CPU handles the codebooks, first convolution, LSTM,
normalization scales and overlap. Short segments use the existing CPU decoder
at their actual length. There is no CPU fallback for a failed NPU call.

The first device validation established correct hardware execution. It did
not establish sustained real-time playback. The full suffix alone took
1.075 seconds in the initial check. A regular segment has a 990 ms budget.

This work leaves v1, v2 and the existing CPU commands unchanged. No audio
device, mixer or network audio service is opened by the commands below.

## Measured board result

This initial A733 trial used kernel 6.6.98-8-aw2511, the stock NPU driver,
one CPU inference thread and disabled ORT spinning. CPU placement and
system frequency policies were left unchanged. HDMI and DisplayPort were
disconnected. Cooling was not physically confirmed.

The small four-value ReLU control returned exactly `[0, 0, 1, 3]` for
`[-2, 0, 1, 3]`. Its NBG SHA-256 is
`9e6b65177b2546d759fa80dcd8e63e8633178929ae4d68a744904f440b73e507`.
The interrupt count increased from 0 to 1. The full suffix check increased
it from 1 to 2 and reported 1074360 microseconds and 1082846454 cycles.
Its saved feature input matched the earlier simulator fixture exactly.
Against official FP32 output it gave 55.557 dB SNR, at most 24 PCM counts
of error after scaling and no clipping. The hardware result was close to,
but not byte-identical with, the simulator output.

The playback excerpt was original generated stereo music with 95520 frames
at 48 kHz. Its 6 kbit/s ECDC file was 1588 bytes, or 6.383920 kbit/s including
container overhead. It contained two 150-token segments and a two-token
tail. The same music, file, one-thread settings, warmup, pacing, 0.99-second
startup reserve and clocked file sink were selected for both board trials.

| Current 6 kbit/s trial | Hybrid | CPU control |
| --- | --- | --- |
| Highest zone at guard release | 61.814 C | 62.000 C |
| Outcome | Completed | Thermal cutoff |
| Warmup | 1.264203 s | Completion not recorded |
| Full measured segment times | 1.255235 s, 1.287172 s | No completed block record |
| CPU front times | 0.150937 s, 0.144262 s | Unavailable |
| NPU call times | 1.100546 s, 1.139161 s | Not used |
| Short CPU tail | 0.012418 s | Not reached or not recorded |
| Measured process CPU time | 0.370558 s | Unavailable |
| Measured wall including clocked consumption and file close | 3.624804 s | Incomplete |
| Peak RSS | 219344 KiB | Unavailable |
| Completed audio | 1.990000 s | No published WAV |
| Block starvation | One gap of 0.305981 s | Incomplete |
| Maximum sink scheduler lateness | 0.000603 s | Incomplete |
| Interrupt change including warmup | 2 to 5 | 5 to 5 |

The hybrid playback phase peaked at 66.788 C on the big CPU zone, 65.667 C
on the little CPU zone and 64.542 C on the NPU zone. The 68 C guard triggered
839 ms after release in the CPU control when a reading jumped to 69.089 C.
Polling is not a physical temperature clamp. The worker was killed and
reaped. No further board workloads were run, including the planned 3 kbit/s
control. The stopped run did not retain a completed warmup or segment record,
so there is no fair measured CPU latency or thermal-efficiency ratio from
this pair. Earlier CPU timings are a separate historical experiment.

The hardware WAV has SHA-256
`c50064a3829e087c64635e0badc968b5db1700121d0ab6ba47ddb39e10af82ff`.
It has 95520 stereo 16-bit frames, no clipped samples and a float peak of
0.359827 before PCM rounding. Against the official clean codec result,
full-waveform SNR was 55.493 dB, RMS error was 5.765 PCM counts and maximum
error was 29 counts. The WAV retains every sample. The wall-clock underrun
is recorded separately and is not encoded as inserted silence.

The actual board audio and arrival times were replayed on the host. A
0.99-second reserve reproduced a 0.306053-second gap. The calculated minimum
reserve was 1.572072 seconds. Adding a margin and selecting 1.73 seconds
gave gapless clocked consumption of the identical PCM bytes. This second
result is a host replay of a finite measured trace, not another board run
and not sustained real-time performance.

The board workspace, extracted dependencies and models were removed.
No workspace process remained. The NPU returned to suspended state with
interrupt count 5. No driver, operating-system or audio setting was changed.
The main remaining limits are suffix latency and unconfirmed cooling.
These short results do not establish energy savings or steady-state heat.

## Runtime and artifacts

Use the private artifacts from the [NPU investigation](NPU-INFERENCE.md).
The validated NBG contains the complete phase-convolution suffix. Its SHA-256
is `37f2ef224030336a19328b4c642ba79c0b6e184243310e1498886ed09364937b`.
It has one FP16 input with WHCN shape `[150, 1, 512, 1]` and one FP16 output
with shape `[48000, 1, 2, 1]`. Their byte counts are 153600 and 192000.

The binding accepts the pinned official A733 v3 runtime libraries from
ai-sdk commit `fc90006d0f6569da2f6726c2d8395877686f5aca`. Those libraries are
not distributed here. The runtime hashes are checked before loading.
VIPLite reports API `0x20003`, software `2.0.3.2-AW-2024-08-30` and chip
`0x1000003b`. The displayed kernel module version `1.13.0` did not prevent
this matched runtime from executing correctly.

`encodaurex.viplite` uses the documented network and buffer APIs. It checks
the NBG hash and target, runtime version, hardware target, tensor rank,
shape, data type and quantization. A 3000 ms network timeout is set through
the documented API. Every return status is checked. One network and its
mapped input and output buffers are reused until cleanup.

A small host C program compiled against those exact v2.0 headers confirmed
the ctypes layout. `BufferParams` is 48 bytes with field offsets
`0, 4, 28, 32, 36, 44`. `Profile` is 8 bytes with offsets `0, 4`.
The same check confirmed all used enumeration values.

The CPU side needs the existing optional NumPy and ONNX Runtime environment.
The board evaluation used the previously verified arm64 Python 3.13 wheels
for NumPy 2.2.6 and ONNX Runtime 1.32.0. Wheels were extracted into a private
temporary dependency directory. No system package was installed. Neither
PyTorch nor the training checkpoint is needed on the playback device.

## Run a short clip

Use a private working directory. Supply the verified static split, dynamic
CPU model, NBG and official runtime libraries. `PYTHONPATH` can include a
private directory of already verified optional dependencies.

```sh
export LD_LIBRARY_PATH="$RUNTIME"
python3 -B tools/guard_npu.py --output "$REVIEW/hybrid-6k" --timeout 20 -- \
  python3 -B -m encodaurex.hybrid "$REVIEW/input-6k.ecdc" "$REVIEW/hybrid-6k.wav" \
  --split "$SPLIT" --fallback "$CPU_MODEL" --library "$RUNTIME" --nbg "$NBG" \
  --pace --clocked --warmup --reserve 0.99
```

For the matched CPU control use the same file, pacing, startup reserve and
sink. Give it a new output directory and WAV name.

```sh
python3 -B tools/guard_npu.py --output "$REVIEW/cpu-6k" --timeout 20 -- \
  python3 -B -m encodaurex.hybrid "$REVIEW/input-6k.ecdc" "$REVIEW/cpu-6k.wav" \
  --backend cpu --fallback "$CPU_MODEL" --guarded \
  --pace --clocked --warmup --reserve 0.99
```

For your own music, first create a supported ECDC file with the existing
[codec commands](VIRTUAL-PLAYER.md). Begin with a short clip. The NPU model remains
the same at 3 and 6 kbit/s. Codebook work stays on the CPU.

Without `--clocked`, the command writes an offline WAV. Without `--pace`,
decoding runs as quickly as it can. Those settings are useful for host tests
but do not make an uncooled device safe. The hardware CLI requires the guard.

## Timing and safety

`--pace` spaces actual decoder starts by at least 990 ms. A late segment
does not cause a catch-up burst. `--clocked` consumes stereo PCM on a 48 kHz
sample clock in 10 ms chunks and writes the unchanged samples into a WAV.
This is a timed file sink, not evidence of physical listening.

The clock starts at the later of first block availability and the measured
playback origin plus `--reserve`. The default reserve is 0.99 seconds.
Two blocks can wait in the queue while one is consumed. Backpressure blocks
the producer. Records distinguish availability, enqueue, dequeue and
scheduled consumption times. A late block creates an explicit underrun
and gap. Scheduler lateness is reported separately. No samples are removed,
repeated or replaced with silence. The WAV preserves the complete signal
but does not encode the modeled wall-clock gaps.

For a finite clip, a useful reserve estimate is the maximum of each block's
availability time minus its sample offset in seconds, plus a margin.
That estimate can demonstrate buffered playback of a short clip even when
inference is slower than real time. It cannot establish sustained playback.

The guard requires three fresh readings at or below 62 C from every thermal
zone. It reads all zones about every 50 ms during the test and aborts at
68 C, sensor failure or a bounded timeout. CPU preparation runs in short
slices before a separate cooldown. NPU initialization and inference are
not paused inside a claimed timing result. Warmup is reported separately.

The worker has its own process group. Signals and lost-parent detection
terminate it. A failure to reap is reported rather than hidden. Do not retry
after a thermal cutoff or driver hang. Nothing here changes the governor,
frequency limits, driver, boot configuration or thermal protections.

`thermal.jsonl` and worker records use the same absolute monotonic clock.
The guard saves initial, admitted, test-start, peak and final readings,
clock snapshots and `vipcore_0` interrupt counts. Worker logs preserve each
completed segment even if a later operation fails. Final JSON is on stdout
and segment diagnostics are on stderr. Existing outputs are never replaced.

## Host regression checks

The core suite runs without optional dependencies or any hardware access.
After the device cutoff, added phase logging and startup-wait cancellation
were tested only on the host. The hardware measurements above were retained
without another device run.

```sh
python3 -S -B -m unittest discover -s tests -v
```

Use the existing isolated neural environment for real-model parity. The
three variables select locally verified artifacts and never download them.

```sh
ENCODAUREX_TEST_WEIGHTS="$WEIGHTS" \
ENCODAUREX_TEST_ONNX="$CPU_MODEL" \
ENCODAUREX_TEST_SPLIT="$SPLIT" \
OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
python3 -B -m unittest discover -s tests -v
```

The added tests cover the native ABI, artifact hashes, reusable buffers,
bad runtime interfaces, cleanup after failure and sensor loss. The clocked
sink tests cover preserved PCM, starvation, startup reserve, bounded queues,
sink failure and interruption of a long startup wait. Optional real graphs
check both rates, short tails and the FP16 boundary through a CPU proxy.
That proxy is a host correctness test and does not claim NPU execution.

## Primary references

- [Radxa vpm_run and runtime selection](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-vpm-run)
- [Pinned official example](https://github.com/ZIFENG278/ai-sdk/blob/fc90006d0f6569da2f6726c2d8395877686f5aca/examples/vpm_run/vpm_run.c)
- [Pinned VIPLite v2 headers](https://github.com/ZIFENG278/ai-sdk/blob/fc90006d0f6569da2f6726c2d8395877686f5aca/viplite-tina/lib/aarch64-none-linux-gnu/v2.0/inc/vip_lite.h)
- [Official EnCodec implementation](https://github.com/facebookresearch/encodec)
- [ONNX Runtime CPU threading](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)
