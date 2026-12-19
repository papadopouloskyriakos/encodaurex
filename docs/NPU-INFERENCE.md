# A733 NPU investigation

This note records the historical simulator milestone. The later
[first hardware study](NPU-PLAYBACK.md) verifies real VIPLite execution.
The [bounded playback profile](PLAYBACK.md) reports the latest INT16 hardware
measurements, including the 30-minute gap and thermal limits.

This experiment uses real EnCodec weights kept outside Git. At this milestone
the CPU decoder was the working playback path. Export, a CPU proxy, vendor compilation,
simulator execution and board execution are separate checks. None alone proves
lower board temperature or real-time playback.

## Reproduce the host split

Use the isolated reference environment and verified checkpoint from the
[CPU guide](CPU-INFERENCE.md). The optional exporter uses the already documented
torch, EnCodec, NumPy, ONNX and ONNX Runtime versions. It does not download weights
or open an audio device. Keep every generated artifact outside this repository.

```sh
"$ea_python" -m encodaurex.npu export "$ea_review_dir/npu-split" \
  --weights "$ea_weights"
"$ea_python" -m encodaurex.npu proxy "$ea_review_dir/recovered.ecdc" \
  "$ea_review_dir/split-reference.wav" --model "$ea_review_dir/npu-split" \
  --fallback "$ea_review_dir/cpu-model"
```

The second command is explicitly a CPU proxy. It uses no NPU runtime and reports
the CPU time on each side of the split. It can read a recovered virtual cassette
container or an ordinary supported ECDC file. The bounded reader, stored scales,
overlap mixer, sample count and atomic non-clobbering WAV writer are shared with
the existing CPU path. Short segments use the original dynamic CPU graph with
their real shape. There is no padding of short tails to one second.

Export checks the pinned checkpoint hash and compares both codebook counts with
the official decoder. Runtime checks both graph lengths, hashes, metadata and
exact interfaces. It supplies the same verified bytes to ONNX Runtime rather
than reopening a pathname after verification. A locally generated manifest is
not a vendor signature. Accept artifacts only from a trusted export.

## One contiguous accelerator candidate

The CPU front contains codebook lookup, the first convolution and both LSTM
layers. The candidate back contains all four upsampling stages, their residual
blocks and the last convolution. Its fixed input has shape `[1,512,1,150]` and
its output has shape `[1,2,1,48000]`. The extra spatial dimension lifts the
original one-dimensional convolutions to two dimensions without changing
weights or ordering. This covers one full stereo decoder segment.

GroupNorm still sees the entire pre-crop channel and time population. One-channel
InstanceNormalization over a factored two-dimensional shape computes the same
statistics, followed by the original per-channel affine transform. The first
three uncropped upsamplers use grids `512 x 604`, `640 x 1201` and `1088 x 1412`.
The last population has 1,536,064 values. The default hybrid form pads each
of its 64 rows from 24,001 to 24,016 values, then reshapes to `1501 x 1024`.
Two serial means are corrected for the 960 inserted zeros. Variance uses the
same reduction after centering the original values, so padding cannot bias it.
Normalization still occurs before cropping. `--normalization instance` retains
the exact unpadded form and `--normalization reduce` retains the three-axis form.

`--transpose conv` replaces each native transposed convolution with an exact
kernel-two, stride-one convolution and phase shuffle. Weights include the
required spatial reversal for that decomposition. This is separate from the
native TIM-VX deconvolution layout, which needs channel transposition without
an additional spatial reversal in the matched SDK. A nonsymmetric two-input,
three-output control distinguished those native layouts. The correct result
differed by at most `4.77e-7`, while the reversed control differed by 7.44.

The dense MAC count is 2,990,284,800 per full segment, including LSTM gates.
The front accounts for 697,958,400 and the back for 2,292,326,400, or 76.66%.
These are arithmetic counts, not measured latency or thermal percentages.
The regular playout hop is 990 ms despite a full segment containing 1 s of audio.

One FP32 boundary needs 307,200 input bytes and 384,000 output bytes. FP16 halves
the total from 691,200 to 345,600 bytes. Moving twelve internal ELUs back to the
CPU would instead imply 83,635,200 FP32 tensor bytes per block, about 121 times
one split, even with the first ELU on the CPU. That layout estimate excludes
shortcut traffic and padding. It is not a measurement of DRAM traffic with
zero-copy buffers. A single contiguous section is preferred.

## Host correctness evidence

