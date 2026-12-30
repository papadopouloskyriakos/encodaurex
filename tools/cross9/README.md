# Receive and play a five-layer Mozart capture

This development checkout has two file inputs for different measurements. The cold receiver grades a complete physical read. The progressive receiver feeds checked source groups to a music consumer as samples become available. Both accept 48 kHz stereo signed 32-bit PCM WAV. The progressive reader expects the canonical 44-byte PCM header produced by the [capture supervisor](../../docs/SIDE-CAPTURE.md).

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

Groups with all 17 checked systematic rows can be released in order immediately. A gap can delay release until the outer block has enough checked rows for repair. The final event records both ENDs when present, the ordered byte count, digest, elapsed time and completion status. A consumer can use earlier verified groups before this archival decision. Keep producer and consumer receipts together.

The [FP32 player guide](PLAYER.md) covers model setup, replay from saved events, restart and the clocked software sink. The full workhorse transport and music-stage measurements were separate runs. The next integration check is a bounded saved-WAV producer and consumer run covering incomplete EOF, final digest, missing groups and restart before measuring them together at tape speed. [Measured results](../../docs/MOZART-SIDE-A.md#progress-toward-playback-at-tape-speed)
