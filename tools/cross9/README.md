# Receive and play a five-layer Mozart capture

The cold receiver grades a complete physical read. The progressive receiver feeds checked source groups to a music consumer as samples become available. Both accept 48 kHz stereo signed 32-bit PCM WAV. The progressive reader expects the canonical 44-byte PCM header produced by the [capture supervisor](../../docs/SIDE-CAPTURE.md).

## Grade a closed capture

Use Linux and a Python environment with the [pinned NumPy and SciPy versions](requirements.txt). Leave Python assertions enabled. Run from the repository root with an existing parent directory and a fresh output name. Each command uses absolute paths for the input and output variables. For edition 1832066059 the blind stage is

```sh
python3 -m pip install -r tools/cross9/requirements.txt
python3 tools/cross9/recover_adc.py "$adc" "$grade_dir" --edition 1832066059 --workers 8
```

The cold receiver scans the entire capture for protected controls and requires consecutive allocations bracketed by two STARTs and two ENDs. It tries pooled stereo equalization first. For blocks below 17 checked coded rows per group on average, it retries incomplete groups at the local chirp estimate, then at the adjacent-chirp spacing estimate if a deficit remains. Newly checked rows can seed subsequent fits from the same read. Conflicting packets stop the run. The output includes both candidate inventories, their seal, ordered available bytes, missing row indices and per-block margins. Exit 0 means blind assembly completed, 2 means partial assembly and 3 means control admission failed.

After blind assembly, run the independent verifier once with the sealed comparison directory and the write and read receipts for this physical capture. The directory contains `manifest.json`, `control-source.bin`, `source.bin` and `master.wav`.

```sh
python3 tools/cross9/verify_result.py "$grade_dir" "$adc" "$comparison_dir" \
  "$write_receipt" "$read_receipt"
```

Keep `blind-assembly.json`, `candidate-seal.json`, `certification.json` and `verification.json` with the WAV. The verifier checks the archived sample windows, protected terminals and retained tail, recovered file and hardware evidence. The frozen entry point hashes to `cd3503bfa18a61eff4d31e41b38680ff8bf0966f344dc356498c9d41e738c493`. Record the Git revision as well so a rerun identifies its full dependency tree.

## Inspect progressive release from a saved WAV

```sh
python3 tools/cross9/stream.py "$adc" "$group_dir" --edition 1832066059 \
  --workers 5 --paced > "$event_log"
```

Set `group_dir` to a new directory name. Keep the event log outside that directory. The paced reader exposes samples at 48,000 stereo frames per second. Omitting `--paced` measures unpaced file processing. Use `--start-frame` and `--stop-frame` for a bounded test. A cut before the terminals gives a partial result. On a growing mirror, `--closed-flag` follows file growth until the producer creates the indicated flag. The receiver limits read windows and checks for excess lag or stalled input.

Groups with all 17 checked systematic rows can be released in order immediately. When an entire outer block has all its systematic rows, the progressive receiver checks packet identities, both source CRCs and every received parity row directly. If a source row is missing, the frozen outer decoder reconstructs and verifies the available rows before the block can finish. Workers can start up to three groups of the next block while finishing the current one. The progressive equalizer first tries a single-precision weighted fit. A group with fewer than 20 checked packets also gets the cold receiver’s double-precision fit on the original observations. The receiver reconciles checked packets from both fits before outer repair. All releases stay in tape order. The final event records both ENDs when present, the ordered byte count, digest, elapsed time and completion status. A consumer can use earlier verified groups before this archival decision.

## Replay a whole side

Prepare the private model as described in the [FP32 player guide](PLAYER.md). Choose a new output directory. Run the following in Bash with the receiver and player Python environments selected. They may be the same executable. The receiver reads the archived ADC on a 48 kHz clock. The player writes a stereo WAV.

```bash
mkdir -m 700 "$run"
set -o pipefail
"$rx_python" tools/cross9/stream.py "$adc" "$run/groups" --edition 1832066059 --workers 10 --paced |
  "$player_python" tools/cross9/play.py --edition 1832066059 --blocks "$run/groups" \
    --model "$model" --out "$run/pcm" --reserve 24 --slots 40
status=("${PIPESTATUS[@]}")
python3 tools/cross9/replay_report.py "$run/groups" "$run/pcm" "$reference_wav" --paced \
  --receiver-exit "${status[0]}" --player-exit "${status[1]}" > "$run/report.json"
```

On the qualified Cubie A7Z, use the file replay supervisor with a Python environment containing the receiver and player dependencies. It requires closed capture and playback endpoints, samples all eight temperature zones and records both exit statuses in `guard.json`. On Linux, build the CMake target `encodaurex-cross9-clock`. Place `libencodaurex-cross9-clock.so` beside the supervisor or supply its path with `--clock-library`. The player queues up to 25 PCM periods. A native thread on CPU 5 wakes 1 ms early, waits until the scheduled start on the monotonic clock and writes the period directly to the memory file at ordinary priority. A standby on CPU 4 can write the next unclaimed period 2 ms after its original start. Two ONNX inference threads share CPUs 6 and 7 to decode FP32 audio. The thread that drains the memory file to the WAV also runs on that pair. The receiver coordinator uses CPU 7. Its six lower-priority workers can use CPUs 0–4, 6 and 7. CPU 5 is reserved for the writer within this replay. The startup reserve is 24 seconds.

```sh
python3 tools/cross9/replay_cubie.py "$adc" "$new_run" --edition 1832066059 --model "$model"
```

The installed operator command supplies the verified model and Python dependencies.

```sh
encodaurex-cross9-replay "$adc" "$new_run" --edition 1832066059
```

Run `replay_report.py` wherever the comparison WAV is available. Use the board's `groups/events.jsonl`, `pcm` directory and exit statuses. Receiver times start when the input opens. Player times start after model setup. The report measures first source, first PCM, first playback, maximum sampled input lag, queue depth, zero holds, missing programme frames and final drain. PCM comparison uses the original programme timeline, checks the file digest and verifies the position, duration and silence of each extra hold. A full-side pass requires the entire reference programme within four PCM16 counts per channel sample. Paced runs also require zero holds and a measured wakeup and completed PCM write within 10 ms for every period. Older receipts lack completed-write timestamps and cannot establish this timing grade. The grader returns exit 3 for a failed grade. The Cubie operator command returns 3 for partial content and 4 for complete content that misses continuity or timing. The report includes SNR and measures memory-file timing, eMMC archive writes and final file sync separately. Physical output needs a separate underrun measurement. [Full-side results](../../docs/MOZART-SIDE-A.md#progress-toward-playback-at-tape-speed)

## Reproduce the weak-block comparison

Select group 833 for read02 or 133 for read04. Use each capture's own cold inventory. The source file grades the assembled bytes after all trials for that read have finished.

```sh
python3 tools/cross9/check_waveform.py "$adc" "$grade_dir" "$comparison_dir/source.bin" \
  "$new_measurement" --first-group "$group"
```

Each case starts from the original stereo samples. The test erases a short interval, mutes one channel over one group, or changes the local speed smoothly across the block. The receipt lists correct, missing and wrong bytes and cumulative processing time after each retry.
