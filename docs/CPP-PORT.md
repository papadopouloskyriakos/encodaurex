# C++20 migration ledger

The compatibility baseline is `938a18d`. A native build is not the same as a
replacement that has passed its release gates. Keep both implementations while
comparing them. Do not remove system Python or Bash. Keep the kernel driver in C
and the existing HTML, CSS and browser JavaScript. Live Tape is separate work.

## What can run without Python

Use `-DENCODAUREX_NATIVE_PACKAGE=ON` **in a fresh prefix** to install the
ELF mixer helper as `libexec/bench-io` and omit the reference Python files.
This is a staging option, not a live upgrade. Installing over an older prefix
does not remove files from that installation. The normal release settings and
the existing privileged helpers stay unchanged. Add `-DENCODAUREX_REQUIRE_PLAYER=ON`
for a complete player build. Missing SDK headers then fail configuration.

The workstation can now build the encoder, both dynamic decoders and all six
static split variants directly from the official 48 kHz checkpoint. It checks
the digest of the same bytes that it reads and never executes pickle code. No
previously exported graph, Python package execution or model download is
needed. Native ATen inference checks every decoder sample, every encoder code
and the normalization scale before the tool publishes a directory. These
dependencies are for model preparation, not for the Cubie player.

Install the CPU LibTorch SDK, ONNX C++ and matching Protobuf development
libraries, libarchive, the ONNX Runtime headers and a matching shared runtime.
Use `Torch_DIR` rather than adding LibTorch to the global CMake prefix path.
Otherwise its bundled Protobuf headers can shadow the system ONNX headers.
If LibTorch is outside the loader search path, set the workstation library
path to its trusted `lib` directory when running the installed exporter.

```sh
cmake -S . -B build/workstation -DCMAKE_BUILD_TYPE=Release \
  -DENCODAUREX_NATIVE_PACKAGE=ON -DENCODAUREX_BUILD_MODEL_TOOLS=ON \
  -DTorch_DIR="$torch/share/cmake/Torch" -DENCODAUREX_ORT_INCLUDE_DIR="$ort_headers" \
  -DENCODAUREX_TEST_CHECKPOINT="$weights" -DENCODAUREX_TEST_ORT_LIBRARY="$ort_library"
cmake --build build/workstation
ctest --test-dir build/workstation --output-on-failure
cmake --install build/workstation --prefix "$fresh_prefix"
"$fresh_prefix/bin/encodaurex-export" encoder "$weights" "$work/encoder" "$ort_library"
"$fresh_prefix/bin/encodaurex-export" decoder "$weights" "$work/decoder" "$ort_library"
"$fresh_prefix/bin/encodaurex-export" split-hybrid-conv "$weights" "$work/split" "$ort_library"
"$fresh_prefix/bin/encodaurex-partition" "$work/split" stage2 "$work/parts"
"$fresh_prefix/bin/encodaurex-partition" lower "$work/split/back.onnx" "$work/probe" \
  --prefix /3/Slice_output_0 --native-elu
```

The example assumes an existing private `$work` directory. Each output must
be new. Older graphs containing ONNX Constant nodes also need the trusted
absolute `ENCODAUREX_ORT_LIBRARY` for folding before partitioning or lowering.
Build generated `candidate.cc` and `replay.cc` with the matched SDK as in
[the NPU guide](NPU-INFERENCE.md). `--native-norm` also requires its reviewed
internal GroupNorm headers. A generated probe is not a compiled NBG. A
simulator result is not silicon evidence. Packaging a supplied NBG does not
prove which graph produced it. Keep NPU release pins in place.

`-DENCODAUREX_BUILD_OVERLAY_TOOL=ON` adds `encodaurex-check-overlay` and needs
libfdt development files. It compares local base and merged DTBs and can run
the ten negative checks. It neither installs the overlay nor contacts a board.
Set `ENCODAUREX_TEST_BASE_DTB` and `ENCODAUREX_TEST_MERGED_DTB` to register
that fixture in CTest. After installing a complete native package, run
`build/workstation/encodaurex-package-test "$fresh_prefix"` before adding
private models, profiles or runtime libraries. It checks the installed files
and rejects leftover scripts. It does not replace tracing real workflows.

