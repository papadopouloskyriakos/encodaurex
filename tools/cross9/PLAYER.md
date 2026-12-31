# Five-layer checked-row player

See the [Cross9 receiver guide](README.md) for capture input, cold grading and progressive event production.

The file player accepts Cross9 source rows in release order. Every complete group or block comes from the receiver's CRC and parity checks for the current read. It decodes the five four-book lanes, applies each stored FP32 scale, runs a single FP32 stereo waveform decoder with ONNX Runtime and overlaps adjoining segments at stride 47,520. Programme output is 48 kHz stereo PCM16.

Prepare a private bundle with NumPy and PyTorch. Supply the edition’s stock EnCodec 48 kHz checkpoint, four-book extension NPY and privately archived FP32 latent-input ONNX graph. The helper checks their SHA-256 digests. The lookup table and model are not included in the repository.

```sh
python3 tools/cross9/prepare_player.py "$stock" "$extension" "$latent_graph" "$new_model_dir"
```

Install NumPy and CPU ONNX Runtime in the playback environment. The measured host used 1.32.0 for ONNX Runtime. Launch the receiver with stdout piped to the player, supplying its row-output directory as `--blocks`. Retain the receiver’s exit status with `set -o pipefail`. To consume an archived JSONL with its original ADC timing, use the following command. Choose the verified first START tag frame for the time origin.

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 tools/cross9/play.py \
  --edition 1832066059 --model "$new_model_dir" --blocks "$block_dir" \
  --input "$block_events" --replay-from "$first_start_frame" --out "$new_output"
```

For unpaced numerical comparison, replace `--replay-from "$first_start_frame"` with `--fast`. The sink starts after the first decoded segment plus the selected wall-clock reserve (8 s by default). Up to 24 ready PCM segments can queue. A missed enqueue produces an explicit zero hold. A missing source segment produces silence on programme time and resets the overlap tail. `--resume-after-segment N` takes the same read’s metadata and ordered row history, skips through the last accepted segment and starts with a fresh overlap. A missing first header, malformed source row or wrong edition fails admission. The bounded sink records source gaps, extra hold frames, wakeup lateness, runtime cost and its output digest.

The player exits 0 with `COMPLETE` when the receiver declares completion, both sides agree on the ordered byte count and SHA-256, all 19 protected control numbers and roles were observed in order, and the requested programme frames reached the sink. It checks source rows before a restart fence as well. A cut, contradictory terminal, source gap, stalled JSON line or blocked sink gives exit 3 and a `PARTIAL` receipt with reasons. A cut before playable audio produces an empty WAV and null first-audio times. The idle timeout defaults to 180 seconds. Deliberate startup reserve and forward progress on the output clock are accounted for separately.

The decoder publishes complete PCM segments to a bounded shared queue. An independent process plays them on an absolute 48 kHz clock. On Linux each 480-frame period goes to a preallocated 3,072,000-byte memory file. A second thread copies 250 ms blocks to `accepted.wav` and releases their slots. If storage falls 16 seconds behind, the clock waits for a free slot. The writer records that delay against its original deadline. A storage error or a stalled final drain fails the player. Unpaced rendering writes straight to the WAV.

The receipt records both wakeup lateness and elapsed time from the scheduled start of a period until its complete PCM write returns. The limit is 10 ms for each. The optional `--clock-lead-ms` setting accepts 0 through 10 ms. At one full period of lead the clock stays runnable between consecutive writes. A positive value trades writer CPU time for wakeup margin while keeping the original 48 kHz schedule. The receipt records writer thread CPU time. It also records the slowest archive write, the longest delay from sealing a block to its WAV write returning, and the time to sync the finalized WAV. These measurements describe software playback. The [joined replay procedure](README.md#replay-a-whole-side) grades the saved WAV against the programme reference.

With `--clock-library`, the player queues up to 25 periods for a native writer thread. It uses an absolute monotonic timer and the configured wake lead for each period. An optional `--standby-cpu` runs a second ordinary thread that can take a period 2 ms after its scheduled start. Both threads check the same sequence under one lock. Exactly one thread issues the write, and the receipt counts periods written by the standby. The winning thread samples the monotonic clock immediately before the write and again after a successful full-length return. A short or failed write fails the sink. The collector reads the saved timestamps and the archiver receives each block once every write in it has finished. `clock_thread_cpu_s` measures the CPU time used by the native clock threads. Pass the same library to the CLI test below to include a paced final-segment comparison.

To repeat the terminal, timeout, gap and restart tests, use a complete checked group directory, its original event log and the prepared model.

```sh
python3 tools/cross9/check_player.py "$block_dir" "$new_model_dir" "$new_test_dir"
```
