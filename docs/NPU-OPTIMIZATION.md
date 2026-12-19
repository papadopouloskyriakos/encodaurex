# NPU partition and precision experiments

This opt-in experiment preserves the full FP16 suffix and the existing CPU
decoder. It adds two single-boundary partitions and a normalization lowering.
This milestone did not establish sustained 990 ms inference on the A733.
Later trials are recorded in the [bounded playback guide](PLAYBACK.md).
The candidate descriptions and failed controls below remain historical evidence.

## Partitions

The CPU still performs ECDC parsing, codebook lookup, the first convolution
and LSTM. A partition runs a contiguous section of the real decoder on the
NPU. A small FP32 ONNX graph finishes that segment on the CPU. Scales,
overlap-add and short tails retain the existing decoder behavior. No failed
NPU operation silently falls back to CPU.

| Candidate | NPU endpoint | FP16 output bytes | NBG bytes | Layers | Operations |
| --- | --- | --- | --- | --- | --- |
| Stage 2 | Second upsampler and residual block | 1536000 | 5496944 | 36 | 111 |
| Stage 3 with native normalization | Third upsampler and residual block | 3072000 | 5713888 | 42 | 160 |
| Previous full suffix | Final stereo output | 192000 | 5831144 | 90 | 232 |

Both new binaries identify target `0x1000003b`, version `0x20000` and FP16
interfaces in the vendor inspection. The stage-2 binary SHA-256 is
`4ece482f907cde81b57ea1af5c8fd70cf9876dc803b317ffa803a986ecc5f389`.
The stage-3 binary SHA-256 is
`e1045cb0a2692b066da93323500c22e2cab9aa201171d04e89705b933b2e3251`.
The compiler reports memory pools of 7681792 and 15361792 bytes respectively.

Stage 2 contains 54.03% of suffix dense MACs and stage 3 contains 84.05%.
These are operation counts, not latency or thermal predictions. Moving the
last stages to CPU also increases boundary traffic. Host remainder calls
took about 51–66 ms for stage 2 and 26–40 ms for stage 3 in four checks.
Those host numbers must not be used as A733 timings.

The native lowering replaces the exact one-group reshape, instance
normalization, reshape and channel affine pattern with the matched SDK
GroupNorm operation. It retains all uncropped samples. Group count is one,
epsilon is unchanged, bias is FP32 and scale is FP16. It rejects a shared
intermediate or a different normalization contract. In the first complete
residual prefix it reduced 63 compiled operations to 59. Stage 3 fuses twelve
normalizations. The large final padded reduction remains unchanged.

## Accuracy and precision

Calibration used four original music feature tensors, two at each bitrate.
Held-out material changed channel order, channel gains and added a separate
synthetic component. No personal recordings were used.

| ACUITY experiment | Actual tensor assignments | Held-out waveform SNR |
| --- | --- | --- |
| Plain INT8 | 252 INT8 and 17 INT32 bias tensors | 23.60–24.78 dB |
| Mixed | 299 FP16, 44 INT8 and 12 INT32 tensors | 29.63–30.11 dB |
| Dynamic fixed-point INT16 | 252 INT16 and 17 INT64 bias tensors | 61.75–66.74 dB |

These counts come from regenerated quantization tables. They do not prove
native execution. The mixed export used the regenerated `.quantize.json`.
Its native compiler rejected a shortcut convolution with an FP16 input and
an asymmetric integer counterpart. It produced no deployable NBG. INT8 and
mixed INT8 have substantial absolute waveform error and were not staged for
hardware inference. INT16 had no nonfinite or clipped output in the four
held-out cases but maximum error reached 138 PCM counts in one case.

The coherent INT16 export did compile to actual A733 NBG bytes in 348.3
seconds on the host. Its SHA-256 is
`1c2e380cc218b8e9784702d20be3cd1f871e5735cb53566cd9c49d5187f8d684`.
It has 84 layers, 230 operations and an 18433280-byte memory pool. The map
contains 52 NN, 134 SP, 21 SH, 17 NN_LUT, five NT and one initialization
operation. The FP16 partition maps use SH convolution operations. Different
operation types alone do not establish a hardware speedup.

The INT16 binary has FP16 input and signed INT16 output with exactly 13
fractional bits. Fresh saved-binary replay on held-out 6 kbit/s features
gave 60.64 dB SNR, 2.66 PCM counts RMS error and 134.81 counts maximum error
against official FP32 output after scale. No output element saturated and
no audio clipped. This is one native simulator waveform case. The four
calibration-framework cases above are separate evidence. Device correctness,
speed and thermal behavior of this binary remain unverified.