The C++ Chromium gate accepts `DRIVER CHROME URL PRIVATE_KEY`. Add `--full`
to exercise the journal, desktop and phone layouts, both music rates, side
recovery, listening in the browser, duplicate-side rejection and lock. The
full gate needs installed encoder and decoder models. Use a disposable console
for acceptance. The gate will not replace an operator's active job or saved
capture. Keep the independent implementations until release parity passes.

To check an existing result without starting a job, use `--saved-capture
EXPECTED_WAV` instead of `--full`. Chromium downloads **Save capture WAV**
and **Export JSON**, checks the audio bytes and report, and verifies that the
same capture is still selected. This mode does not arm hardware or import a file.

## Native diagnostics

Four standalone commands now run without Python or a shell wrapper.
None starts a daemon or opens a sound device.

| Command | What it measures |
| --- | --- |
| `encodaurex-thermal-probe --inventory` or `--seconds 120` | Read-only Linux thermal inventory or an idle window. The window reports temperature medians and peaks, CPU time, interrupt and idle deltas. Process rankings exclude reused PIDs and never read command lines. It requires eight thermal zones. |
| `encodaurex-benchmark-inference --model DIR --plan PLAN.json --output NEW_DIR` | ONNX CPU decode at one or two threads. Plans can measure unpaced decode, paced decode, or concurrent verified modem recovery. Single-thread `--a76` requires an identified allowed core. |
| `encodaurex-benchmark-codec --weights CHECKPOINT --output NEW_DIR INPUT.ecdc` | CPU decode directly from the official checkpoint with ATen. Default mode starts a fresh worker per input. `--paced` keeps a warm worker and paces setup, not the measured decode. Build this with the optional workstation model tools. The player does not require LibTorch. |
| `encodaurex-check-viplite` | One guarded invocation of a hashed control, full or partitioned NBG. Checks the target, ports, quantization, driver interrupt and teardown before publishing output. No CPU fallback. Built with the matching VIPLite headers. |

For an inference plan use one to eight uniquely named trials. Names accept
ASCII letters, digits, hyphens and underscores. For example use
`[{"name":"first","mode":"paced","input":"/private/clip.ecdc"}]`.
For `concurrent` supply a v2 transport WAV and `ecdc_sha256` for its payload.
Both modem recoveries must match. Both benchmarks require real, readable
Linux thermal sensors in normal use. The capture limit is 120 seconds of
source audio per trial and the independent wall time limits still apply.
Inputs and outputs are regular files. The result directory must be new.

`results.json` records `COMPLETE` or `STOPPED`, preparation and trial receipts.
Use `wall_seconds` for the native file decode including PCM output. For
ONNX, `inference_seconds` and the individual JSONL segment times exclude
output. A cold checkpoint trial also reports `process_seconds`. Do not mix
these measurements with historical Python timings. Earlier completed trials
and a failed inference trial's segment log survive a stop. An interrupted
decode does not publish a partial WAV. Initial refusal before worker startup
does not create a result directory.

The VIPLite CLI takes `--library DIR --nbg FILE --sha256 DIGEST --output NEW_FILE`.
Use `--control` for the tiny FP32 control. Real graphs require `--input FILE`
and `--input-sha256 DIGEST`. The default stage is `full`. The other stages
are `stage2` and `stage3`. `--dfp13` is only valid for the full real graph.
It must run as the unprivileged worker of `encodaurex-npu-guard` on the
reviewed target. A mock ABI test does not run this hardware command.

