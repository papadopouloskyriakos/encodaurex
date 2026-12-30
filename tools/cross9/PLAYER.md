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

The software sink writes `accepted.wav` at programme level. It opens no PCM device. No hardware XRUN count is available from this sink. Wiring through the guarded WM8960 software quarter-gain and the authorized paired −8 dB headphone route still requires integration and qualification. A live file-fed transport qualification must receive new blocks from the paced ADC. Replaying archived checked rows measures the music consumer separately.
