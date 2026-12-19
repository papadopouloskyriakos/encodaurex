# Stereo WAV reference experiment

This note describes the unchanged v1 format. The incompatible opt-in
[v2 transport](TRANSPORT-V2.md) adds packet reacquisition and erasure correction.

This is a file-to-PCM-to-file modem, not a music codec or tape player. It runs
offline on Python 3.9+ using only the standard library. The Radxa and audio
hardware are needed later to measure the physical path and real-time capacity.
The [project overview](../README.md) has runnable commands. The
[bench plan](VALIDATION.md) still governs hardware validation.

## Signal

| Parameter | Value |
| --- | --- |
| Container | RIFF WAVE, uncompressed PCM, little-endian samples |
| Sample format | 48,000 frames/s, signed 16-bit, two channels |
| Modulation | Differential QPSK on each channel |
| Symbol rate | 2,400 symbols/s per channel, 20 samples/symbol |
| Carrier | 4,800 Hz, exactly two cycles/symbol |
| Peak amplitude | 8,192 sample units, about 12 dB below full scale |
| Gross rate | 2 x 2,400 x 2 = 9,600 bit/s |
| Input limit | 16 MiB of binary payload |

Each packet starts with one reference symbol at phase zero. Bytes are sent
most significant dibit first. Dibits `00`, `01`, `10`, `11` change the phase by
0, +90, -90, +180 degrees respectively. Phase is accumulated modulo 360 degrees.
For each symbol, sample `n` from 0 through 19 follows this formula.

```text
round(8192 * cos(2 * pi * 4800 * n / 48000 + phase))
```

The two channels transmit their packets simultaneously. The fixed decoder correlates
20 samples against cosine and negative sine, then picks the nearest quadrant
of the phase change from the previous symbol. Carrier amplitude below 64 sample
units is rejected. There is no pulse shaping, filtering or adaptive equalizer.
The default decoder still requires exact timing. The optional
[timing recovery path](TIMING.md) shares the same version 1 packet parser.

## Framing, version 1

After the reference symbol, each channel carries these bytes.

| Field | Bytes | Meaning |
| --- | --- | --- |
| Preamble | 8 | Hex `d3 91 c5 a7 6e 28 b0 4f` |
| Version | 1 | `1` |
| Channel | 1 | `0` for left, `1` for right |
| Kind | 1 | `0` for data, `1` for end |
| Sequence | 4 | Unsigned big-endian, starting at zero |
| Length | 2 | Unsigned big-endian, combined payload bytes in a data block |
| Body | Variable | Channel data or end record |
| CRC-32 | 4 | Unsigned big-endian, over the nine-byte header and body |

CRC-32 uses `zlib.crc32`, with initial API value zero and its standard result.
The preamble is checked separately. CRC detects accidental damage. It is not
authentication and cannot guarantee detection of every possible error.

Data blocks contain 1,024 bytes except the final data block, which may be
shorter. Left carries bytes 0, 2, 4 and so on. Right carries bytes 1, 3, 5 and
so on. For an odd block length, right adds one zero padding byte. Each channel
therefore has `ceil(length / 2)` body bytes. The decoder verifies both CRCs and
channel identities before joining the data. Lengths outside 1 through 1,024
are rejected before reading a data body. Headers on the two channels must agree
on kind, sequence and length. No data block may follow a short data block.

A mandatory end packet follows all data packets, with the next sequence number
and length zero. Its body on both channels is an eight-byte unsigned big-endian
total payload length followed by a four-byte unsigned big-endian CRC-32 of the
entire reconstructed payload. An empty file has only this end packet, sequence
zero, total zero and payload CRC zero. Both end records must agree with the
decoded bytes. EOF before the end packet, unexpected PCM after it, packet gaps,
repeats, channel swaps and duplicate channels are rejected. This also detects
the loss of complete final packets even if the WAV header has been repaired.

The encoder adds no guard intervals, leading silence or trailing silence.
The WAV container size must match the file. The fixed decoder requires whole,
aligned symbols. Recovery allows the bounded lead and tail described in the
timing note. Every decoding decision comes from PCM. There is no filename convention,
embedded original, sidecar or dependency on the encoder process.

## Rate and file safety

A data block of `N` combined bytes takes this many audio frames.

```text
20 * (1 + 4 * (8 + 9 + ceil(N / 2) + 4)) audio frames
```

The end packet takes 2,660 audio frames. Compute net verified payload rate from
the total audio duration.

```text
8 * recovered_bytes / (total_audio_frames / 48000) / 1000 kbit/s
```

All reference symbols, preambles, headers, padding, CRCs and the end packet count
toward duration. With recovery, the capture's speed change, lead and tail also
count toward duration. The RIFF header is not audio. Empty input reports zero payload
rate. Encoding reports the encoded payload rate. Decoding checks CRCs, and the
demo additionally compares exact bytes. Processing wall time is a separate host
measurement, not the audio duration or a prediction for the Radxa.

Encoding and decoding use bounded blocks. Decoding also enforces the 16 MiB
limit before reading a body that would exceed it. Output is written to a
temporary file in the destination directory and published only after success,
using an atomic hard link that cannot replace another file. This requires a
filesystem supporting hard links. Existing paths, including symlinks, are
refused. Handled errors remove the temporary file. Abrupt process termination
can leave a hidden temporary file, but cannot publish a partially decoded file.

## Calibration and tests

`calibrate` writes three one-second segments. These are left-only 1,000 Hz,
right-only 1,500 Hz, then both. Peak amplitude is 8,192 with 10 ms linear fades at each
segment's ends. Inactive channels are exactly zero. It never opens a sound
device. This file is preparation for the first physical loopback in the bench
plan, not evidence that the hardware supports stereo capture.

Run the suite from the repository root.

```sh
python3 -m unittest discover -s tests -v
```

Tests use temporary files and cover empty and odd inputs, all byte values,
packet boundaries, multiple blocks, independent-process decoding, deterministic
WAV output, malformed containers and headers, truncation, missing final packets,
channel faults, packet and whole-payload CRCs, output races, overwrite refusal
and calibration routing. A reproducible impairment test halves the PCM gain
and adds uniform integer noise from -200 to +200 using seed 7331. It must still
recover all 8,193 bytes exactly. This is one software test at unchanged timing.

The original 18 tests remain the fixed-decoder control. Additional tests cover
automatic timing recovery and an independent speed-varied capture. See the
[timing note](TIMING.md) for reproducible settings and measured results.

This v1 transport has no FEC or dropout repair. The later opt-in
[v2 format](TRANSPORT-V2.md) adds both packet reacquisition and error correction,
and the [virtual player](VIRTUAL-PLAYER.md) integrates EnCodec. Separate
[A733 playback measurements](PLAYBACK.md) do not validate physical cassette
capture or channel behavior. The original 2 x 5.79 kbit/s tape target remains
unmeasured.
