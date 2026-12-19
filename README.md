# EncodAurex

EncodAurex is a DIY digital music storage and playback experiment using Type I
analog compact cassette. This repository starts with documentation only. The
hardware combination and data path still need validation.

## Signal path

Recording compresses music into data, frames it with synchronization, integrity
checks and error recovery, then modulates it onto the left and right audio
channels for recording to tape.

Playback captures stereo audio, demodulates it, verifies and buffers the recovered
compressed data, then decodes it to sound.

## Intended bench hardware

- Toshiba AUREX AX-W10C transport.
- Radxa Cubie A7Z with 8 GB RAM and Allwinner A733.
- RaspiAudio MIC ULTRA+ as a proposed stereo interface.
- 3.5 mm TRS cables.
- RTM C60 and C90 Type I cassettes.

Confirm the exact device identities, driver support, actual independent stereo
line input, recording path and playback before assuming compatibility. Verify
channel behavior in a recording test as well as checking connectors and device
identities.
Start with C60 and validate C90 separately.

## Experimental targets

| Part | Target |
| --- | --- |
| Codec candidate | EnCodec at 6 kbit/s for stereo music |
| Gross modem rate | 2 x 5.79 kbit/s |
| Combined gross rate | 11.58 kbit/s before overhead |

These rates still need to be measured. Framing, integrity checks, error correction
and losses reduce the usable data rate. Runtime, sustained throughput and sound
quality remain to be measured.

## Start here

Read the [project charter](docs/CHARTER.md) for scope and contribution conventions.
Follow the [validation sequence](docs/VALIDATION.md) to check the audio path,
measure recovery from tape and test decoding and buffering across a cassette flip.
