# Measured software results

These are virtual-cassette observations and early codec controls. They do not establish cassette
performance, MIC ULTRA+ compatibility, live playout or sustained board capacity.
The original v1 format and its 34 regressions remain intact. The optional v2
format is described in the [transport note](TRANSPORT-V2.md). Reproduction and
artifact names are in the [virtual-player guide](VIRTUAL-PLAYER.md).

The virtual-cassette milestone passed 51 standard-library tests. The additional real
EnCodec parity test passed separately with the isolated neural environment.
That revision discovers 52 tests and skips that optional test unless a local
checkpoint is explicitly selected. The documented v2 quickstarts and external
audio record/replay commands were exercised with generated files. Relative
documentation links, whitespace, Python 3.9 grammar and a scoped private-material
scan also passed. Python 3.9 itself was not installed or executed for this work.

The later [CPU inference measurements](CPU-INFERENCE.md) cover bounded ONNX
decoding, waveform parity, paced output and guarded A7Z trials. They supersede
no earlier result. The subsequent [bounded hybrid playback profile](PLAYBACK.md)
records longer board trials, their timing gaps and thermal limits separately.

## Packet loss and resynchronization

A local deterministic 16,384-byte payload was transmitted as stereo PCM. Each
burst began at 1.2 seconds and muted both channels. All nonzero intervals hit
the capture. Both uncoded and FEC captures decoded exactly without damage.

| Mute length | Effective frames per channel | Uncoded v2 | Interleaved FEC v2 |
| --- | --- | --- | --- |
| 10 ms | 480 | Reject | Exact, one repaired block |
| 50 ms | 2,400 | Reject | Exact, two repaired blocks |
| 100 ms | 4,800 | Reject | Exact, two repaired blocks |
| 250 ms | 12,000 | Reject | Exact, two repaired blocks |
| 500 ms | 24,000 | Reject | Exact, two repaired blocks |
| 1,000 ms | 48,000 | Reject | Exact, two repaired blocks |
| 1,500 ms | 72,000 | Reject | Reject |
| 2,000 ms | 96,000 | Reject | Reject |
| 2,500 ms | 120,000 | Reject | Reject |

The clean uncoded payload rate was 8.311697 kbit/s. FEC payload rate was
6.685329 kbit/s including all framing, guards and parity. Bursts at other
positions have different limits. Two erased data shards in the same group
cannot be repaired even if only a few milliseconds in each shard were damaged.
Missing parity alone is harmless when every data shard verifies.

A separate 16,385-byte mixed capture used -1% speed, 0.35% wow, 0.12% flutter,
phases 31 and 127 degrees, 101 ms lead, gains 0.46 and 0.64, leakage 0.02 and
Gaussian sigma 45. All 10, 50, 100, 250 and 500 ms stereo mutes at 1.25 seconds
recovered exact bytes. One or two blocks required repair. Its net rate was
6.001104 kbit/s. The small partial final group costs substantial overhead.
This is not a lower or upper guaranteed operating rate.

The receiver also passes whole-packet PCM deletion, damaged headers, loss of one
start copy and reconstruction of a short final group. It rejects missing ends,
two missing starts, wrong channel identity, duplicated or reordered valid
packets, corrupted reconstructed data and damage beyond parity capacity.

## Real host codec checks

The local CPU stack used Python 3.11.2 and the versions pinned in the guide.
The official 48 kHz stereo checkpoint was verified before use. EnCodec's own
serializer produced the ECDC bytes. An independently implemented bounded layout
and bit reader produced samples exactly equal to the official decompressor.
No language model or entropy coding was used.

| Six-second source | Nominal 3 kbit/s | Nominal 6 kbit/s |
| --- | --- | --- |
| Serialized bytes | 2,368 | 4,640 |
| Actual serialized rate | 3.157333 kbit/s | 6.186667 kbit/s |
| Segments | 7 | 7 |
| Encode wall time | 3.173800 s | 0.761781 s |
| Decode wall time | 0.957524 s | 0.738605 s |
| Audio seconds per decode second | 6.266164 | 8.123418 |
| Process peak RSS | 521,140 KiB | 523,136 KiB |
| Samplewise SNR | 11.731894 dB | 15.297661 dB |
| Clipped output samples | 0 | 0 |

Model/import setup took 2.401860 seconds in that process. The first encode call
also paid lazy runtime costs, so the two encode times are not a fair ranking of
rate efficiency. RSS is a process high-water mark, not isolated model storage.

The original deterministic source is harmonics, chord tones and short percussive
tones with different stereo phases. The six-second source peaked at 11,119 PCM
counts. The decoded peaks were 0.408400 and 0.415068 full scale. SNR and cosine
similarity are unaligned samplewise comparisons without delay fitting. They are
objective error descriptions, not perceptual ratings. Review WAVs are retained
outside Git for listening by the user. No listening evaluation was performed.

## Eighty-second virtual cassettes

Each demo used the same original music generator, the documented defects and
two independent PCM receivers. The source tape WAVs and temporary payloads were
removed before recovery. Both recovered ECDC containers matched their original
bytes. Both reconstructed music WAVs matched the clean codec WAV byte for byte.
Three data blocks were repaired across each pair of sides.

| Quantity | Nominal 3 kbit/s | Nominal 6 kbit/s |
| --- | --- | --- |
| Music samples per channel | 3,840,000 | 3,840,000 |
| Serialized container bytes | 30,692 | 60,992 |
| Actual serialized rate | 3.069200 kbit/s | 6.099200 kbit/s |
| A capture duration | 19.785646 s | 37.116917 s |
| B capture duration | 19.648917 s | 36.859187 s |
| Verified container transport rate | 6.226416 kbit/s | 6.595860 kbit/s |
| PCM receiver wall time, both sides | 1.304574 s | 2.288397 s |
| Full reconstructed codec decode | 10.655694 s | 11.059810 s |
| B first valid packet after capture start | 0.237624 s | 0.237625 s |
| B first verified data after capture start | 3.244311 s | 3.244311 s |
| B first in-order playable bytes | 8.981434 s | 8.981434 s |
| Last good A to playable B bytes, with 10 s flip | 18.993500 s | 18.993469 s |