The split passed 18 real-music cases at 3 and 6 kbit/s with
`N = 47520 * 2 + r`, where `r` is 0, 1, 160, 161, 320, 321, 479, 480 or 13,771.
Channels have different gains and alignment. The maximum difference from the
official reference is one integer PCM count. Minimum floating waveform SNR is
92.97 dB for the hybrid form and 92.98 dB with phase convolution. The upstream
whole decoder fails at the 161 and 320 edges.
Those cases use independently trimmed and mixed official per-segment output.

A separate 190,560-sample music check rounded only the split input and output to
FP16. All computation between the boundaries remained FP32 on the host CPU.
This is interface sensitivity, not an FP16 accelerator accuracy result.

| Codec rate | Maximum PCM difference | Waveform SNR | Clipped samples |
| --- | --- | --- | --- |
| 3 kbit/s | 5 counts | 72.75 dB | 0 |
| 6 kbit/s | 5 counts | 72.85 dB | 0 |

The FP32 6 kbit/s host proxy processed 3.97 s in 0.455 s after session creation.
Its four full segments spent 21.89–22.37 ms in the front and 82.39–98.36 ms in
the back. These timings describe the development host and concurrent activity,
not the A733. Retained real feature tensors and official suffix outputs provide
input/reference pairs for later vendor precision checks.

To run the optional parity tests, point the environment at your own verified
exports and checkpoint. The ordinary modem suite still uses only the standard
library.

```sh
ENCODAUREX_TEST_SPLIT="$ea_review_dir/npu-split" \
ENCODAUREX_TEST_ONNX="$ea_review_dir/cpu-model" \
ENCODAUREX_TEST_WEIGHTS="$ea_weights" \
OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
  "$ea_python" -B -m unittest discover -s tests -v
```

`ENCODAUREX_SPLIT_PARITY_REPORT` can save the split measurements to a new JSON
file. It is separate from `ENCODAUREX_PARITY_REPORT` for the original CPU decoder.

## Matched vendor compilation

