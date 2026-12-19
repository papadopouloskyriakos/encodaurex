# EncodAurex

![EncodAurex. Digital music. Analog tape. Two modem signals beside a Type I C60 cassette.](docs/img/banner.svg)

**Can you flip a cassette in the middle of a guitar solo and hear every note?**

EncodAurex is a DIY experiment in storing digital music on ordinary Type I
cassettes. Imagine reading 40 seconds of music from 30 seconds of tape.
The player could save the extra ten seconds in RAM and keep playing while
you turn the cassette over.

> **Runnable software experiment.** The offline stereo WAV modem can recover
> binary data from PCM alone, track speed variation and repair limited packet
> loss. An optional real EnCodec bridge and virtual cassette player reconstruct
> stereo music and model a tape flip. Live audio and tape measurements are ahead.

[Bench plan](docs/VALIDATION.md) / [Project charter](docs/CHARTER.md) / [Brand kit](docs/brand/README.md)

## Try the offline modem

No Radxa, tape deck or sound card is needed for this step. From the repository
root, use Python 3.9 or newer. There are no extra dependencies.

```sh
ea_demo_dir=$(mktemp -d)
python3 -m encodaurex demo "$ea_demo_dir/demo.wav"
python3 -m encodaurex decode "$ea_demo_dir/demo.wav" "$ea_demo_dir/recovered.bin"
python3 -m encodaurex encode "$ea_demo_dir/recovered.bin" "$ea_demo_dir/again.wav"
cmp "$ea_demo_dir/demo.wav" "$ea_demo_dir/again.wav"
python3 -m encodaurex calibrate "$ea_demo_dir/loopback.wav"
python3 -m unittest discover -s tests -v
```

The demo verifies 4,097 deterministic bytes through a real 48 kHz, 16-bit stereo
WAV. `encode` and `decode` also accept your own binary input and a new output
path. Existing outputs are refused. Failed decoding leaves no recovered file.
Keep generated files outside Git. No command plays sound.

Try a complete capture with speed offset, wow, flutter and a shifted start.

```sh
python3 -m encodaurex simulate "$ea_demo_dir/demo.wav" "$ea_demo_dir/capture.wav" \
  --offset -1 --wow 0.3 --flutter 0.1 --lead 0.101
python3 -m encodaurex decode --recover "$ea_demo_dir/capture.wav" "$ea_demo_dir/tracked.bin"
cmp "$ea_demo_dir/recovered.bin" "$ea_demo_dir/tracked.bin"
```

Both channels are required. This DQPSK baseline runs at **9.6 kbit/s gross**.
Commands report payload rate using the full audio duration, including framing.
The original v1 format uses CRC-32 with no error correction. The default decoder
requires exact timing and alignment.
`--recover` acquires and tracks timing from the stereo carrier. It has passed
synthetic captures, not real tape. The **2 x 5.79 kbit/s** target below remains a
separate hardware experiment. See the [WAV protocol](docs/MODEM.md) and
[timing recovery tests and limits](docs/TIMING.md).

## Try packet recovery and a virtual cassette

The opt-in v2 format reacquires later packets and repairs one missing data block
per group with interleaved XOR parity. Its full-payload integrity check must pass
before it publishes an output. Existing v1 commands and files remain supported.

```sh
python3 -m encodaurex encode --format v2 "$ea_demo_dir/recovered.bin" "$ea_demo_dir/fec.wav"
python3 -m encodaurex impair "$ea_demo_dir/fec.wav" "$ea_demo_dir/dropout.wav" \
  --drop both,1.2,0.1,0
python3 -m encodaurex decode --format v2 "$ea_demo_dir/dropout.wav" "$ea_demo_dir/repaired.bin"
cmp "$ea_demo_dir/recovered.bin" "$ea_demo_dir/repaired.bin"
```

The [virtual-player guide](docs/VIRTUAL-PLAYER.md) explains the isolated optional
EnCodec environment and verified local weights. Once those are ready, this
command creates original stereo audio, two impaired tape-side captures, a
byte-verified reconstructed music WAV and a playback timing report.

```sh
"$ea_python" -m encodaurex player demo "$ea_review_dir/cassette-demo" \
  --weights "$ea_weights" --bandwidth 6 --reserve 24
```

This virtual demo does not play sound. The 24-second reserve is an optional profile with
more margin than the 18-second baseline. Both passed the measured 80-second
synthetic demo at 3 and 6 kbit/s. Longer flips can still underrun. See the
[v2 protocol](docs/TRANSPORT-V2.md), [measured results](docs/SOFTWARE-RESULTS.md)
and commands for recording and replaying your own stereo WAVs in the guide.

## Decode with a smaller CPU runtime

The optional ONNX path reads one ECDC segment at a time and writes stereo PCM
without loading PyTorch. It preserves normalization, overlap and short tails.
See the [CPU inference guide](docs/CPU-INFERENCE.md) for verified model export,
isolated dependencies, streaming and measurements.

```sh
"$ea_python" -m encodaurex cpu export "$ea_review_dir/cpu-model" --weights "$ea_weights"
"$ea_cpu_python" -m encodaurex cpu decode "$ea_review_dir/cassette-demo/recovered.ecdc" \
  "$ea_review_dir/cpu-result.wav" --model "$ea_review_dir/cpu-model"
```

The earlier CPU-only A7Z trials missed deadlines and reached thermal
guards. The opt-in paced stream avoids catch-up bursts. It does not replace
adequate cooling.

