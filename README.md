# EncodAurex — Neural Cassette Dock

![EncodAurex. Digital music. Analog tape. Two modem signals beside a Type I C60 cassette.](docs/img/banner.svg)

![A cassette in the clear-lidded AUREX portable deck, cabled to the Cubie and its audio HAT on the test bench.](docs/img/encodaurex-tape-bench.jpg)

**Can you flip a cassette in the middle of a guitar solo and hear every note?**

EncodAurex is a DIY experiment in storing digital music on ordinary Type I
cassettes. Imagine reading 40 seconds of music from 30 seconds of tape.
The player could save the extra ten seconds in RAM and keep playing while
you turn the cassette over.

## Mozart made it back, five layers intact

One write and one playback of a 30-minute TDK B-60 side brought back **28:55.903 of stereo Mozart**. An offline receiver with targeted blind retries recovered all **6,681,408 ordered bytes**, 122/122 blocks and 19/19 controls. The fresh five-layer render matched the pre-write encoded WAV across all **83,323,353 stereo frames**. Both recording and capture logged zero XRUNs.

The transport carried **34.999 kb/s** during payload bursts and **29.695 kb/s** over the complete 1,800-second master. The music codec carries five nominal 6 kb/s layers. Full-side real-time five-layer playback on the Cubie is the next playback test.