The FP16 stage-2 simulator followed by the CPU remainder gave 71.00 and
71.21 dB waveform SNR for the original 3 and 6 kbit/s fixtures. Maximum errors
were 5.49 and 5.87 PCM counts after scale. Stage 3 gave 68.26 dB and 8.56
counts on the original 6 kbit/s fixture. A fresh simulator graph reopened
the saved stage-3 NBG on held-out 3 kbit/s features and gave 68.16 dB and
6.77 counts through the CPU remainder. These checks had no clipping.
Fresh saved-binary replay also completed held-out 6 kbit/s stage 3 and both
stage-2 cases. Their waveform SNR values were 68.06 dB, 70.89 dB and 70.47 dB
respectively. All four saved-binary cases were finite and unclipped.
Simulator results are separate from physical NPU results.

The full host CPU-proxy adapter decoded 7.93 seconds at each bitrate through
both partitions. It preserved all 380640 stereo frames, scales, overlap and
the tiny tail. Rounded boundary errors gave 72.49–75.14 dB full-waveform SNR,
at most four PCM counts and no clipping. This proxy executes the prefix in
FP32 on the host with FP16 boundaries. It does not emulate NPU arithmetic or
predict NPU performance. A separate 3.97-second paced host proxy run consumed
four full segments and a short tail without a gap using a 0.99-second reserve.

## Reproduce a private candidate

Use the verified phase split and the optional environment from the
[NPU investigation](NPU-INFERENCE.md). Keep generated artifacts outside Git.
The new tools require the same optional ONNX and ONNX Runtime packages.

```sh
"$ea_python" -B -m tools.npu_graph "$SPLIT" stage3 "$REVIEW/stage3"
"$ea_python" -B -m tools.compile_npu "$SPLIT/back.onnx" "$REVIEW/stage3-native" \
  --native-elu --native-norm --prefix /10/Add_output_0
```

Compile the generated `candidate.cc` against the pinned matched TIM-VX and
SDK libraries as described in the investigation guide. Use the matched
`VIP9000NANODI_PLUS_PID0X1000003B` simulator configuration. Save actual NBG
bytes, inspect them with vendor `nbinfo`, then execute `replay.cc` with that
binary on standard input and held-out input/output file pairs. Confirm
numerical agreement before packaging. A size query alone is insufficient.

```sh
"$ea_python" -B -m tools.npu_graph "$SPLIT" stage3 "$REVIEW/stage3-bundle" \
  --nbg "$REVIEW/stage3-native/candidate.nb"
```

For stage 2 select `stage2` and `/7/Add_output_0`, omitting `--native-norm`
to reproduce the measured compiler control. The bundle records exact source,
checkpoint, NBG and remainder hashes. Loading validates the same bytes used
by the CPU runtime. The NPU binding checks the binary again and validates its
actual ports. A manifest is a provenance record, not a signature.

## Explicit INT16 alternative

The matched private ACUITY 6.30.22 environment imported the unchanged phase
suffix. Input metadata used NCHW `[1, 512, 1, 150]`, tensor preprocessing,
identity permutation and no channel reversal. Calibration ran on CPU with
four iterations and batch size one. Preserve a fresh model-data copy per
experiment because calibration writes that file.

```sh
"$ACUITY_PYTHON" "$PEGASUS" quantize --model "$MODEL_JSON" \
  --model-data "$MODEL_DATA" --model-quantize "$REVIEW/int16.quantize" \
  --with-input-meta "$INPUT_META" --device CPU --iterations 4 --batch-size 1 \
  --quantizer dynamic_fixed_point --qtype int16 --rebuild
"$ACUITY_PYTHON" "$PEGASUS" export ovxlib --model "$MODEL_JSON" \
  --model-data "$MODEL_DATA" --model-quantize "$REVIEW/int16.quantize" \
  --with-input-meta "$INPUT_META" --dtype quantized --save-fused-graph \
  --target-ide-project linux64 --output-path "$REVIEW/int16-export/model"
```

Create the export directory first. Compile its generated model with the
matched SDK and use `vsi_nn_GenerateNBG` to query capacity and then save the
actual bytes. Inspect the target and ports and replay the saved binary
before packaging it. No vendor library or model is distributed here.

```sh
"$ea_python" -B -m tools.npu_graph "$SPLIT" full "$REVIEW/int16-bundle" \
  --nbg "$INT16_NBG" --dfp13
```

Use this bundle with `--candidate` in the same guarded hybrid command.
The adapter divides signed output values by 8192 in FP32 before applying
the segment scale and overlap. Short tails retain the original CPU decoder.
The manifest requires the full stereo output and explicitly records DFP13.
The binding independently queries output dtype, quantization and fractional
position before allocating its buffer. Different fractional positions fail
closed. A host C check against the exact v2 headers confirmed format value 5,
quantization value 1, the 48-byte buffer structure and quantization offset 36.
Tests cover signed extrema, scale application, tails and wrong metadata.
This mode is off by default. It has not been run on the board.

