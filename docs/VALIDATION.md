# Validation

The first Mozart Side A read matched the complete pre-write codec render. On the fourth playback of that write, a receiver frozen before PLAY recovered all 122 blocks and 19 controls with one spare row in the weakest block. Read03 remains a failed capture. Cubie and the workhorse played the saved read04 capture at tape speed through the modem and five-layer FP32 file player. Both recovered all 1,754 segments and wrote all 83,323,353 stereo frames with zero inserted silence. The native writer on Cubie completed all 173,591 writes within 10 ms in the full-side qualification. Its worst write finished 4.756 ms after the scheduled start, and receiver lag peaked at 20.712 s. Physical wired playback remains a separate test. [Edition 1832066059 measurements](MOZART-SIDE-A.md)

The 28–29 December 2026 TDK B-60 Side A read verified all 5,348,880 ordered bytes offline. The original receiver grade, correction-margin miss, rate denominators and repeat criteria are in the [full-side test report](TDK-FULL-SIDE.md).

The [Wagner report](WAGNER-SIDE-B.md) separates the 40 s physical live pilot, the failed full-side physical headphone attempts, exact offline token recovery and the full clocked saved-input / real-HAT replay. Preserve the frozen four-count PCM tolerance, protected END check and zero-unforced-XRUN gate independently of content completeness. [Measurements and hashes](results/wagner-side-b.json) · [Tracklist](wagner-tracklist.md)