[Radxa's environment guide](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-acuity-env)
specifies `ubuntu-npu:v2.0.10.2` for A733. Its public Allwinner archive was
downloaded and selected existing files were extracted privately. No container
daemon, system installation, signup or interactive acceptance was used. The
archive hash matched the supplied independent record, which is not a vendor
signature. Proprietary files and weights are not part of this repository.

The tested host build uses official
[TIM-VX commit 702715d](https://github.com/VeriSilicon/TIM-VX/tree/702715d714277376d7ff466b7b72833ff57564c1)
with the matching Vivante IDE 5.11.0 command-tool libraries. Both external SDK
and external OVXLIB options are needed. Mixing new OpenVX libraries with the
older internal OVXLIB failed its hardware-capability query.

```sh
cmake -S "$ea_tim_source" -B "$ea_tim_build" \
  -DCMAKE_BUILD_TYPE=Release -DTIM_VX_ENABLE_TEST=OFF \
  -DTIM_VX_BUILD_EXAMPLES=OFF \
  -DEXTERNAL_VIV_SDK="$ea_sdk/vsimulator" \
  -DTIM_VX_USE_EXTERNAL_OVXLIB=ON \
  -DOVXLIB_INC="$ea_sdk/vsimulator/include/ovxlib" \
  -DOVXLIB_LIB="$ea_sdk/vsimulator/lib/libovxlib.so"
cmake --build "$ea_tim_build" -j2
```

Use only a trusted, already available SDK within its terms. The SDK's
`common/lib/libvdtproxy.so` is also required by the loader. Do not mix libraries
from the old bundled simulator. It wrote target `0x10000020` despite a requested
A733 configuration. The matched build writes version `0x20000` and target
`0x1000003b`, consistent with
[Radxa's NBinfo example](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-nbinfo).
The probe refuses to execute a binary with the wrong target.

The compiler helper generates original C++ source and constants for this fixed
graph. It does not download, build or execute vendor code itself. Run it from
the repository root in the optional environment.

```sh
"$ea_python" -m encodaurex.npu export "$ea_review_dir/npu-phase" \
  --weights "$ea_weights" --transpose conv
"$ea_python" tools/compile_npu.py "$ea_review_dir/npu-phase/back.onnx" \
  "$ea_review_dir/npu-prefix" --native-elu --prefix /3/Slice_output_0
```

The first candidate includes the real first ELU, full upsampler, normalization,
affine transform and crop. `/4/Add_output_0` extends through its complete residual
block. Omitting `--prefix` requests the whole convolutional back. The default
ELU lowering is an exact exponential expression. `--native-elu` tests the
matched SDK's native operation. No polynomial activation approximation is used.

```sh
export LD_LIBRARY_PATH="$ea_tim_build/src/tim:$ea_sdk/vsimulator/lib:$ea_sdk/common/lib"
export VIVANTE_SDK_DIR="$ea_sdk/vsimulator"
export VSIMULATOR_CONFIG=VIP9000NANODI_PLUS_PID0X1000003B
export VSIMULATOR_SHADER_CORE_COUNT=1
export DISABLE_IDE_DEBUG=1
cd "$ea_review_dir/npu-prefix"
g++ -std=c++14 -I"$ea_tim_source/include" candidate.cc \
  -L"$ea_tim_build/src/tim" -ltim-vx \
  -Wl,-rpath-link,"$ea_sdk/vsimulator/lib" \
  -Wl,-rpath-link,"$ea_sdk/common/lib" -o candidate
timeout 180 ./candidate input-f16.bin original-output.bin
"$ea_nbinfo" -a candidate.nb
g++ -std=c++14 -I"$ea_tim_source/include" replay.cc \
  -L"$ea_tim_build/src/tim" -ltim-vx \
  -Wl,-rpath-link,"$ea_sdk/vsimulator/lib" \
  -Wl,-rpath-link,"$ea_sdk/common/lib" -o replay
timeout 180 ./replay input-f16.bin replay-output.bin < candidate.nb
```

Keep these environment settings local to the test shell. The input is a raw
contiguous FP16 tensor with shape `[1,512,1,150]`, not a music container. Inspect
`lowering.json` and NBinfo for the exact output interface. Both tools accept
additional input/output pairs. Outputs are created exclusively and failures
cannot overwrite existing files. `replay` reads a bounded NBG from stdin and
constructs a fresh TIM-VX NBG graph. For measured runs, a parent read and hashed
the binary once, then passed those same bytes on stdin. The original source
graph was absent from the replay process.

## Compiled prefix evidence

The FP16 first-upsample candidate wrote 4,224,960 bytes with SHA-256
`61ee769f8dac3d697e44400dbf06337e440fd9ad2ed089464e151b31f53391dd`.
NBinfo identifies one core, six layers and 19 operations with NN, shader and
stream-processor commands. There is no software operation in its listing.
That describes the compiled accelerator workload. Execution here used the
x86 host simulator and does not establish device execution or accelerator speed.

Fresh saved-NBG replay used four hashed real feature pairs, segments zero and
two at both 3 and 6 kbit/s. Every output matched original-graph simulator output
byte for byte. Feature SNR was 66.97–67.12 dB against the official FP32 prefix
on the identical rounded input. Passing the results through the official CPU
remainder and stored normalization scales gave the following full-segment
waveform comparison with the clean codec result.

| Rate and segment | Waveform SNR | Maximum PCM difference | Clipped samples |
| --- | --- | --- | --- |
| 3 kbit/s, zero | 76.88 dB | 3 counts | 0 |
| 3 kbit/s, two | 75.39 dB | 3 counts | 0 |
| 6 kbit/s, zero | 77.71 dB | 2 counts | 0 |
| 6 kbit/s, two | 76.39 dB | 3 counts | 0 |

These are four one-second stereo segment checks, not continuous NPU playback.
The first comparison accidentally paired one input with a different expected
tensor and reported 9.83 dB. Recomputing from the exact input bytes resolved that
fixture error. The retained evidence includes the correction, input/output
hashes, phase errors and negative activation controls. Identity or ReLU in place
of ELU failed that comparison. Native ELU and the exact exponential reference
agreed within the measured FP16 error.

The first upsampler accounts for 314,572,800 original dense MACs, about 10.52%
of the full decoder. Its FP16 boundary is 153,600 input plus 614,400 output bytes.
Offloading this small section is a feasibility result, not a practical playback
recommendation. The CPU still performs the front and most of the back.

Extending through the first complete residual block wrote 4,674,536 bytes with
SHA-256 `56f059c20280b4134924e9820f2522664b08d763b42ddf053f75df42f8160d8e`.
Fresh saved-NBG replay passed on the same four pairs. Feature SNR was
62.03–62.64 dB. The CPU remainder produced 71.75–73.51 dB waveform SNR,
at most five PCM counts of difference and no clipping. These are separate
partial-graph measurements and do not establish full-suffix precision.

A separate first-upsample candidate requested FP32 tensors and wrote 8,415,040
bytes. One 6 kbit/s feature comparison had 125.55 dB SNR and maximum error
`9.54e-6`. This is a limited precision control. It does not characterize every
internal operation's precision or the complete decoder's device cost.

## Full suffix and limits

The original three-axis reduction failed in
`vxoNNTensorMean_SH_EVIS_Initialize_Ext`. Factored InstanceNormalization removed
that failure except for the `64 x 24001` layer, which fell back to software and
prevented NBG export. Corrected row-padded reductions removed that fallback.
Native deconvolution candidates did not complete their 180-second host export
budgets. The exact phase-convolution candidate progressed further.

The complete 155-node ONNX candidate wrote a 5,831,144-byte NBG with SHA-256
`37f2ef224030336a19328b4c642ba79c0b6e184243310e1498886ed09364937b`.
NBinfo reports target `0x1000003b`, version `0x20000`, 90 layers, 232 operations
and a 24,577,920-byte memory pool. Its operation listing contains NN/LUT, shader
and stream-processor commands and no software operation. The 180-second run
timed out. A single less verbose run completed compilation and one simulated
inference in 515.14 s under a 600-second limit. This is host simulator work,
not an NPU latency measurement.

Fresh saved-NBG replay then completed one segment at each rate in 493.04 s total
under a separate 600-second host limit. The binary was hashed once and the same
bytes were passed to a new process. No original graph or model weights were
loaded by that replay process. Each input came from the actual CPU front.

| Codec rate | Samples per channel | Waveform SNR | Maximum PCM difference | Clipped samples |
| --- | --- | --- | --- | --- |
| 3 kbit/s | 48,000 | 55.45 dB | 24 counts | 0 |
| 6 kbit/s | 48,000 | 55.55 dB | 24 counts | 0 |

All outputs were finite. The 6 kbit/s replay matched original-graph simulator
output byte for byte. Clean-codec and simulated-NBG stereo WAVs are retained
privately for listening review, but no playback was performed. These two
one-second checks do not prove accuracy over arbitrary music, segment joins,
continuous inference or device execution. The CPU split's broader overlap and
tail tests are separate from this limited vendor precision evidence.

The compiler and simulator emit overlap warnings, including an SRAM overlap
warning. Their significance on hardware is unresolved. Successful export does
not justify dismissing warnings or deploying without output validation.

The final suite passed 76 tests, including the original modem controls, virtual
player checks, real-model parity, malformed artifacts, runtime interface checks,
external tensor rejection, target mismatch and exclusive output writes. One
earlier suite run failed because two parity tests selected the same report file.
Separate report variables fixed that test-output collision without changing
decoder behavior.

## Deployment gate

Read-only inspection found the stock NPU device accessible, `vipcore` bound and
runtime-suspended. The module reports `1.13.0`. No relevant userspace runtime
package or library was found in the standard paths inspected. The Radxa-linked
[v3 runtime source tree](https://github.com/ZIFENG278/ai-sdk/tree/fc90006d0f6569da2f6726c2d8395877686f5aca)
contains ARM64 VIPLite headers and libraries. Static dependency inspection is
not proof that those libraries match the running kernel driver's ABI.
Its A733 configuration selects `NPU_VERSION=v3` and `NPU_SW_VERSION=v2.0`.
The v2.0 example links `libNBGlinker.so` and `libVIPhal.so`. The former needs
VIPhal, the C library and libm, while VIPhal needs the C library and pthread.
These are candidates for a later private process-local runtime, not a reason
to install packages or replace the stock driver. The module's version string
alone neither proves nor disproves compatibility with that userspace stack.

The final idle refresh sampled all zones four times at eight-second intervals.
Maximum readings were 65.038, 61.628, 61.628 and 61.752 degrees Celsius. The last
three were below the 62-degree gate, but runtime compatibility remains unproven.
No device was opened, no model or library was staged and no workload ran on the
board. There is no NPU timing, power or temperature-benefit measurement.

The next checkpoint is a matched runtime/driver compatibility review and a
fully validated useful binary. A later device test must first establish repeated
idle temperatures at or below 62 degrees, continuously monitor all sensors and
terminate the entire worker group at 68 degrees or on a sensor failure. It must
open the real NPU, reject CPU fallback and compare the same hashed input/output
pair before any timing claim. Measure CPU front, transfers, NPU and CPU tail
separately, then measure the combined 990 ms hop deadline. A like-for-like
thermal comparison needs equivalent audio and cooling conditions.

The ordinary ONNX Runtime CPU provider is not a Vivante NPU provider. VIPLite
consumes compiled NBGs, and an NBG target string alone does not establish runtime
compatibility. GPU or NPU acceleration through the existing PyTorch path has
not been demonstrated. See the
[Radxa NPU guide](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-acuity-sdk),
[model workflow](https://docs.radxa.com/en/cubie/a7z/app-dev/npu-dev/cubie-acuity-usage)
and [official EnCodec source](https://github.com/facebookresearch/encodec).