The optional host parity gates use the original checkpoint, independent WAV
fixtures and both bitrates. Add `ENCODAUREX_TEST_BENCH_MODEL` (decoder directory),
`ENCODAUREX_TEST_BENCH_FIXTURES` (matching `input-{3k,6k}.ecdc` and
`reference-{3k,6k}.wav`), `ENCODAUREX_TEST_MUSIC_ENCODER` (encoder directory)
and `ENCODAUREX_TEST_PLAYER_SPLIT` (pinned front graph directory) to the
workstation CMake configuration above. CTest covers cold and warm checkpoint
decode, unpaced and paced inference, two concurrent modem recoveries, packed
codes and scales at eight clip lengths, and the accelerator's real CPU tail
and inactive full-block boundary. These benchmark tests substitute sensor
readings only in the test executable. They do not bypass the installed guard.

## Cubie release evidence

On 24 December 2026 the Cubie selected `735aa11` for both the bench and the
foreground player. The owner console, mixer helper, independent mixer watchdog,
playback supervisor, thermal guard and bounded clock leases use native binaries.
The previous player and bench were reselected during a rollback drill before
returning to the tested release. The owner key and proxy configuration did not change.

| Check | Measured result |
| --- | --- |
| NPU short runs | At both 3 and 6 kbit/s, 190,560 stereo frames matched the independent PCM for that rate. Each run counted five hardware interrupts and verified clock restoration. |
| NPU endurance | The 30-minute **clocked file sink**, at 6 kbit/s, returned 86,514,240 exact frames in 454 cycles. It counted 1,816 NPU blocks, 454 CPU tails and 1,817 interrupts. No gap, underrun or deadline miss. Peak 60.884 °C. Final thermal equilibrium and rollback both verified. |
| Physical HAT output | The selected player submitted 190,560 frames to the HAT at 1/16 gain, with no XRUN or suspend. Drain and close succeeded. This is not a listening test. |
| Physical stereo cable | The headphone output fed the line input. The staged and production trials each recovered 4,097 exact bytes in normal channel order. Neither needed repair or had a missing packet or clipped sample. |
| Independent restoration | The native systemd watchdog restored all 63 controls after the capture helper was killed while the input PCM was running. Both PCMs closed. |
| Actual HTTPS console | Chromium mastered, recovered and listened in the browser at both rates. It downloaded the physical capture and its JSON without replacing the result. Reimport through the proxy returned identical WAV bytes and analyzer measurements, with the source correctly labeled as an import. |

The host suite passed 82 native tests and all 155 independent model-enabled
reference tests. The fresh ARM64 package passed its install audit and all 63
board CTests. These suites are not identical. Keep the independent references
and rollback releases. No cassette recording, playback or tape flip has been
tested. The next physical gate is the [short C60 trial](NATIVE-BENCH.md).

## Compatibility map

The names below omit `.py`. Tests named `test_*` and `native_*` refer to the
workstation suites, not to installed services. Each row names the behavior to
compare, not just the file to translate.