## Later guarded device check

Only run when all eight thermal zones repeatedly meet the 62 C start gate.
Keep the independent 68 C stop and end the campaign after a safety stop.
No CPU-only stress control is needed. First use the existing smoke checker
with `--stage stage2` or `--stage stage3`, a hashed feature input and a new
output path. Verify the output on the host and require an interrupt increase.

```sh
python3 -B tools/guard_npu.py --output "$REVIEW/partition-check" --timeout 15 -- \
  python3 -B tools/check_viplite.py --library "$RUNTIME" \
  --nbg "$CANDIDATE/network.nb" --sha256 "$NBG_SHA256" --stage stage3 \
  --input "$FEATURES" --input-sha256 "$FEATURE_SHA256" \
  --output "$REVIEW/partition-output.bin"
```

After a successful isolated check and natural cooldown, use the same
four-full-segment 6 kbit/s clip for the paced player.

```sh
python3 -B tools/guard_npu.py --output "$REVIEW/partition-play" --timeout 20 -- \
  python3 -B -m encodaurex.hybrid "$REVIEW/input-6k.ecdc" "$REVIEW/partition.wav" \
  --split "$SPLIT" --fallback "$CPU_MODEL" --library "$RUNTIME" \
  --candidate "$CANDIDATE" --pace --clocked --warmup --reserve 0.99
```

The optional `--candidate` replaces `--nbg`. It does not change the default
full-suffix path. Reports separate front, NPU, copies and CPU remainder.
Each block includes enqueue time relative to the measured playback origin,
absolute monotonic timestamps, pacing waits and deadline lateness. The
clocked file sink reports starvation separately from scheduler delay.
No physical audio route is activated.

The private cooled runner checks hashes without contacting the board when
given `--check-only`. It stages the accelerator module with the other source
files and retrieves both stdout and stderr. It verifies smoke input and
output hashes, shape, target, interrupt activity and waveform agreement
before proceeding. Results separate functional completion from a short
real-time pass and retain per-block latency, enqueue times, deadlines,
interrupt deltas and sink underruns. Collection or parsing failure still
triggers workspace cleanup. Offline tests exercise those failure paths
against the existing guard report format.

Do not infer steady playback from extra startup buffering or isolated NPU
latency. Require several distinct full segments under 990 ms, a bounded
queue, correct waveform and safe temperatures before considering a longer
trial. CPU/NPU overlap remains a possible later optimization. It was not
enabled without measured device evidence that concurrency would help.

## Device admission and validation outcome

This section records the original untuned campaign. The later
[thermal investigation](THERMAL.md) reports real stage-2 and stage-3
invocations after reversible DRAM tuning, a complete but slow stage-3
playback and a stage-2 thermal stop. INT16 was still untested on the device
at that point. The subsequent [benchmark campaign](BENCHMARK80.md) and
[bounded playback profile](PLAYBACK.md) contain the later hardware evidence.

Two passive admission windows each recorded 301 samples over about 601
seconds. The hottest zone ranged from 62.806 to 64.728 C in the first window
and from 62.868 to 65.162 C in the second. Neither reached the repeated
62 C gate. No inference worker started and the NPU interrupt count remained
unchanged. This was idle admission expiry, not a 68 C active safety cutoff.
The temporary board workspace was removed and the controller closed.

There were no device smoke or playback measurements in this untuned campaign.
Its per-block device latency, deadlines and underruns were therefore unmeasured.
The earlier full-suffix hardware result is retained in the
[playback report](NPU-PLAYBACK.md) and is not a measurement of these splits.
That campaign did not prove real-time performance or thermal improvement.

The final suite ran 93 tests with the optional real models and passed all
93. The dependency-free run also completed 93 tests with 15 optional checks
skipped. Checks cover partition boundaries, normalization contracts,
artifact tampering, signed DFP13 conversion, wrong quantization metadata,
short tails, file safety and the existing transport regressions. The private
runner also has offline fake-SSH tests for collection and parsing failures.
The next checkpoint at that stage was a guarded isolated stage-3 invocation,
followed by waveform verification and a short paced player. The later reports
linked above record those checks and the remaining limits.

## Primary references

- [Radxa ACUITY workflow](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-acuity-sdk)
- [Radxa mixed quantization](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-quant-acc-improve)
- [Radxa VIPLite execution and profiling](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-vpm-run)
- [TIM-VX source](https://github.com/VeriSilicon/TIM-VX/tree/702715d714277376d7ff466b7b72833ff57564c1)
- [Official EnCodec](https://github.com/facebookresearch/encodec)