The [NPU investigation](docs/NPU-INFERENCE.md) includes a verified CPU split
and matched vendor simulator experiments. The [partition experiments](docs/NPU-OPTIMIZATION.md)
add checked stage-2 and stage-3 candidates with calibration and accuracy results.
The [hardware playback guide](docs/NPU-PLAYBACK.md)
adds verified VIPLite execution and a clocked file sink. The original FP16
suffix exceeds the 990 ms budget. No sustained playback or thermal benefit
was established for that FP16 path.
The [thermal investigation](docs/THERMAL.md) measures a reversible idle DRAM
profile and records the guarded partition retries, including a safety stop.
The separate [80 C benchmark profile](docs/BENCHMARK80.md) retains kernel
protection and compares all four NPU paths at both rates. One separate INT16
6 kbit/s trial restricted to the big cores completed four full blocks in
416 to 426 ms each with no gap. This is a short result, not a sustained claim.

The [bounded sustained trial](docs/SUSTAINED.md) then repeated that verified
6 kbit/s music for 591.68 seconds before the CPU big idle zone reached the
80 C project stop. All 745 produced blocks met their deadlines with no
reported sink underruns. Every completed clip matched the verified PCM.
Thermal equilibrium was not reached, so continuous deployment still needs
cooling validation. The trial restored its temporary DRAM setting.

The subsequent [A76 cap validation](docs/FREQUENCY.md) completed 1083.81 seconds
of audio at a temporary 1014 MHz maximum, with a clocked software sink.
All 1365 blocks met their deadlines with exact verified PCM and no underruns.
The hottest zone peaked at 75.107 C. Two final stability checks passed, but
the required three consecutive checks were not reached before the bounded
stop. That trial did not establish thermal equilibrium.

The opt-in [bounded playback profile](docs/PLAYBACK.md) automates the temporary
1014 MHz A76 cap, DRAM demand scaling, independent thermal guard and rollback.
It accepts ordinary ECDC files and adds an explicit ALSA output option.
No boot service or permanent configuration is installed.
The 30-minute follow-up verified 1802.38 seconds of PCM but recorded one
501.715 ms queue gap. Thermal stability qualified during two intervals but
not at the final check. The guide separates those results and documents the
host-tested optional 1.98-second startup buffer.

## Two channels, one stream

A regular deck would play modem tones. Both tape channels carry parts of
one data stream. The decoder reconstructs the stereo music from those bits.

**To record**, the software encoder compresses the music, packs the data into
frames with synchronization and error correction, and turns those frames into
two audio signals for the deck's AUX input.

**To play from tape**, the proposed Radxa Cubie A7Z player would capture both
signals, recover the frames and buffer verified data for the music decoder.
The current virtual player reads WAV captures and models that buffer offline.

The planned [Live Tape deliverable](docs/CHARTER.md#live-tape) adds continuous
cassette input with selectable startup reserve. It remains open and does not
change the current playback defaults.

The optional codec is [EnCodec](https://github.com/facebookresearch/encodec)
at **3 or 6 kbit/s** for stereo music. Its 48 kHz stereo model uses future audio
frames. The software reports actual serialized rate, segment decode time and
startup reserve. Physical tape playback and listening checks remain unverified.

## What a ten-second flip costs

The clock starts at the last good frame on side A and stops at the first
usable frame on side B. That includes the leader and the time it takes the
modem to lock on again.

| Quantity | Working budget |
| --- | --- |
| Modem target | 2 x 5.79 kbit/s = **11.58 kbit/s** before overhead and losses |
| Music consumed in 10 seconds | 6 kbit/s x 10 s = **60 kbit**, or **7.5 kB** |
| Example recovery rate | At 8 kbit/s of verified music data, the buffer gains **2 kbit/s** |
| Time to build that reserve | 60 kbit / 2 kbit/s = **30 seconds** of steady playback |

This example assumes a constant music rate. Real dropouts, decoder lookahead
and longer flips need extra reserve. The test passes if the player
makes it through the flip with no buffer underrun or audible gap.

## On the bench

| Proposed hardware | First thing to verify |
| --- | --- |
| [Toshiba AUREX AX-W10C](https://www.aurex.jp/products/ax-w10c/) | Record distinct signals through AUX and recover both from the wired headphone output. |
| [Radxa Cubie A7Z](https://docs.radxa.com/en/cubie/a7z) with Allwinner A733 and 8 GB RAM | Measure how fast it can recover frames and decode music at the same time. |
| [RaspiAudio MIC ULTRA+](https://raspiaudio.com/product/ultra/) | Confirm the board revision, driver support on the Cubie and independent left and right capture on the line input. |
| RTM Type I cassettes | Start with C60, the length Toshiba recommends. Repeat the tests separately on C90. |

**Start with a cable.** With input monitoring off and levels low, loop the
interface output back to its line input using a 3.5 mm stereo TRS cable.
Send a tone on the left alone, then the right alone, then both. Measure how
much leaks into the silent channel before adding the cassette transport.

Follow the [validation sequence](docs/VALIDATION.md) from that first cable test
through a full tape flip.

## License

EncodAurex's original materials are licensed under the
[GNU General Public License version 3](LICENSE) (SPDX: `GPL-3.0-only`).

This license does not apply to third-party software, hardware, linked
dependencies or model weights, which remain subject to their own terms.
