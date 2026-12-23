# C++20 migration ledger

The compatibility baseline is `938a18d`. A native build is not the same as a
replacement that has passed its release gates. Keep both implementations while
comparing them. Do not remove system Python or Bash. Keep the kernel driver in C
and the existing HTML, CSS and browser JavaScript. Live Tape is separate work.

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

The candidate `encodaurex-profile` accepts only an explicit `native` engine.
`--dry-run` verifies the input files and prints the worker command without
creating an output or touching the board. `encodaurex-npu-guard --inspect`
reads the board's sensors, reviewed trip points and settings without starting
a worker. The native supervisor and its fixed-path privileged lease must pass
the target parity gates before replacing the selected player controller.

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

Build candidates in a new prefix. Never grant sudo over a user-writable
executable. Install a privileged helper only from a verified build into a
root-owned path. Do not mix independent legacy and native clock leases. While
a hardware gate is open leave the verified guard, owner key and release
selectors intact. Remove references only after tool, hardware and browser
parity plus the no-interpreter packaging audit all pass.