**[Play five-layer Mozart](https://papadopouloskyriakos.github.io/encodaurex)** · [Full programme and Source](https://papadopouloskyriakos.github.io/encodaurex/#programme) · **[Listen blind to three and five layers](https://papadopouloskyriakos.github.io/encodaurex/#compare)** · [Physical verification and rate measurements](docs/MOZART-SIDE-A.md) · [Recording credits](docs/listening/CREDITS.md)

> **Earlier Side A result · 23.43757 kb/s from the operator’s PLAYING report to the reported side end.** One write and one playback of TDK B-60 Side A on 28–29 December 2026 yielded **5,348,880 ordered bytes**. The experimental receiver decoded the saved stereo recording offline. The file matched its pre-recording SHA-256. The frozen receiver recovered 4,827,424 bytes, and the four-byte correction-margin target remains unmet.

## Listen to Wagner from a real cassette

The two full players cover the same **28:41.007** and the same 82,608,335 stereo frames. The first plays the PCM fed to the encoder. The second plays one continuous offline decode of the verified Side B tokens, before headphone gain. Switch players at the same position or jump to the brass entrance in *Ride of the Valkyries*.

| Original stereo programme | 18 kb/s stereo from the cassette |
| --- | --- |
| <picture><source srcset="https://raw.githubusercontent.com/papadopouloskyriakos/encodaurex/main/docs/img/wagner-original-waveform.png" />![Original programme amplitude](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-side-b-original-48k.wav)</picture> | <picture><source srcset="https://raw.githubusercontent.com/papadopouloskyriakos/encodaurex/main/docs/img/wagner-tape-waveform.png" />![Tape decode amplitude](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-offline-tape-reconstruction.wav)</picture> |
| [Play the full original](https://papadopouloskyriakos.github.io/encodaurex/#original) · [Download WAV](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-side-b-original-48k.wav) | [Play the full tape decode](https://papadopouloskyriakos.github.io/encodaurex/#tape) · [Download WAV](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-offline-tape-reconstruction.wav) |

The 29 December Side B read recovered all 1,739 three-layer music segments from a 28:41 programme. The short A/B compares the encoder input with music decoded on the Cubie while the AUREX played. The complete offline reconstruction and a separate clocked replay to the physical headphone device are also available. The [timed Cubie replay WAV](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-clocked-tape-replay-pregain.wav) drained with 15.920 s of software holds and three device underruns. The uninterrupted zero-reserve physical headphone attempt stopped after about 80 s. Both protected END copies on this edition remain unverified.

A later 1× replay of the same saved tape input used memory-mapped ALSA output. The WM8960 drained all 1,739 segments with zero driver underruns and 15.430 s of explicit software holds. [Replay timing and checks](docs/WAGNER-SIDE-B.md#memory-mapped-headphone-replay)

A new 28:52 recording master carries the same programme in 140 stripes. A host decoder recovered every music segment and both protected END copies from two test waveforms. On a waveform timed from the previous tape, it also repaired a deliberately erased group. With the same two-second startup wait, the sample-clock comparison gives 13.29 seconds of holds for the recorded layout and zero for the compact layout. [Compact master and timing comparison](docs/WAGNER-SIDE-B.md#compact-master-qualification)

With a two-second startup wait, the Cubie delivered all 1,739 segments to its clocked software sink at original pitch with **zero inserted hold frames**. First nonzero PCM arrived 11.997 s after the first protected START sample. The synthetic waveform used measured tape timing and one erased group. [Compact Cubie rehearsal](docs/WAGNER-SIDE-B.md#compact-cubie-rehearsal)

The AUREX recording pass used the new 28:52 master. The WM8960 drained all 83,136,000 stereo frames with zero driver XRUNs. [Physical write receipt](docs/WAGNER-SIDE-B.md#compact-edition-physical-write)

[20 s original Ride](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/ride-32-52-original.wav) · [20 s physical live Ride](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/ride-32-52-physical-live.wav) · [Full stereo downloads](https://github.com/papadopouloskyriakos/encodaurex/releases/tag/wagner-side-b-2026-12-29) · [Wagner results and timeline](docs/WAGNER-SIDE-B.md) · [Tracklist and recording credits, including Musopen and Philip Milman](docs/wagner-tracklist.md)

[Side A results and timeline](docs/TDK-FULL-SIDE.md) · [Validation plan](docs/VALIDATION.md) · [Live Tape goals](docs/CHARTER.md#live-tape) · [C++ migration ledger](docs/CPP-PORT.md) · [Brand kit](docs/brand/README.md)

## Related work and credit

Magnus Gille’s **cassette-ai** explores how much digital data an ordinary cassette can carry reliably. Gille recovered Freedoom Episode 1 byte-for-byte from a physical C90 through a deck speaker and a phone microphone. In a separate wired test, his d2x modem recovered the same 150 KB test payload byte-for-byte on each channel through a UCA222 interface. Gille also made *DECODED*, a nine-track album whose sounds come from the modem signal itself. [cassette-ai](https://github.com/Magnus-Gille/cassette-ai) · [Gille’s README at the reviewed revision](https://github.com/Magnus-Gille/cassette-ai/blob/031886b66b6744060a17be4b226ac83731a30e08/README.md) · [Wired test log](https://github.com/Magnus-Gille/cassette-ai/blob/031886b66b6744060a17be4b226ac83731a30e08/STATUS.md) · [Freedoom demo](https://magnus-gille.github.io/cassette-ai/)

EncodAurex aims to be a standalone portable dock that plays an existing stereo performance as the tape turns. Our interleaved S16 modem recovered 5,348,880 ordered user bytes from TDK Side A. On Side B it carried 12 EnCodec codebooks in three successive four-book layers of about 6 kb/s each. The Cubie decoded the stream to headphones during physical playback. The full-side zero-reserve headphone attempt stopped after about 80 seconds. The complete uninterrupted music available above comes from verified tape data decoded offline. [Dock goals](docs/CHARTER.md#live-tape) · [Side A measurements](docs/TDK-FULL-SIDE.md) · [Side B signal path and playback grades](docs/WAGNER-SIDE-B.md#from-programme-to-headphones)

## Current status

**The C++ bench and foreground player are deployed on the Cubie.** On
24 December 2026 the native supervisor passed a fresh 30-minute NPU run and
the live console recovered all 4,097 bytes through the physical stereo cable.
The capture WAV also survived export and reimport unchanged. See the
[release evidence](docs/CPP-PORT.md#cubie-release-evidence). The first complete low-band C60 diagnostic recovered 4,097 bytes from tape later that day.

**Digital audio bring-up resumed on 2026-12-23.** The MIC ULTRA+ arrived
and the owner reported the J3 repair complete. J3 remains unused. The Cubie
registers the ULTRA V3 for playback and capture. The [corrected machine
driver](hardware/cubie-a7z/ultra-v3/README.md) passes unplugged ADC checks.
Both the controller loop and a real headphone-out to line-in cable were tested.
The cable returned all 4,097 known bytes unchanged with no correction. Separate
left and right markers arrived on the correct channels with about 40 dB of
conservative separation at the tested level. No cassette was involved.
The native player can also master a short music clip to two virtual sides,
recover them in either order and play the decoded result in the owner’s browser.
The [control room](docs/NATIVE-BENCH.md#use-the-control-room) adds wiring guides,
stereo measurements and a tab-local journal for comparing trial reports.
See the [native tape bench and first C60 procedure](docs/NATIVE-BENCH.md). The [earlier shutdown
note](docs/HARDWARE-2026-12-20.md) records the original incident.

The deployed 6 kb/s [bounded playback profile](docs/PLAYBACK.md) uses real EnCodec at
6 kbit/s and 48 kHz stereo. A76 cores run the CPU front end and short tails.
VIPLite runs the INT16 DFP13 decoder suffix on the A733 NPU. A temporary
1014 MHz A76 cap, DRAM demand scaling, an independent guard and a bounded
rollback lease support the trial. The NPU player is foreground-only. The
owner-only web bench is a separate loopback service with optional
[LAN access over HTTPS](docs/NATIVE-BENCH.md#lan-access).

| Check | Observed result and limit |
| --- | --- |
| Native C++20 worker, 30-minute clocked sink on the A7Z | 86,514,240 stereo frames matched the archived NPU PCM exactly across 454 cycles. No queue gaps or missed deadlines. Peak 57.970 °C. Rollback and final thermal equilibrium verified. This run did not open the HAT or use tape. |
| Earlier Python reference worker, same nominal reserve | 1802.38 seconds of verified PCM, one 501.715 ms queue gap and two missed deadlines. That audio result remains degraded. |
| Thermal behavior in the earlier reference run | Peak 76.464 °C. Equilibrium qualified temporarily but failed the final check. No permanent cooling solution has been validated. |
| Larger startup reserve | The explicit 1.98-second option with three queue slots passed host tests and an offline replay of the late-block trace. It still needs sustained board validation. The default remains 990 ms with two slots. |
| Real HDMI PCM retry | 80 seconds, zero XRUNs and a verified completed drain. No receiver was attached, so HDMI audibility remains unverified. |
| Restoration after the HDMI retry | The guardian restored the requested settings. The controller timed out on the effective CPU ceiling. A later independent read-only check verified restoration. The original error remains part of the result. |
| MIC ULTRA+ | The mounted ULTRA V3 uses a separate board configuration. The [original overlay candidate](hardware/cubie-a7z/README.md) is not installed. See the [digital playback results](docs/PLAYBACK.md#alsa-evidence-and-limits). |

These are separate software, synthetic-capture and board measurements. They do
not establish continuous cassette capture, listening quality or gapless tape
playback. The Wagner release distributes licensed programme audio. Model weights, vendor runtimes and raw capture files remain outside the release.

| Start here | Guide |
| --- | --- |
| Dependency-free byte transport | [v1 modem](docs/MODEM.md), [timing recovery](docs/TIMING.md), [v2 FEC](docs/TRANSPORT-V2.md) |
| Music through two virtual tape sides | [Virtual player and own-audio commands](docs/VIRTUAL-PLAYER.md), [measured software results](docs/SOFTWARE-RESULTS.md) |
| Optional CPU decoding | [ONNX export, streaming and parity](docs/CPU-INFERENCE.md) |
| Current A733 playback | [Setup, ALSA, safeguards and results](docs/PLAYBACK.md) |
| Hardware bring-up | [MIC ULTRA+ candidate](hardware/cubie-a7z/README.md), [bench sequence](docs/VALIDATION.md) |
| Remaining goals | [Planned Live Tape deliverable](docs/CHARTER.md#live-tape) |

## Try the offline modem

No Radxa, tape deck or sound card is needed for this step. With a native
build, use `encodaurex demo demo.wav` and `encodaurex decode demo.wav recovered.bin`
in a fresh directory. See the [C++ build and diagnostic guide](docs/CPP-PORT.md)
for dependencies and release gates. The independent reference below uses
Python 3.9 or newer with no extra dependencies for the offline modem.

```sh
ea_demo_dir=$(mktemp -d)
python3 -m encodaurex demo "$ea_demo_dir/demo.wav"
python3 -m encodaurex decode "$ea_demo_dir/demo.wav" "$ea_demo_dir/recovered.bin"
python3 -m encodaurex encode "$ea_demo_dir/recovered.bin" "$ea_demo_dir/again.wav"
cmp "$ea_demo_dir/demo.wav" "$ea_demo_dir/again.wav"
python3 -m encodaurex calibrate "$ea_demo_dir/loopback.wav"
python3 -m unittest discover -s tests -v
```

Expect optional model tests to skip unless you select their local assets.
At verified snapshot `e912746`, the dependency-free run passed 134 tests and
skipped 18 optional tests. With the model assets, all 152 passed. Counts can
change with the revision and host capabilities. See
[test setup and scope](docs/VALIDATION.md#software-checks) to enable those checks.

The demo verifies 4,097 deterministic bytes through a real 48 kHz, 16-bit stereo
WAV. `encode` and `decode` also accept your own binary input and a new output
path. Existing outputs are refused. Failed decoding leaves no recovered file.
Keep generated files outside Git. None of the modem commands plays sound.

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

The earlier CPU-only A7Z trials missed deadlines and reached thermal guards.
Pacing avoids catch-up bursts but does not replace adequate cooling. The
current hardware path requires separately prepared, verified NPU assets and
the explicit [playback profile](docs/PLAYBACK.md). It is not enabled by these
offline commands.

## Experiment history

Each guide preserves its own setup, failures and measurement limits. Later
results do not turn an earlier short trial or simulator result into sustained
hardware evidence.

| Milestone | Evidence |
| --- | --- |
| CPU and matched vendor conversion | [CPU controls](docs/CPU-INFERENCE.md), [NPU compiler and replay](docs/NPU-INFERENCE.md) |
| First real NPU playback | [FP16 hardware path](docs/NPU-PLAYBACK.md), which exceeded the 990 ms hop budget |
| Alternate splits and precision | [Stage-2, stage-3 and INT16 experiments](docs/NPU-OPTIMIZATION.md) |
| Idle heat and temporary tuning | [DRAM investigation](docs/THERMAL.md), including the original safety stop |
| Four paths at both codec rates | [Bounded benchmark campaign](docs/BENCHMARK80.md) and a short INT16 NPU trial with the CPU worker pinned to A76 |
| First sustained INT16 attempt | [591.68-second trial](docs/SUSTAINED.md), stopped by the 80 °C guard without reaching equilibrium |
| Lower A76 ceiling | [1083.81-second cap trial](docs/FREQUENCY.md), gapless in that window but without final equilibrium |
| Clocked NPU playback and HDMI drain | [30-minute profile validation](docs/PLAYBACK.md), with the gap and restoration caveats above |
| 28–29 December 2026 · full TDK side | [Physical setup, four receiver grades, rates and next tests](docs/TDK-FULL-SIDE.md) |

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
startup reserve. Earlier tape tests recovered codec files offline. Full-side live music playback and listening acceptance remain open.

## What a ten-second flip costs

The clock starts at the last good frame on side A and stops at the first
usable frame on side B. That includes the leader and the time it takes the
modem to lock on again.

| Quantity | Working budget |
| --- | --- |
| Original design target for the flip example | 2 x 5.79 kbit/s = **11.58 kbit/s** before overhead and losses |
| Music consumed in 10 seconds | 6 kbit/s x 10 s = **60 kbit**, or **7.5 kB** |
| Example recovery rate | At 8 kbit/s of verified music data, the buffer gains **2 kbit/s** |
| Time to build that reserve | 60 kbit / 2 kbit/s = **30 seconds** of steady playback |

This example assumes a constant music rate. Real dropouts, decoder lookahead
and longer flips need extra reserve. The test passes if the player
makes it through the flip with no buffer underrun or audible gap.

## On the bench

| Hardware | Readiness and next check |
| --- | --- |
| [Toshiba AUREX AX-W10C](https://www.aurex.jp/products/ax-w10c/) | Recorded the full Side A through AUX and returned both channels through the wired headphone output. |
| [Radxa Cubie A7Z](https://docs.radxa.com/en/cubie/a7z) with Allwinner A733 and 8 GB RAM | Physical stereo input verified. Concurrent live tape transport and sustained larger-buffer playback remain unverified. |
| [RaspiAudio MIC ULTRA+](https://raspiaudio.com/product/ultra/) | The mounted ULTRA V3 sent and captured the full-side S16 test at 48 kHz. |
| TDK B-60 and other Type I cassettes | Side A of one TDK B-60 returned the complete S16 file. Independent C60 writes and a separate C90 qualification remain open. |

**Start with a cable.** With input monitoring off and levels low, loop the
interface output back to its line input using a 3.5 mm stereo TRS cable.
Send a tone on the left alone, then the right alone, then both. Measure how
much leaks into the silent channel before adding the cassette transport.

Follow the [validation sequence](docs/VALIDATION.md) from that first cable test
through a full tape flip.

## License

EncodAurex's original materials are licensed under the
[GNU General Public License version 3](LICENSE) (SPDX `GPL-3.0-only`).

This license does not apply to third-party software, hardware, linked
dependencies or model weights, which remain subject to their own terms.

The published audio follows the [Mozart and Trepak recording licences](docs/listening/CREDITS.md) and the [Wagner recording credits](docs/wagner-tracklist.md).
