# Offline virtual cassette player

This experiment uses real EnCodec compression, actual stereo modem WAVs and
PCM-only receivers. It writes a reconstructed music WAV. Playout and the tape
flip are modeled offline. It does not open a sound device or implement live
streaming. No physical cassette or MIC ULTRA+ has been tested by these commands.

The [v1 modem](MODEM.md) stays unchanged. The optional
[v2 transport](TRANSPORT-V2.md) adds packet reacquisition and interleaved erasure
correction. Both work with the Python standard library alone.

## Optional CPU environment

Use a private directory outside the checkout for the environment and artifacts.
The tested host stack was Python 3.11.2, torch 2.8.0+cpu, torchaudio 2.8.0+cpu,
EnCodec 0.1.1, NumPy 2.2.6 and einops 0.8.1. These packages are optional and are
not installed by the application. An isolated environment can be prepared with
the following commands when package access is intended.

```sh
ea_review_dir=$(mktemp -d)
python3 -m venv "$ea_review_dir/venv"
"$ea_review_dir/venv/bin/python" -m pip install \
  --index-url https://download.pytorch.org/whl/cpu torch==2.8.0 torchaudio==2.8.0
"$ea_review_dir/venv/bin/python" -m pip install \
  encodec==0.1.1 numpy==2.2.6 einops==0.8.1
```