Verified transport rate divides container bits by both complete capture
durations, including leads, parity and all wrappers. It excludes the separate
time spent turning the cassette. Gross carrier rate remains 9.6 kbit/s. The
11.58 kbit/s tape target and nominal codec bitrates are different quantities.

The timing model uses actual block availability including parity repair latency,
real measured segment decode times, one decoder, a 65,536-byte encoded reservoir
and a finite 30-second decoded queue. Decode time is not assumed to be zero.
Model setup and import availability are separate from steady decode work.

| Modeled profile | 3 kbit/s startup | 3 kbit/s minimum at interruption | 6 kbit/s startup | 6 kbit/s minimum at interruption |
| --- | --- | --- | --- | --- |
| 18 s reserve, 10 s flip | 11.527059 s | 12.359979 s | 17.476704 s | 0.978353 s |
| 24 s reserve, same 10 s flip | 13.162787 s | 13.995707 s | 24.586609 s | 8.088259 s |

All four profiles start playback more than five seconds before A ends and stay
gapless through B's delayed in-order recovery. The encoded queue peaked at
8,134 bytes. With the 18-second reserve, decoded peaks were 29.889242 and
21.694517 seconds. The 24-second profile was evaluated from the same saved
arrival traces and segment times, with no new audio or board run.

Changing only the flip from 10 to 40 seconds with the same 18-second reserve
caused gaps of 17.764820 and 29.148726 seconds. A separate one-second reserve
and 30-second flip control caused gaps of 9.983776 and 27.327974 seconds.
The minimum reserve here covers the interval through B's required in-order
bytes. It does not confuse the normal final queue drain with a flip failure.

These are retrospective playback models after complete capture verification.
The host generated the playable output offline. Concurrent live modem and
neural scheduling, sustained thermal behavior and an audio sink are not proven.

## A7Z guarded trials

The A7Z used its existing Python 3.13.5 and kernel 6.6.98-8-aw2511. Optional
packages were confined to a private temporary environment. No system packages,
audio devices, boot configuration or CPU policy were changed. The ARM CPU
PyTorch wheels were available for the installed Python. The model was the same
verified official checkpoint as on the host.

An initial uninterrupted cold process was terminated by the 70°C guard at
70.682°C after 13.101979 seconds. It yielded no valid decode measurement.
A subsequent single worker used 100 ms preparation slices with 400 ms pauses
and extra thermal waits. Preparation took 64.031519 wall seconds and 12.590885
CPU seconds, peaking at 64.914°C. This pacing was confined to initialization.

| Uninterrupted one-second decode | 3 kbit/s first inference | 6 kbit/s subsequent inference |
| --- | --- | --- |
| Container bytes | 454 | 834 |
| Decode wall time | 7.608584 s | 1.766217 s |
| Audio seconds per wall second | 0.131430 | 0.566182 |
| Peak RSS | 434,692 KiB | 436,972 KiB |
| Starting temperature | 60.946°C | 60.946°C |
| Peak temperature | 69.148°C | 68.617°C |
| Final temperature | 67.909°C | 65.254°C |

The worker cooled for 21.599150 seconds between trials. Both outputs had exactly
48,000 stereo PCM frames with no clipping. Each differed from its host reference
by at most one PCM count, consistent with numerical differences across CPUs.
No sample-for-sample identity across architectures is claimed.

A one-second input has a second short segment because the stride is 0.99 seconds.
The first trial also includes first-inference costs. These short trials do not
rank codec-rate efficiency or prove steady real-time performance. A final warm
comparison was skipped before loading at a 64.48°C preflight temperature rather
than repeating a load with limited thermal margin. All successful results and
the earlier thermal stop remain part of the evidence. The target staging was
removed after collecting the results.

Cooling confirmation and a fair sustained runtime budget remain prerequisites
for a real player. More threads or a different runtime would need separate
measurements. The current one-thread evidence does not establish a real-time
gate on the A7Z.

## Reported independent receiver checks

An independent reviewer tested the first source snapshot, whose sorted source
archive SHA-256 was
`e4e4145f4eca2d149e9b926069385c879555911585639da692110753395e8de3`.
The reported blind suite had six exact recoveries and four expected failures.
Two further PCM-only synthetic sides used independent cubic resampling,
integrated speed terms, unequal gain, leakage, noise and random mute placement.

| Reported capture | Exact payload | Net verified rate | Missing packets | Repaired blocks |
| --- | --- | --- | --- | --- |
| 1,800 s | 1,531,904 bytes | 6.808462 kbit/s | 52 | 44 |
| 2,700 s | 2,293,760 bytes | 6.796326 kbit/s | 75 | 59 |

The 2,700-second report had -0.51708656% offset and 64 dropouts totaling 11.33
seconds. The 1,800-second report had -0.32825% mean offset and 43 dropouts.
Both used 10 through 500 ms L/R/stereo mutes, channel scales 0.525/0.695,
leakage 0.019/0.026 and Gaussian sigma 68 even during losses. Lead and tail were
6,374 and 2,363 frames. The review environment was Python 3.12.16.

These are separately reported external checks, not local reruns, music codec
benchmarks, A7Z tests or physical tape evidence. The independent timing model
also reportedly matched both virtual demos and controls within one microsecond.

[Project overview](../README.md) / [Virtual player](VIRTUAL-PLAYER.md)
