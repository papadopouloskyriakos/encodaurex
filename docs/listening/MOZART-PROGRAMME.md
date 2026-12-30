# Mozart on cassette · Full programme credits

These two lossless FLACs present the complete 28:55.903 stereo programme from EncodAurex edition 1832066059. The Source is the PCM supplied to the encoder. The five-layer file is the offline decode from the recovered cassette tokens. Both files use the sealed programme levels. [Play the full programme](https://papadopouloskyriakos.github.io/encodaurex/#programme)

## Performances and reuse

Wolfgang Amadeus Mozart composed all six works. These digital stereo recordings of Yamaha Disklavier piano performances come from the International Piano-e-Competition and MAESTRO v3.0.0, made available by Google LLC. The recordings and these adaptations are distributed under Creative Commons Attribution–NonCommercial–ShareAlike 4.0 International. [Dataset and terms](https://magenta.tensorflow.org/datasets/maestro) · [Version 3 source archive](https://storage.googleapis.com/magentadata/datasets/maestro/v3.0.0/maestro-v3.0.0.zip) · [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)

The 2008 identification column gives the exact take label in the paired MIDI recording. The 2011 entries use the round and competitor number in the MAESTRO filename. Individual names for those two takes remain unconfirmed. The start times use the assembled 48 kHz programme clock.

| Start | Work | Performance year | Recorded take or competitor | WAV in MAESTRO v3.0.0 |
| --- | --- | ---: | --- | --- |
| 0:00.000 | Sonata in B-flat major, K. 333, I | 2008 | Kociuban04-08.MID | `2008/MIDI-Unprocessed_08_R1_2008_01-05_ORIG_MID--AUDIO_08_R1_2008_wav--2.wav` |
| 5:00.095 | Sonata in C minor, K. 457, I | 2008 | Denisova06-10.MID | `2008/MIDI-Unprocessed_02_R1_2008_01-05_ORIG_MID--AUDIO_02_R1_2008_wav--2.wav` |
| 8:51.735 | Sonata in D major, K. 284, I | 2008 | Tario04-08.mid | `2008/MIDI-Unprocessed_14_R1_2008_01-05_ORIG_MID--AUDIO_14_R1_2008_wav--2.wav` |
| 13:20.230 | Sonata in D major, K. 576, I | 2008 | Ko13-16.MID | `2008/MIDI-Unprocessed_07_R3_2008_01-05_ORIG_MID--AUDIO_07_R3_2008_wav--1.wav` |
| 17:17.482 | Rondo in A minor, K. 511 | 2011 | Competitor 05, round 1 | `2011/MIDI-Unprocessed_05_R1_2011_MID--AUDIO_R1-D2_12_Track12_wav.wav` |
| 25:40.232 | Sonata in D major, K. 311, I | 2011 | Competitor 07, round 1 | `2011/MIDI-Unprocessed_07_R1_2011_MID--AUDIO_R1-D3_04_Track04_wav.wav` |

EncodAurex resampled the six complete performances to 48 kHz, applied a common −3 dB gain and a 10 ms raised-cosine fade at each recording edge, then joined them in the listed order. The five-layer version adds lossy stereo encoding at a nominal 30 kb/s and offline decoding of all 20 recovered codebooks. Each download contains its recording credits and licence in its FLAC tags.

Curtis Hawthorne, Andriy Stasyuk, Adam Roberts, Ian Simon, Cheng-Zhi Anna Huang, Sander Dieleman, Erich Elsen, Jesse Engel and Douglas Eck. *Enabling Factorized Piano Music Modeling and Generation with the MAESTRO Dataset*. ICLR 2019. [Paper](https://openreview.net/forum?id=r1lYRjC9F7)

## File checks

Each FLAC decodes to exactly 83,323,353 stereo frames, signed 16-bit PCM at 48 kHz. The PCM digests cover interleaved little-endian samples and exclude container headers.

| File | Bytes | FLAC SHA-256 | PCM SHA-256 |
| --- | ---: | --- | --- |
| [mozart-side-a-five-layer.flac](https://github.com/papadopouloskyriakos/encodaurex/releases/download/mozart-side-a-1832066059/mozart-side-a-five-layer.flac) | 80,396,461 | `02bd533688865c4b8ee063a04621c9e6796d3f5c2eba0e546bddb58eb238635d` | `699643cd2a6dbf391d0e42f052efbacafd2a1a49515d445f04e3cb6d1b88ca23` |
| [mozart-side-a-source.flac](https://github.com/papadopouloskyriakos/encodaurex/releases/download/mozart-side-a-1832066059/mozart-side-a-source.flac) | 97,064,257 | `fed6c4c7c2fdad05403610d8ee963c8406539283e5414733ed38a214141a102c` | `0859d18bfb631bfe1e99493ab627032a240102c8ce8bd82141057f1681edae32` |