Use the official checkpoint `encodec_48khz-7e698e3e.th` from
[Meta's model host](https://dl.fbaipublicfiles.com/encodec/v0/encodec_48khz-7e698e3e.th).
The official loader checks the published filename hash prefix. This experiment
also pins the full SHA-256 observed for that artifact.

```text
7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc0961
```

Set `ea_weights` to that local file and `ea_python` to the environment's Python.
The reference neural commands require `--weights`. The optional
[CPU inference path](CPU-INFERENCE.md) instead uses a verified exported model
and does not load PyTorch during playback. Missing packages or mismatching
weights fail without a substitute codec. Commands never download a model.
The EnCodec source package 0.1.1 used here had SHA-256
`36dde98ccfe6c51a15576476cadfcb3b35a63507b8b8555abd69889a6fba6772`.
The upstream code has its own MIT license. No third-party code or model weights
are included in EncodAurex or relicensed by its GPL license.

## Run a full demonstration

From the repository root, choose new output directories outside Git.

```sh
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
"$ea_python" -m encodaurex player demo "$ea_review_dir/virtual-3k" \
  --weights "$ea_weights" --bandwidth 3
"$ea_python" -m encodaurex player demo "$ea_review_dir/virtual-6k" \
  --weights "$ea_weights" --bandwidth 6
cmp "$ea_review_dir/virtual-6k/clean-codec.wav" \
  "$ea_review_dir/virtual-6k/reconstructed.wav"
```

The default creates 80 seconds of original deterministic stereo music-like
material with headroom. It compresses the audio, divides the official ECDC
container across two v2 tapes, changes each tape's speed and applies defects.
The source tapes and temporary side payloads are removed before independent
receiver processes run. Each receiver receives only a capture path and new
output paths. No original payload, speed settings or packet count is supplied.

Each side contains its own checked envelope `>8sBBQQ32s`. Its fields are magic
`EA-SIDE\0`, envelope version 1, side identity 0 or 1, total container length,
fragment offset and complete container SHA-256. These bytes are transported
inside v2. Recovery identifies the sides from their contents, rejects duplicates
or mismatched sides, verifies coverage and checks the complete container hash.

Both sides have 101 ms lead, 0.3% wow and 0.1% flutter. A has a -0.4% offset and
B a +0.3% offset. Wow phases are 31 and 78 degrees. Flutter phases are 127 and
88 degrees. Both use gains 0.46 and 0.64, leakage 0.02 and Gaussian noise sigma
45 PCM counts. Seeds are 91 and 92. A 100 ms stereo mute starts at 1.25 seconds
in each final capture. Reports include the effective dropout frame counts.

The review directory retains `original.wav`, `clean-codec.wav`,
`capture-a.wav`, `capture-b.wav`, `recovered.ecdc`, `reconstructed.wav` and
`report.json`. The reconstructed WAV must match the clean codec WAV byte for
byte. This proves lossless transport of a lossy codec result. It does not mean
that the codec output matches the source music.

## Record and replay other audio

Input must be 48 kHz, 16-bit stereo PCM, at most 120 seconds. No automatic
resampling or personal media discovery is performed.

```sh
"$ea_python" -m encodaurex player record input.wav "$ea_review_dir/recording" \
  --weights "$ea_weights" --bandwidth 6
"$ea_python" -m encodaurex player replay \
  "$ea_review_dir/recording/side-a.wav" "$ea_review_dir/recording/side-b.wav" \
  "$ea_review_dir/replay" --weights "$ea_weights" --flip 10 --reserve 18
cmp "$ea_review_dir/recording/clean-codec.wav" "$ea_review_dir/replay/reconstructed.wav"
```

Substitute two externally impaired captures for the supplied side WAVs when
replaying. The stdlib-only `player recover a.wav b.wav result.ecdc` command
reassembles the compressed bytes without importing the neural stack. The
`music`, `codec encode`, `codec decode` and `codec inspect` commands expose the
individual steps. All output paths must be new.

## Codec accounting

The official stereo model uses 48 kHz, 150 latent frames/s, 10-bit indices and
two or four codebooks for nominal 3 or 6 kbit/s. Its one-second segments overlap
by 10 ms and start every 47,520 samples. Every segment carries a 32-bit scale.
The official ECDC format also has a nine-byte header, JSON metadata and bit
padding. The stdlib layout reader bounds and validates these fields and accounts
for the exact stored bytes. Entropy coding and the language model are disabled.

The bridge's independently unpacked codes produce exactly the same samples as
the official decompressor in the optional parity test. The complete model is
noncausal. No streaming neural implementation is claimed.

## Buffer clock and limits

The reservoir stores actual verified encoded bytes in a bounded queue. It rejects
overlap, missing coverage and overflow. The default encoded capacity is 65,536
bytes. A second modeled queue holds at most 30 seconds of decoded stereo audio,
equivalent to 11,520,000 float32 PCM bytes. Neural model memory, working tensors
and a frame of overlap workspace are additional and are not included in that
queue capacity.

One decoder waits for each complete segment's in-order bytes, works ahead while
earlier audio plays and stops when the decoded queue is full. Arrival events
continue during computation. Its latencies are measured one segment at a time
with the actual local CPU model. Setup is reported separately. An optional cold
decoder start delays its first job. A faster-than-real-time decoder can remain
gapless with reserve. A slower decoder can underrun despite early data.

The default startup reserve is 18 seconds. The modeled flip starts after the full
A capture and lasts 10 seconds before B begins. Reports distinguish B's first
valid packet, first data packet, first in-order bytes and first segment's required
bytes. A repaired first block can arrive much later than other valid B data.
The actual interval from A's last good end record to those playable B bytes is
also reported. A qualifying flip pass must start playback at least five seconds
before A ends and stay playing across that interval without any gap.

Minimum decoded reserve during the interruption is separate from the normal
end-of-song drain to zero. A negative control uses a small reserve. A second
control changes only the flip from 10 to 40 seconds while preserving data,
reserve, measured decode latencies and capacities.

The optional `--reserve 24` profile increases margin. Both 18 and 24 seconds
were evaluated against the same recorded captures and measured segment times.
The default 80-second demo also reports this higher-reserve model without
encoding or decoding the audio again.

Arrival records are retrospective after whole-stream verification. Neural
decoding and WAV generation run offline. The model does not yet include a live
audio sink, concurrent modem CPU contention, OS scheduling jitter, device clock
drift or physical leader handling. The offline wrapper loads bounded whole songs
up to 120 seconds. Its memory use is larger than the modeled streaming queues.

## Checks and primary references

```sh
python3 -m unittest discover -s tests -v
ENCODAUREX_TEST_WEIGHTS="$ea_weights" "$ea_python" -m unittest discover \
  -s tests -p test_codec_optional.py -v
```

Without the explicit checkpoint variable, the real neural parity check is
skipped. Core transport and buffer tests remain runnable without dependencies.
`tools/benchmark_codec.py` offers short Linux trials with thermal sensors, one
worker, a 70°C ceiling and an optional paced cold initialization. It never uses
sudo or changes CPU policy. A stopped trial is not a valid decode measurement.

- [Official EnCodec implementation and model](https://github.com/facebookresearch/encodec)
- [Official model segmentation and decode](https://github.com/facebookresearch/encodec/blob/main/encodec/model.py)
- [Official ECDC serialization](https://github.com/facebookresearch/encodec/blob/main/encodec/compress.py)
- [Official bit packing](https://github.com/facebookresearch/encodec/blob/main/encodec/binary.py)
- [PyTorch installation guidance](https://pytorch.org/get-started/locally/)
- [Measured software results](SOFTWARE-RESULTS.md)

[Project overview](../README.md) / [Bench plan](VALIDATION.md)
