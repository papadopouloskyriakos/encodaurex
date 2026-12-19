# Optional CPU inference

This path decodes real 48 kHz stereo EnCodec with ONNX Runtime. It needs no
PyTorch, torchaudio or EnCodec package during playback. The original reference
codec and v1/v2 modem commands remain available. The CPU commands in this guide
do not open an audio device. These CPU-only trials did not establish sustained
real-time operation on the A7Z. See the later [hybrid playback profile](PLAYBACK.md)
for the NPU path, ALSA output and its measured limitations.

## Prepare a model and an isolated runtime

First prepare the reference environment and verified checkpoint described in
the [virtual-player guide](VIRTUAL-PLAYER.md). Keep all environments, exported
models and music outside Git. Export is an explicit host operation.

```sh
"$ea_python" -m pip install onnx==1.24.0 onnxruntime==1.32.0
"$ea_python" -m encodaurex cpu export "$ea_review_dir/cpu-model" \
  --weights "$ea_weights"
```

The tested exporter used Python 3.11.2, torch 2.8.0+cpu, EnCodec 0.1.1 and NumPy
2.2.6. Export verifies the checkpoint's pinned full SHA-256 before loading it.
It checks the ONNX graph and compares twelve segment cases against the official
decoder before publishing a new model directory. Existing directories are
refused. `decoder.onnx` and `manifest.json` travel together. Runtime verifies
the graph size, SHA-256, metadata and interface before inference. The manifest
ties the graph to the checkpoint and export settings. It is not a signature
from Meta, so accept model directories only from a trusted local export.

The final native graph is 31,887,486 bytes with SHA-256
`b08be5e3cab6c5cc0d40a62fb374397ba35a9012f1c9b97b5e97a830f7e7b57b`.
Weights and exported graphs are not included in this repository or relicensed.

An isolated playback environment needs only the runtime dependencies. The
following uses an already available pip to populate a private venv, including
systems where `ensurepip` is absent. It does not install into system Python.

```sh
ea_runtime="$ea_review_dir/cpu-runtime"
python3 -m venv --without-pip "$ea_runtime"
python3 -m pip --python "$ea_runtime/bin/python" install --only-binary=:all: \
  onnxruntime==1.32.0 numpy==2.2.6 flatbuffers==26.12.11 \
  packaging==26.4 protobuf==7.37.1
ea_cpu_python="$ea_runtime/bin/python"
```

The tested CPU runtime supports the development host and Linux ARM64 Python
3.13.5. The modem core still targets Python 3.9+, independently of these optional
wheel requirements. The A7Z trial used the same pinned runtime dependencies
unpacked into a private directory. Each wheel was checked against its official
PyPI SHA-256 before transfer. No target system package was installed.

## Decode or stream your audio

Record your own 48 kHz, 16-bit stereo WAV through the existing reference encoder
and virtual tape writer. The current record command accepts up to 120 seconds.
The CPU ECDC reader itself accepts up to six hours within the WAV length limit.

```sh
"$ea_python" -m encodaurex player record /path/to/your-stereo.wav \
  "$ea_review_dir/recording" --weights "$ea_weights" --bandwidth 6
python3 -m encodaurex player recover \
  "$ea_review_dir/recording/side-a.wav" "$ea_review_dir/recording/side-b.wav" \
  "$ea_review_dir/recovered.ecdc"
"$ea_cpu_python" -m encodaurex cpu decode "$ea_review_dir/recovered.ecdc" \
  "$ea_review_dir/recovered.wav" --model "$ea_review_dir/cpu-model"
```

Use the two actual captured WAV paths in `player recover` when applying defects.
It verifies the complete transported container before the neural decoder reads
it. ECDC itself has no end-to-end integrity check. Named WAV output is atomic
and refuses existing paths. Malformed input leaves no published WAV.

The explicit stream command sends raw signed little-endian 16-bit stereo PCM
at 48,000 Hz to stdout. Only JSON diagnostics go to stderr. This example writes
a new private file without playing sound.

```sh
set -C
"$ea_cpu_python" -m encodaurex cpu stream "$ea_review_dir/recovered.ecdc" \
  --model "$ea_review_dir/cpu-model" --pace \
  > "$ea_review_dir/recovered.pcm" 2> "$ea_review_dir/stream-result.json"
```

A controlled sink can consume stdout as it arrives. Check the exit status and
discard partial PCM on failure. Streaming cannot retract bytes already sent.
The Python `stream` function also accepts a bounded consumer callback.

Without `--pace`, inference runs as fast as the sink permits. With it, successive
segment starts are at least 990 ms apart, measured from the preceding actual
start. A slow decode or blocked sink moves the next start forward. It never
creates a catch-up burst. The final short segment keeps the same spacing.
Reports separate inference time, deliberate waits, time blocked in the sink,
stride misses and deadline lateness. A deadline covers decoding, mixing and
delivery within 990 ms of that segment's actual start. It is not a measurement
of a sound card's playout queue. Pacing is not a substitute for cooling.

