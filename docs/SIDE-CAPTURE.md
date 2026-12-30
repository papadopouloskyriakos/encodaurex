# Guarded full-side stereo capture

The full-side reader saves both original 48 kHz S32_LE channels. It uses the WM8960 direct `hw:V3,0` LINE IN on the qualified Cubie A7Z, including the measured −6 dB input setting on each channel. The recorder has no playback handle or deck controls. Use the following procedure for a separately authorized playback of an existing Cross9 side.

## Build and stage

Build on a suitable Linux system with a C11 compiler, glibc, pthreads and ALSA development headers. For the board use its target architecture, or build on the board. The worker requires enough ordinary locked memory for its small working set. It fails admission if it cannot lock it.

```sh
cmake -S . -B build/side -DCMAKE_BUILD_TYPE=Release
cmake --build build/side --target encodaurex-isolated-s32
```

The complete native CMake install places `encodaurex-isolated-s32` in `libexec`. In a new private board kit directory, stage that binary and [board](../tools/side-capture/board) under those exact names. Record and verify their transferred SHA-256 digests. From the kit directory create the runtime inventory with `sha256sum board encodaurex-isolated-s32 > SHA256SUMS`. Keep its digest with your edition record. Use a private working directory separate from the release tree.

The board supervisor requires Bash, ALSA utilities, GNU coreutils, util-linux, jq, PipeWire, the user bus and the existing independent systemd mixer watchdog. It checks the supported board, kernel, device-tree binding, card, baseline and active 63-control mixer seals, both endpoints, outstanding restore timers, disk and memory capacity and the exclusive Audio1 reservation. The separate watchdog must already be installed and functioning. Use the existing approved installation procedure for it. Review the [board guidance](../hardware/cubie-a7z/ultra-v3/README.md) before operating physical equipment.

Install the [Cross9 Python requirements](../tools/cross9/requirements.txt) on the monitoring host. The edition's `manifest.json`, `master-receipt.json` and `control-source.bin` supply its public protected-control definitions. The receive observer uses these controls only. Keep full programme and payload references outside the capture directory. Allow at least 2.1 GB of disk space at each end, 1.1 GB free board shared memory and 1.5 GiB available board memory.

## One independent playback

Use private absolute paths and a fresh run name for each attempt. The following examples use `$KIT` for the board kit, `$RUN` for its new capture directory, and `$EDITION` for the edition number. Run the board command in an attended persistent session. Once the operator confirms CUED, meaning rewound and stopped, arm on the board.

```sh
"$KIT/board" arm "$RUN" "$EDITION" CUED
```

On the monitoring host, start the independent mirror in another persistent session. Use the existing SSH host alias for the board. Here `$KIT` and `$RUN` still refer to absolute board paths. `$CONTROLS` and the fresh `$MIRROR` are local.

```sh
python3 tools/side-capture/monitor.py "$KIT/board" "$RUN" "$EDITION" \
  "$CONTROLS" "$MIRROR" --ssh "$BOARD_HOST"
```

Wait for **ARMED** from the host monitor. Its receipt records advancing board hardware, saved frames, disk bytes and two growing host mirror sizes. Physical admission requires at least 12 seconds of recorded input. When the operator confirms real playback, relay that once on the board. Follow the host monitor's protected controls and STOP notice.

```sh
"$KIT/board" playing "$RUN" "$EDITION"
```

The host requires both edition-specific ENDs 60017 and 60018, their checked row contents and spacing, and 300,000 saved stereo frames after END2. It syncs the independent mirror and requires the board to confirm it has also saved that interval. If there is a capture fault, cue STOP immediately. To abort an acquisition explicitly, use `"$KIT/board" abort "$RUN" "$EDITION"`. Record the separate mechanical confirmation when it arrives.

```sh
"$KIT/board" stopped "$RUN" "$EDITION"
```

Closure drains accepted frames and restores the mixer. Preserve both run directories. Compare `capture.wav` at the two ends using `receipt.json` in the host directory. The receipt separately records capture completion, any observed EPIPE, measured reader intervals and sampled ALSA hardware headroom. A matched, sealed prefix may survive an acquisition fault. Hash agreement alone cannot certify a complete side. The optional decoder and exact file comparison are subsequent steps. The monitor releases a WAV only after matching the provisional board bytes and the independently calculated canonical WAV digest. Network resumes start at the received byte count. Completed recopy never stands in for a growing mirror.

## Limits and evidence

The isolated input worker requests 2,048-frame periods and a 16,384-frame hardware ring. The receiving thread hands original sample frames to a 131,072-frame queue for a separate writer. Only persisted frames advance the counter. ALSA EPIPE and queue overflow fail closed. A whole-reader service gap above 341.333 ms can still exhaust the direct hardware ring.

The supervisor renews its independent restoration ticket after 12 seconds and refuses a ticket aged 34 seconds. It checks the lease on renewal and checks PCM ownership, closed output and progress on each poll. The one-shot caps the PLAYING wait at 300 seconds, runout at 1,980 seconds after PLAYING and the total acquisition at 2,300 seconds. Missing terminals and timeouts retain a partial outcome.

The isolated worker on the fourth physical Mozart playback saved 87,595,024 stereo frames with zero XRUNs and a matching independent mirror. Its maximum successful-read interval was 94.552 ms and its minimum sampled free hardware capacity was 12,208 frames (254.333 ms). The earlier third playback had a fatal 455.916 ms service gap. The measurements did not establish storage as its cause. The portable supervisor and mirror entry points also have a separate file/null test using synthetic protected ENDs, an injected EPIPE, duplicate admission and a deliberately corrupted mirror.

```sh
ctest --test-dir build/side -R side-capture --output-on-failure
```
