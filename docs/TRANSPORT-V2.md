# Reacquisition and erasure correction

Version 1 remains the default and rejects damaged packets. Select `--format v2`
on both encoding and decoding to use the incompatible software transport here.
It requires no neural packages. Both stereo channels are still required.

```sh
ea_v2_dir=$(mktemp -d)
python3 -m encodaurex demo "$ea_v2_dir/v1.wav"
python3 -m encodaurex decode "$ea_v2_dir/v1.wav" "$ea_v2_dir/input.bin"
python3 -m encodaurex encode --format v2 "$ea_v2_dir/input.bin" "$ea_v2_dir/tape.wav"
python3 -m encodaurex simulate "$ea_v2_dir/tape.wav" "$ea_v2_dir/moved.wav" \
  --offset -1 --wow 0.35 --flutter 0.12 --lead 0.101
python3 -m encodaurex impair "$ea_v2_dir/moved.wav" "$ea_v2_dir/capture.wav" \
  --drop both,1.25,0.1,0 --gain-left 0.46 --gain-right 0.64 \
  --noise 45 --leakage 0.02 --seed 91
python3 -m encodaurex decode --format v2 "$ea_v2_dir/capture.wav" "$ea_v2_dir/result.bin" \
  --report "$ea_v2_dir/result.json"
cmp "$ea_v2_dir/input.bin" "$ea_v2_dir/result.bin"
```

## Signal and acquisition

The carrier, differential mapping, amplitude and stereo PCM match the
[v1 reference](MODEM.md). The carrier carries 9.6 kbit/s gross. Each v2 packet
adds 576 silent frames, 64 constant-phase training symbols and one reference
symbol. Training lasts 26.667 ms. The nominal symbol is 20 samples at 48 kHz.

The receiver scans actual PCM for at least 160 quiet frames and a sustained
two-channel carrier onset. Quiet means RMS at most 512 PCM counts on each
channel over 20 frames. It runs the existing carrier timing loop through
training and then reads the packet. A bad candidate is discarded and scanning
continues. The receiver has no source length, speed, dropout list or sidecar.
The training is part of every recording, not a simulator hint.

Acquisition depends on the quiet guards remaining distinguishable from hiss.
This is not arbitrary waveform synchronization. Modest gains and noise were
tested. Continuous interference, severe clipping and real tape are unverified.

## Wire layout

All integer fields below are big endian. Each channel begins with eight sync
bytes `e25ca719f0348bd6`, followed by a 22-byte `>BBBB8sIHI` header.

| Field | Bytes | Meaning |
| --- | --- | --- |
| Version | 1 | 2 |
| Channel | 1 | Left 0, right 1 |
| Kind | 1 | Start 0, data 1, parity 2, end 3 |
| Slot | 1 | Data 0 through 3, parity 4 |
| Stream | 8 | First eight bytes of complete payload SHA-256 |
| Group | 4 | Group index |
| Body length | 2 | Combined stereo body length |
| Sequence | 4 | Physical packet index |

The header has its own CRC-32. Even body bytes go left and odd bytes go right.
An odd body adds one zero pad on the right. Each channel finishes with CRC-32
over its header and padded half-body. The decoder checks both channel identities,
matching headers, bounds, CRCs, padding and the physical schedule.

A start or end body is `>Q32sB`, containing total payload bytes, full SHA-256 and
the FEC flag. Two identical start packets precede the data. Either start may be
lost. The single matching end packet is mandatory. A missing end, duplicate,
mixed stream or out-of-order verified packet fails closed. Integrity checks
detect accidental damage and do not authenticate a sender.

Each data shard contains up to 1,024 payload bytes padded with zero to 1,024,
then CRC-32 over `>IH` block index and actual length followed by actual data.
The parity shard XORs the complete 1,028-byte sealed data shards in its group.
One missing data shard can be reconstructed per group. Its independent CRC,
index, length and padding must then pass. Parity is checked whenever available,
including when no repair was needed. Complete payload length and SHA-256 must
pass before the output is published.

Two groups are interleaved as A0, B0, A1, B1, A2, B2, A3, B3, AP, BP.
The final pair omits absent groups and absent data slots. Short groups still
have one parity shard. `encode --format v2 --no-fec` supplies an uncoded control.
The receiver derives the schedule and lengths from the checked manifest.

## Limits and arrival timing

Encoding and decoding accept at most 16 MiB. PCM is read through a bounded
4,096-frame window. FEC holds two groups at a time. Packet and arrival metadata
are bounded by the payload limit. Files are published without overwriting an
existing path. Failure leaves no recovered payload. End validation permits at
most 250 ms of quiet trailing PCM and rejects a cut final symbol.

`scan capture.wav` reports CRC-valid packet positions but never claims full
payload recovery. A decode JSON report records every verified data block's
offset, size and availability time. Reconstructed blocks become available only
after the other required shards arrive. Records are in payload order, not time
order. These timings are retrospective evidence after complete capture checks.
They are suitable for an offline playback model, not an implemented live stream.

## Defects and controls

`impair` applies deterministic gain, symmetric crosstalk, Gaussian hiss and
repeatable dropout intervals to real PCM. A dropout is
`channel,start_seconds,duration_seconds,gain`, where gain is in `[0,1)`.
Channels are `left`, `right` or `both`. Overlapping gains multiply. Hiss is added
after attenuation, so muted intervals can retain noise. Gain and crosstalk are
applied before dropouts. Saturation is counted. No sound is played.

Starts and durations are bounded at one day. Zero-frame rounded intervals and
intervals wholly outside the capture are rejected. The result reports requested
frames, the effective union, overlap and portions beyond the capture for each
channel. `simulate` changes speed first when combined with `impair`, so dropout
times refer to playback time in the final capture.

The regression suite covers independent CLI decoding, empty and partial groups,
missing PCM packets, damaged headers, partial-channel failures, reconstructed
CRC checks, parity disagreement, loss beyond parity capacity, required endpoints,
swapped channels, truncation, tails and overwrite protection. Mixed captures
include offset, wow, flutter, lead, unequal gains, leakage and hiss. Burst survival
depends on alignment and group membership, not just milliseconds. Two losses
in one group remain unrecoverable even if a longer burst elsewhere passes.

[Virtual player and measurements](VIRTUAL-PLAYER.md) / [Project overview](../README.md)