| Reference inputs and entry points | Native destination and release check |
| --- | --- |
| `encodaurex/__init__`, `__main__`, `modem`, `transport`, `speed`, `defects`, `pcm` | `encodaurex` encode, decode, scan, simulate, impair and calibrate. Compare v1 and v2 bytes, PCM, framing, error correction, stopped and failed output publication. |
| `codec`, `cpu`, `inference`, `hybrid`, `player`, `buffer`, `trace`, `timing`, `playback` | Native CPU codec and file player. Compare both rates, reverse sides, repeated or incomplete sides, startup reserve and timing. Do not substitute simulation for a PCM device. |
| `accelerator`, `alsa`, `live`, `npu`, `viplite`, `sustained` | Native decoder library and `encodaurex-play`. Compare CPU tails, ordered PCM samples, deadlines, interrupts, gain, drain and close. Keep separate silicon and software-sink receipts. |
| `tools/bench-io`, systemd mixer watchdog | Native mixer helper and separate watchdog mode. Preserve the ticket protocol, full 63-control baseline, bounded levels, PCM owner check and independent restoration. Native isolated fixtures exist. |
| `tools/thermal_lease`, `frequency_lease` | Native DRAM and A76 lease executables. Preserve reviewed board and policy preflight, bounded duration, JSON lines and an independent guardian. Both restorations must be attempted. Native isolated fixtures exist. |
| `tools/playback_profile`, `a76_worker`, `guard_npu`, `npu_telemetry`, `sustained_monitor`, `thermal_probe` | Native foreground supervision and diagnostics. Retain exact profiles, least privilege, process affinity, thermal cutoffs, readiness and rollback. Reference profiles without an engine must not silently change semantics. |
| `encodaurex/export_codec`, `tools/export_native_encoder`, `npu_graph`, `compile_npu` | Native graph preparation from the original checkpoint and native NBG compiler tooling. Both encoder rates, CPU and split graph outputs and target DFP13 inference need independent reference comparisons. Prebuilt graphs are not an export test. |
| `tools/benchmark_codec`, `benchmark_inference`, `check_overlay`, `check_viplite` | Native workstation and guarded target diagnostics. Preserve the offline and live distinctions, verified fixtures, standard output, failure codes and exclusive file publication. |
| `test_modem`, `test_transport`, `test_capture`, `test_speed`, `test_player`, `test_timing`, `test_playback`, `native_bench_gate` | Native CTest transport, timing and trial suites. Include cross-decoding independent inputs, impaired captures and rejection of damaged outputs. |
| `test_codec_optional`, `test_cpu`, `test_hybrid`, `test_inference`, `test_accelerator`, `test_npu`, `test_viplite`, `native_music_gate`, `native_accelerator_gate` | Native model and SDK test executables. Preserve optional dependency reporting. A skip is not a parity result. |
| `test_alsa`, `test_a76_worker`, `test_inference_guard`, `test_frequency`, `test_thermal`, `test_npu_guard`, `test_profile`, `test_sustained`, `test_overlay`, `native_profile_receipt` | Native process, sensor, rollback and independent receipt tests. File-backed fixture results do not establish hardware restoration or a completed endurance run. |
| `native_browser_gate`, `native_music_browser_gate`, `control_room_browser_gate`, `capture_browser_gate` | Native WebDriver client against real Chromium. Preserve sign-in, expiry, negative controls, responsive layout, artifact bytes and reports. The native failed-replay HTTP fixture is not a substitute for the browser gate. |

The selected `encodaurex-profile` accepts only an explicit `native` engine.
`--dry-run` verifies the input files and prints the worker command without
creating an output or touching the board. `encodaurex-npu-guard --inspect`
reads the board's sensors, reviewed trip points and settings without starting
a worker. On any later release, repeat the target gates before replacing the
selected player controller or its root-owned lease helper.

## Run the isolated gates

```sh
cmake -S . -B build/cxx -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build/cxx
ctest --test-dir build/cxx --output-on-failure
```

The mixer and lease fixtures use disposable files and other native processes.
They open no real PCM, write no system clocks and require no sudo. The replay
fixture starts a private loopback bench with the real analyzer and a fake deck.
It checks record-only, failed decode, complete WAV after a helper error, stop
and expiration. There is no production switch to fake a board or override
privileged sysfs paths.

`receipt-negative-controls` runs the installed-format receipt reader as a
separate process on synthetic evidence. It accepts clean file and device
reports and refuses incorrect PCM, missing hardware interrupts, missed
deadlines, thermal or rollback errors, a short endurance run and failed ALSA
drain or close. This tests what the verifier can reject. Only a new measured
receipt can certify a board run.

Build candidates in a new prefix. Never grant sudo over a user-writable
executable. Install a privileged helper only from a verified build into a
root-owned path. Do not mix independent legacy and native clock leases. While
a hardware gate is open leave the verified guard, owner key and release
selectors intact. Remove references only after tool, hardware and browser
parity plus the no-interpreter packaging audit all pass.
