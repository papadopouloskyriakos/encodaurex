# EncodAurex

![EncodAurex. Digital music. Analog tape. Two modem signals beside a Type I C60 cassette.](docs/img/banner.svg)

**Can you flip a cassette in the middle of a guitar solo and hear every note?**

EncodAurex is a DIY experiment in storing digital music on ordinary Type I
cassettes. Imagine reading 40 seconds of music from 30 seconds of tape.
The player could save the extra ten seconds in RAM and keep playing while
you turn the cassette over.

> **Runnable software experiment.** The offline stereo WAV modem can recover
> binary data from PCM alone and track simulated cassette speed variation.
> The music codec, working player, board integration and tape measurements
> are still ahead.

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
It uses CRC-32 for error detection, with no error correction, streaming player
or EnCodec integration. The default decoder requires exact timing and alignment.
`--recover` acquires and tracks timing from the stereo carrier. It has passed
synthetic captures, not real tape. The **2 x 5.79 kbit/s** target below remains a
separate hardware experiment. See the [WAV protocol](docs/MODEM.md) and
[timing recovery tests and limits](docs/TIMING.md).

## Two channels, one stream

A regular deck would play modem tones. Both tape channels carry parts of
one data stream. The decoder reconstructs the stereo music from those bits.

**To record**, the proposed encoder compresses the music, packs the data into
frames with synchronization and error correction, and turns those frames into
two audio signals for the deck's AUX input.

**To play**, the Radxa Cubie A7Z captures both signals, recovers the frames, checks their
integrity and buffers the verified data. The decoder reads from that buffer
while the tape keeps moving.

Our first codec candidate is [EnCodec](https://github.com/facebookresearch/encodec)
at **6 kbit/s** for stereo music. Its 48 kHz stereo model uses future audio
frames, so we'll measure startup delay and listen for glitches where chunks join.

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