## Correctness and bounded processing

The reader holds one packed segment of at most 750 bytes and rejects unsupported
models, rates, entropy coding, duplicate metadata keys, excessive lengths,
invalid scales, bit padding, truncation and trailing bytes. Codes use the
original ECDC bit order. The graph sums two or four original codebooks, runs the
FP32 decoder and applies the stored scale outside the graph. One reusable
sequential CPU session uses one thread by default and disables idle spinning.

One overlap window of 48,000 stereo float samples is retained. The mixer uses
the first decoded segment's triangle weights even for short tails. It emits
47,520 samples per regular step and clips contributions only beyond the declared
audio length. No short segment is padded to a full second. The first convolution
retains the official short-input reflection behavior, including its small
internal boundary pad. GroupNorm still sees each segment's actual decoded shape.

Host parity covers both rates at `N = 47520 * 2 + r`, with `r` equal to 0, 1,
160, 161, 320, 321, 479, 480 and 13,771. Stereo gains and channel alignment vary.
The official whole decoder raises an overlap allocation error for 161 and 320.
Those four rate/tail cases instead use independently mixed and trimmed official
per-segment output. Successful whole decodes match that reference exactly.
The optimized outputs have the right length, finite values and no clipping.
Maximum error across these tests is one integer PCM count. Minimum floating
waveform SNR against the reference is 92.27 dB. This describes implementation
agreement, not perceptual codec quality or a universal error bound.

Fixed native reflection padding replaced dynamic gathers in later layers and
1x1 convolutions bypass padding. Host six-second inference fell from roughly
1.18 seconds to 0.65 seconds with profiling enabled. Only the first input layer
needs length-dependent boundary handling. `cpu export --transpose conv` also
offers an equivalent phase-interleaved ordinary convolution formulation. It
passed parity but showed no convincing host speed advantage. Native transpose
convolution remains the default and was the only graph tested on the A7Z.

Both existing 80-second virtual captures were received again from PCM alone.
Recovered ECDC bytes matched exactly. Optimized reconstruction matched clean
optimized decoding byte for byte and differed from the official reference WAV
by at most one PCM count. Host output times were 8.639 seconds at 3 kbit/s and
8.857 seconds at 6 kbit/s for 80 seconds of stereo audio. These are host results.

For 3.97 seconds of real music, paced and unpaced host PCM matched byte for byte
at both rates. The paced 6 kbit/s call used 0.439 seconds of inference, 3.522
seconds waiting and 0.00190 seconds in the sink. Total time was 3.965 seconds
with no deadline misses. A separate host run decoded a genuinely recovered
3,097-byte ECDC while another process recovered the impaired v2 PCM again.
Both payload hashes verified. Concurrent wall time was 0.534 seconds, including
4 full neural segments and a short tail. Output differed from the reference by
at most one PCM count. This is CPU contention evidence, not live transport.

## A7Z observations and limits

Only short one-thread CPU trials ran. Preparation was paced separately and the
worker cooled before each trial. Measured calls were never paused for cooling.
The historical eager one-second measurements had first-call and tiny-tail bias
and are not used to claim a speedup or rank the rates here.

| Trial | Audio | Full segment seconds | Total output wall | Peak temperature | Result |
| --- | --- | --- | --- | --- | --- |
| 6 kbit/s warmup | 1.00 s | 0.574632 | 0.670756 s | 66.847 C | Complete, includes a 2-token tail |
| 6 kbit/s paced | 3.97 s | 0.626709, 0.571905, 1.753711, 1.774169 | 5.630098 s | 67.378 C | Complete, two stride misses |
| 3 kbit/s burst | 3.97 s | 1.750562, 1.742376, 1.741577, 1.742425 | 7.093278 s | 65.608 C | Complete, four stride misses |
| Later 6 kbit/s burst | Incomplete | 0.596240, 0.575123 before stop | Not a valid throughput result | 70.151 C | Guard stopped worker group |
| Scoped A76 paced trial | Incomplete | No segment completed | Not a valid timing result | 68.204 C | Lower guard stopped worker group |

The completed paced 6 kbit/s run had median full-segment latency 1.190210
seconds, p95 and maximum 1.774169 seconds, and 0.705139 audio seconds per wall
second. The 3 kbit/s full-segment median was 1.742401 seconds and maximum
1.750562 seconds. Peak process RSS reached 197,720 KiB. All completed target
WAVs matched reference lengths, had no clipping and differed by at most one
PCM count. Reference agreement does not prove real-time operation.

Initial preparation took 13.702 seconds including pacing, with a 65.162 C peak.
The scoped trial's preparation took 28.613 seconds with a 64.976 C peak. Its
trial began only after natural cooldown to at most 62 C. No two-thread trial or
concurrent board workload ran. All temporary target code, dependencies, models
and outputs were retrieved or removed. No system or audio configuration changed.