The memory-mapped WM8960 replay completed all four pieces at original pitch with zero driver XRUNs and 15.430 s of software holds. The per-segment table gives the captured frame at which each block became decodable, the receiver and codec service times, and the resulting sample position in the headphone replay. [Hardware grade](WAGNER-SIDE-B.md#memory-mapped-headphone-replay) · [Segment timeline](results/wagner-hat-segments.csv)

## Software checks

Run `python3 -m unittest discover -s tests -v` from the repository root.
The core modem needs only the Python standard library. Neural and runtime
parity tests are opt-in and skip when their model selections are unset.
At verified snapshot `e9127465faf11c78359ac8ece2fe8f8995de28a5`, the
dependency-free run passed 134 tests and skipped 18 optional tests. The
isolated model-enabled run passed all 152. These are recorded results for
that snapshot, not fixed expectations for future revisions or other hosts.

Prepare the [reference environment and checkpoint](VIRTUAL-PLAYER.md#optional-cpu-environment),
the [CPU ONNX export](CPU-INFERENCE.md#prepare-a-model-and-an-isolated-runtime)
and the [host split export](NPU-INFERENCE.md#reproduce-the-host-split) using
the public guides. Use the reference environment with its documented NumPy,
PyTorch, EnCodec, ONNX and ONNX Runtime dependencies for the full suite.
Keep environments, models and generated test data outside Git.

| Environment variable | Local asset that enables the checks |
| --- | --- |
| `ENCODAUREX_TEST_WEIGHTS` | Verified 48 kHz EnCodec checkpoint file for reference codec and waveform parity |
| `ENCODAUREX_TEST_ONNX` | CPU model directory containing `decoder.onnx` and its checked `manifest.json` |
| `ENCODAUREX_TEST_SPLIT` | Host split directory containing `front.onnx`, `back.onnx` and its checked `manifest.json`, used together with the CPU model |

The recorded run used the native CPU export and the split export with
`--transpose conv`. The first NPU guide example creates `npu-split`.
For this test setup, create `npu-phase` in a new output directory if it is
not already exported. This host export needs no vendor SDK or NPU.
The variables use the workspace names from the linked guides.

```sh
"$ea_python" -m encodaurex.npu export "$ea_review_dir/npu-phase" \
  --weights "$ea_weights" --transpose conv
```

Then select the prepared assets explicitly.

```sh
ENCODAUREX_TEST_WEIGHTS="$ea_weights" \
ENCODAUREX_TEST_ONNX="$ea_review_dir/cpu-model" \
ENCODAUREX_TEST_SPLIT="$ea_review_dir/npu-phase" \
OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
  "$ea_python" -B -m unittest discover -s tests -v
```

Selecting an asset does not install dependencies or download a model. Missing
or mismatched selected assets fail. Some checks also depend on Linux process
features, an available `g++` compiler or the installed ALSA library. Those
were available for the recorded full run and can cause further skips elsewhere.

These are host software checks, including waveform parity, temporary files,
mocked device interfaces and the labelled ALSA null endpoint. They do not
exercise an NPU or a physical audio connection. The separate
[overlay compile and merge checks](../hardware/cubie-a7z/README.md#recorded-offline-checks)
are file-only evidence. Neither establishes MIC ULTRA+ compatibility, stereo
cassette capture or a real tape flip. The hardware checks below have separate physical receipts.

## Physical bench checks

Following the [2026-12-20 J3 incident](HARDWARE-2026-12-20.md), the owner
reported the repair complete. J3 remains unused. The mounted ULTRA V3 is
registered for stereo playback and capture. The controller's internal digital
loop does not replace the low-level stereo cable check below.

The physical stereo cable baseline passed on 23 December 2026. Sixteen solo
tone windows across two nominal trials had correct channel order with about
40 dB of conservative separation. No samples clipped and ALSA reported no
overruns or underruns. The 4,097-byte v2 transfer passed unchanged. The
erasure controls were applied offline to the captured waveform. The following day, a physical C60 diagnostic returned the full 4,097-byte file. See the [first C60 procedure](NATIVE-BENCH.md) and [subsequent tape results](TDK-FULL-SIDE.md).

Run these checks in order. Record the device models and revisions, board and audio
driver, operating system and kernel, sample format and rate, channel routing,
levels, cassette type and test duration. Mark untested items as untested. Keep raw
audio and captures outside tracked files. Publish concise measurement summaries.

The modem and virtual cassette already have [software measurements](SOFTWARE-RESULTS.md).
The [A733 playback profile](PLAYBACK.md) has separate NPU and HDMI PCM results.
Neither replaces the physical input checks below. The
[MIC ULTRA+ overlay candidate](../hardware/cubie-a7z/README.md) is not installed
and remains unvalidated on physical hardware.

1. **Confirm the hardware path.** Check the exact identities and driver support of
   the intended devices. Verify that the interface captures two independent line
   input channels. Check for mono capture, duplicate channels and playback-only
   devices.
   Check cable wiring and signal levels. Confirm the transport can record both
   channels and play them back through the intended capture path. These checks
   establish whether the proposed setup can support the experiment at all.

2. **Measure stereo loopback without tape.** Send a signal on the left channel
   alone, then the right, then both. Measure channel separation in dB, level,
   noise, clipping, sample loss and rate stability at the intended settings. This
   exposes routing and capture faults and provides a baseline for tape tests.

3. **Check framing and recovery with known data.** Use the software modem with
   a repeatable data sequence in physical loopback. Introduce damaged and missing
   sections to test synchronization, integrity checks, frame order and correction.
   Measure framing and correction overhead separately, corrected and rejected
   frames, and time to regain synchronization. Compare accepted data with the
   original to confirm correct recovery.

4. **Record and replay C60.** Use known data on both channels and measure each
   channel and their combined result over repeated runs, including full sides.
   Record raw errors where measurable, corrected and rejected frames, dropout
   counts and durations, and synchronization recovery time. State the number of
   bits or frames checked with each error rate. Report net valid throughput over
   elapsed time, both in short windows and over the full run, including gaps.
   Count unique, correctly recovered compressed payload bits per second. Exclude
   framing, correction data and duplicates. This shows how tape affects data
   recovery and reveals long interruptions hidden by an average gross rate.

5. **Measure decoding and buffering.** Try stereo EnCodec at the candidate
   6 kbit/s setting on the intended board. Compare decoding wall time with the
   duration of sound produced, and record CPU load, memory use and sustained
   real-time headroom. Feed verified tape data into the buffer and record startup
   delay, minimum and maximum fill, underruns and recovery. Compare net valid
   throughput with actual compressed data consumption over time. Measure buffer
   behavior and any audible gap during a real cassette flip, including the time
   needed to regain synchronization. Check decoded sound for continuity and
   audible defects. Use listening checks alongside data recovery measurements to
   assess sound quality.

6. **Validate C90 separately.** Repeat the tape, decoding and buffer checks with
   C90. Keep its results separate from C60. Establish capacity, reliability and
   playback behavior for each cassette length through its own measurements.

Use the results to judge feasibility and choose the next experiment. Measure usable
music capacity and continuity of playback directly.

The compact Wagner qualification records a complete writer/receiver round trip, a measured-clock erasure fixture and separate media-only and receiver-service estimates. Both editions use the same startup rules in the comparison. [Compact master qualification](WAGNER-SIDE-B.md#compact-master-qualification)

The full 1× compact-edition Cubie rehearsal checked the transport seal, each token/scale segment, every accepted programme frame, both protected ENDs, and the listening-gain copy. It delivered the entire programme to the software sink with zero inserted silence. The physical follow-up measures the actual capture, headphone driver progress, accepted samples and terminal tail on moving tape. [Full Cubie rehearsal](WAGNER-SIDE-B.md#compact-cubie-rehearsal)

The compact physical sender completed at the calibrated group level. Both END slots and the following 30-second runout were included in the hardware drain. Recovery of the recorded signal is graded on the subsequent read. [Physical write receipt](WAGNER-SIDE-B.md#compact-edition-physical-write)