Read-only identification found six Cortex-A55 cores and two Cortex-A76 cores.
The fast/slow latency split could reflect placement, but the control did not
record per-call CPU IDs and does not prove this explanation. `--a76` is now an
explicit Linux-only option. It checks ARM implementer and part IDs against the
current allowed set and restricts only the calling decoder thread during each
inference call. Its original mask is restored in `finally`. It requires one
runtime thread and changes no other process, governor or global policy. Tests
cover unavailable cores and restoration on success and failure. The stopped
target experiment provides no completed A76 latency or sustained result.

The board paced control used the earlier global-deadline harness. The delivered
`--pace` and updated harness instead space actual starts and have host tests for
slow inference and backpressure. They were not rerun on the board after its stop.

## Flip model and next checkpoint

The 80-second 6 kbit/s capture traces were reused with a 24-second reserve,
65,536-byte encoded buffer, 30-second PCM queue and 10-second flip. Holding the
fastest observed full latency at 0.571905 seconds gives 25.021 seconds startup
and a qualifying gapless pass. The 8.522-second minimum observes the queue only
until side B supplies its first playable encoded bytes, before their decode.
Extending that window through the first decoded PCM gives a 7.950-second
minimum with the same fixed latency. A separately reported independent replay
agreed with the startup and gap controls within one microsecond.
Holding the observed median at 1.190210 gives 38.799 seconds startup. It starts
too late on side A and fails the flip criterion even without a later gap.
Holding the observed maximum at 1.774169 gives 53.398 seconds startup and
20.153 seconds of gaps. These are sensitivity models with a prewarmed decoder,
no concurrent modem cost and no thermal stops. They do not predict sustainable
board playback. Missing thermal margin is the present blocker.

After separately confirmed cooling and authorization, the next checkpoint is
one short paced, one-thread trial with the lower guard, followed by waveform
comparison. Do not retry hot loads. The reusable harness reads a JSON plan,
paces preparation, continuously checks sensors, saves every completed segment
to JSONL, and kills its isolated worker group on a guard, sensor failure or
handled parent termination. An uncatchable parent SIGKILL cannot run Python
cleanup. Each normal trial and preparation also has a bounded timeout.

```json
[{"name":"paced-6k","input":"/absolute/private/input-6k.ecdc","mode":"paced"}]
```

```sh
"$ea_cpu_python" tools/benchmark_inference.py \
  --model "$ea_review_dir/cpu-model" --output "$ea_review_dir/guarded-result" \
  --plan "$ea_review_dir/plan.json" --threads 1 --a76 --start 61 --stop 68
```

This is a future guarded reproduction command, not a deployment step. A stable
cooled run must precede longer trials and concurrent modem work on the board.
No inference result here establishes cassette, MIC ULTRA+ or live audio behavior.

## Run the checks

```sh
ENCODAUREX_TEST_WEIGHTS="$ea_weights" \
ENCODAUREX_TEST_ONNX="$ea_review_dir/cpu-model" \
  "$ea_python" -B -m unittest discover -s tests -v
python3 -B -m unittest discover -s tests -v
```

The second command skips optional neural checks when their environment variables
are unset. Tests cover malformed containers, bounded read sizes, safe output,
reference parity, tails, stream/WAV equivalence without the training stack,
pacing, sink blocking, CPU mask restoration and guarded descendant cleanup.
The final optional suite passed all 66 tests. The standard-library run passed
61 tests and skipped five optional neural checks. Both 80-second virtual captures
and the short paced CLI commands were exercised with actual files.

## Primary references

- [Official EnCodec implementation](https://github.com/facebookresearch/encodec)
- [Reference overlap-add](https://github.com/facebookresearch/encodec/blob/0e2d0aed29362c8e8f52494baf3e6f99056b214f/encodec/utils.py)
- [ONNX Runtime threading and spinning](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)
- [Python affinity API](https://docs.python.org/3/library/os.html#os.sched_setaffinity)
- [pip targeting a separate environment](https://pip.pypa.io/en/stable/topics/python-option/)
- [Cubie A7Z CPU, GPU and NPU](https://docs.radxa.com/en/cubie/a7z)
- [Radxa Vivante SDK path](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-acuity-sdk)
- [Radxa NPU conversion example](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-acuity-usage)
- [ONNX Runtime execution providers](https://onnxruntime.ai/docs/execution-providers/)

Radxa documents a separate Vivante conversion and runtime path. It would require
operator and precision validation for this LSTM, normalization and convolution
graph. The ordinary CPU wheel does not automatically use that NPU or the PowerVR
GPU. No compatible EnCodec acceleration was demonstrated and no driver, SDK or
GPU/NPU experiment was installed. That remains a separate future investigation.
