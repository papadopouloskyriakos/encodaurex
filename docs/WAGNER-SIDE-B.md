# Four Wagner recordings on cassette

On 29 December 2026, one TDK B-60 Side B carried **28:41.007 of music and track gaps** in a 29:20 stereo modem master, edition `1157797849`. Two saved physical reads independently yielded the sealed transport content. A listener heard the Cubie decode music while the deck played. The player failed to sustain wired output through the whole side. Two unattended replays of the saved tape signal delivered the full programme through the physical headphone device. The first logged three driver underruns. A later memory-mapped replay logged zero. Both recordings retain the time spent waiting for new music.

Listen to the complete, time-aligned pair using the native stereo players. [Full original](https://papadopouloskyriakos.github.io/encodaurex/#original) · [Continuous decode of verified tape data](https://papadopouloskyriakos.github.io/encodaurex/#tape)

## Listen to the same twenty seconds

Compare the brass entrance in Philip Milman’s *Ride of the Valkyries*. Both WAVs begin at programme frame **47,172,833**, 32 seconds into the track, and contain 960,000 stereo frames at 48 kHz. The live excerpt came from the earlier physical AUREX playback before the deliberate mid-side stop. Both downloads use programme level, before the quarter-amplitude headphone setting. Keep the player volume the same when switching. [Original](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/ride-32-52-original.wav) · [Physical tape live](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/ride-32-52-physical-live.wav) · [Recording credits](wagner-tracklist.md)

| Full or partial WAV | What you hear |
| --- | --- |
| [Original programme](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-side-b-original-48k.wav) | Exact lossless PCM input to the encoder. Four complete selections with three one-second gaps. |
| [Full offline tape reconstruction](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-offline-tape-reconstruction.wav) | The tape yielded every token and scale. Host decoding reproduced the host **codec** reference WAV byte for byte. Use this and the original for a sample-aligned codec comparison. |
| [Full clocked tape replay, pre-gain](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-clocked-tape-replay-pregain.wav) | The archived ADC signal fed the receiver at 1×. Cubie CPU FP32 supplied a real HAT. This file retains all programme samples accepted for output and 22 software holds. A tee cannot measure the sound lost at a device underrun. |
| [Interrupted physical live playback](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-physical-live-interrupted.wav) | Genuine live pre-gain output. 1,158.300 seconds of programme plus accepted silence. Music ceased during the deliberate stop and restart experiment. The 20-second live excerpt above comes from this pass. |
| [Physical zero-reserve failure](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-side-b-2026-12-29/wagner-physical-live-partial-80s.wav) | A separate, uninterrupted physical playback produced only **79.670 s** of pre-gain output, including 0.420 s of holds. The ADC continued after the headphone worker failed. |

All downloads are stereo PCM16. The original and offline WAVs each contain 82,608,335 frames. The full replay contains 83,372,495 frames. The receipt gives the start and end of every replay hold, the programme position held and the resulting per-track offsets. The digital listening feed was rounded to PCM16 at ×0.25 (−12.04 dB) and then sent to ALSA. The WAVs above precede that gain. Physical headphone-level changes occurred downstream. [Measurements and file hashes](results/wagner-side-b.json) · [All release assets and checksums](https://github.com/papadopouloskyriakos/encodaurex/releases/tag/wagner-side-b-2026-12-29)

## From programme to headphones

The Radxa Cubie A7Z used a RaspiAudio MIC ULTRA+ (ULTRA V3, WM8960). During recording its headphone output fed the Toshiba AUREX AX-W10C AUX input. During playback the deck’s headphone output fed the HAT’s stereo line input. For wired listening the HAT drove the headphones with input monitoring disabled. Revised interleaved S16 uses both tape tracks with 16-QAM at the tested −6 dB relative drive and **−20 dBFS group RMS**. The master has 84,480,000 stereo frames, a 12 s silent leader, 2 s of calibration chirps, 868 two-second groups and a 10 s tail.

The encoder ran the official 48 kHz stereo EnCodec model at its supported 24 kb/s setting once. The custom stream retained codebooks 1–12. The required first four books and two four-book enhancements give independently decodable **6, 12 and 18 kb/s nominal audio prefixes**. Each 368-byte source row has an 18-byte header with layer, absolute ordinal, first step, count and segment scale fields. Up to 70 steps carry four 10-bit indices each, packed least-significant-bit first. The decoder retains the final partial segment and the model’s 1 s windows with 10 ms overlap. Programme positions advance by 47,520 frames for full segments.

Row checks, soft inner decoding and the 17-of-20 outer code protect each S16 group. The music layout distributes checked rows over five data groups followed by a cross-group XOR parity group with a digest directory. The receiver checks edition, identity, length, ordinal and scale before releasing music. On the Cubie, FP32 ONNX Runtime CPU inference on the two Cortex-A76 cores (6 and 7), followed by ordered overlap-add, produces stereo PCM. The 18 kb/s audio payload rate and Side A’s measured 23.43757 kb/s net user-data rate count different things. [Side A benchmark](TDK-FULL-SIDE.md) · [Experimental file-only layer packer](../tools/layered-music/prepare_payload.py)

## Bench timeline and physical grades

| Date (local, 2026) | Result |
| --- | --- |
| 28–29 December | TDK Side A yielded 5,348,880 ordered bytes in 855/855 payload groups at 23.43757 kb/s over the operator interval. The preset correction-margin gate failed. |
| 29 December, 40 s pilot | Two protected START and END copies checked. On a live physical read, stereo equalization recovered 18 checked rows in group 15 and parity supplied the missing source rows. The Cubie delivered 40.000 s of three-layer FP32 audio to a clocked software sink with no missed deadline, gap or underrun. The HAT output stayed closed. |
| 29 December, full Side B | During the deliberate stop and restart the receiver reacquired group 591. The player exhausted its buffer and did not resume audible music. Offline reconstruction recovered data groups 590 and 620 using stripe parity. |
| 29 December, physical zero-reserve playback | Both STARTs checked. A write timeout after six output XRUNs stopped the headphone worker. The ADC captured 92,508,176 stereo frames with zero capture XRUNs. The independent grade used parity at G481 to recover G477. |
| 29 December, 1× saved-input replay | The repaired player received those archived ADC samples in real time on the Cubie. It released all 1,739 segments and drained the physical WM8960 with 15.920 s of marked holds and three unforced driver XRUNs. |

Both full-side physical reads recovered **5,405,184 ordered transport bytes**, including layout padding and parity, all **11,178 music rows** and **1,739 segments**. The independently sealed transport SHA-256 is `b5f320d56e7fd5ebd0ae8200c07d01badd6555169373fccda8b55b4aadec2511`. On the uninterrupted read the last music group (864) and final parity (865) each checked 20/20. Neither protected END (866 or 867) verified. On finalized audio the first END slot had training candidates but zero checked rows, and the second yielded no candidate. The capture continued 20.428 s after final parity. Across both reads and channels, 10 ms band-power measurements in 1.5–7.2 kHz fell below −60 dBFS for at least 250 ms beginning approximately 1.64 s after G865 ended. This localizes the loss within the first expected END slot. Its physical cause is unknown.

## What zero reserve changed

Removing the 50-segment (49.5 s) startup gate and elective PCM lead still leaves acquisition, row checks, one decodable segment with scales, inference, overlap-add and the ALSA driver. All times in this table start at the **first protected START sample**. Comparing a relay timestamp with these intervals would mix the tape lead into the receiver timing.

| Input and output | START to first nonzero ALSA acceptance | Other measured timing |
| --- | ---: | --- |
| Physical read, 50-segment gate | 73.586 s | 60 verified segments available at release, 1.98 s PCM lead. |
| Physical read, zero deliberate prefill | 22.946 s | PLAYING relay to START 67.267 s, relay to first accepted nonzero 90.213 s. On the saved samples the identifiable chirp starts about 2.01 s before START. The physical button and first audible sound were uninstrumented. |
| Archived ADC, cold guarded player | 27.007 s | 17.108 s elapsed from G2 verification to first segment assembly. This run later stopped on a guard sampling gap. |
| Archived ADC, prewarmed, bounded real-HAT test | 15.521 s | Arming to warm model 13.707 s, readiness 14.138 s. G2 to assembly 0.013 s. ALSA reported 272 consumed frames at 15.527 s. All 60 segments drained, zero holds and zero XRUNs. |
| Archived ADC, bounded real-HAT repeat with admission tickets in memory | **10.801 s** | Arming to warm model 23.696 s, supervisor ready at 24.713 s. G2 to segment assembly 16 ms. Hardware advanced at 10.808 s. All 60 segments drained with zero holds or XRUNs. |
| Archived ADC, prewarmed, complete real-HAT run | **10.976 s** | G2 to assembly 0.020 s. First positive device progress at 10.982 s. |

On the physical zero-reserve read, the first identifiable recorded sound was a calibration chirp. It arrived 65.257 s after the PLAYING relay. A sustained rise in stereo noise preceded that chirp by 80.38 s. The master starts with 12 s of digital silence followed by 2 s of chirps. The independent write-side clock puts the first hardware output about 4.35 s after the ROLLING relay. The noise rise is only a proxy for transport motion. Neither relay fixes the instant the operator pressed the button. Cueing near the recorded chirp could shorten this edition’s wait before START. Prewarming addresses the separately measured wait after START.

The warm-up used a dummy input while acquisition armed. The player required a checked edition and real first segment before output. The full run used a 1,024-frame period (21.33 ms), an 8,192-frame hardware ring (170.67 ms) and a 480-frame start threshold (10 ms). It accepted 82,608,335 programme frames and 764,160 explicit zero frames. The latter retain pitch and mark waits for releasable music. Three separate driver XRUNs mean hardware continuity failed. An independent comparison removed only the marked holds and found **83.50 dB SNR** against upstream FP32, a peak difference of 15 PCM counts, and 544 of 165,216,670 sample values outside the preset four-count tolerance. Those values came from two *Evening Star* segments. The tolerance grade remains failed. Repeating inference on the same tokens and FP32 graph on an x86 CPU gave interior peak differences of 8 and 6 counts against upstream in segments 726 and 825. The Cubie peaks there were 15 and 5. Four neighboring segments stayed within one count. These differences were already present before overlap-add.

## Memory-mapped headphone replay

A second full 1× replay used the **same archived ADC samples**, a fresh S16 receiver, the two Cortex-A76 FP32 decoder and the real WM8960. The new sink copied interleaved stereo into the ALSA ring and logged exactly the frames the driver accepted. The device drained **83,348,975 frames with zero reported underruns or device resets**. The supervisor sampled 2,305 consecutive forward hardware-pointer changes. The mixer and clock settings restored. The unattended measurement ends at the driver and hardware playback pointer. [Download the full pre-gain WAV](https://github.com/papadopouloskyriakos/encodaurex/releases/download/wagner-hat-replay-2026-12-29/wagner-hat-mapped-replay-pregain.wav) · [Recording credits](wagner-tracklist.md)

| What was measured | Result on this replay |
| --- | --- |
| Programme and timing | All 1,739 segments and 82,608,335 programme frames. The player inserted 740,640 zero frames across 30 waits for music, totaling **15.430 s**. |
| Startup | The guarded model warmed in 13.609 s while the receiver armed. Relative to the protected START sample, the first required music group verified at 9.586 s, tokens were assembled at 9.596 s, first nonzero reached ALSA at 10.850 s and hardware progress was observed at 10.850 s. |
| Buffers and service | Zero discretionary token or PCM prefill, one ready slot each. The hardware ring, period and start threshold stayed at 8,192, 1,024 and 480 frames. The longest interval between positive commits was 91.874 ms. |
| Holds and original pitch | On the observed PCM enqueue schedule, interpolation of 1,831 driver positions estimates that 15.304 s of hold time was needed. The 0.126 s difference includes the hardware time protected at each boundary, service jitter and clock-estimation error. The largest leave-one-out interpolation residual was 751 frames (15.6 ms). |
| Programme samples | Removing only the logged zero holds gives bit-identical musical PCM to the previous complete Cubie replay. Against upstream FP32, 544 of 165,216,670 sample values exceeded four counts. Peak error was 15 counts and SNR was 83.50 dB. The preset tolerance still fails. |
| Temperature and clocks | At first music inference the A76 sensor read 53.568 °C. It peaked at 67.968 °C and the final five-minute median was 64.074 °C. Skin peaked at 37.593 °C. The longest active sensor gap was 97.528 ms. In 482 of 3,599 policy samples, the effective A76 ceiling was 416 MHz against a 1,014 MHz request. In 479 of those the CPU-frequency cooling device was active. The temperature and three-second sampling guards remained armed. Final thermal equilibrium did not qualify. |

From delivery of the file chunk containing the chirp to first nonzero ALSA output, the replay took 12.839 s. G2 contained enough verified rows for two 0.99 s segments. The player began with one decoded segment and zero future PCM frames ready. During steady playback the median amount of earlier music still pending when the next segment was enqueued was 19,680 frames (410 ms).

The measured range of native inference times reached 0.810 s for a segment, with a median of 0.575 s. The worker missed its fixed programme deadlines even though the driver stayed fed. Every logged hold decision preceded the next PCM enqueue. One 480-frame hold commit was logged 0.181 ms after enqueue. A later arrival can leave silence already queued in hardware. The 16.863 s peak delivery lag below uses the tape frame of the first playable segment as its origin. The 15.430 s actually emitted begins with a player that opened later.

A separate host FP32 check used identical token embeddings for the two *Evening Star* segments that exceeded tolerance. Substituting the upstream decoder’s first convolution into the ONNX computation reduced peak interior errors from 8 and 6 counts to 2 and 1. Seven control interiors stayed within one count. The published Cubie WAV uses the original board graph.

Using each series’ first playable segment as its time origin, peak lag was 16.863 s at the required tape samples, 16.019 s at checked group publication, 16.035 s at token availability and 15.316 s at PCM enqueue. G477’s parity wait delayed nearby segments by up to 8.046 s. The later peak tape lag was the same with or without that repair.

The per-segment CSV lets readers check both clocks. Run `python3 tools/layered-music/check_replay_timeline.py docs/results/wagner-hat-segments.csv` to reproduce the programme length, output holds, peak media lag and local parity wait. [Measured replay receipt](results/wagner-hat-replay.json) · [Segment timeline](results/wagner-hat-segments.csv) · [Timing calculation](../tools/layered-music/check_replay_timeline.py)

### Recovery after an interruption

Four separate Cubie tests used the same decoder and ALSA null output. The pause excerpt replayed the recorded STOP/PLAY at tape speed, starting with the receiver synchronized through group 577. The device-fault tests injected errors at a known accepted-frame position. Each test checked the recovered tokens and both PCM copies against the reported output spans.

| Condition | Measured outcome |
| --- | --- |
| Recorded stop and restart | After groups 588 and 591 on opposite sides of the pause, the player released new music from segment 1183. Nonzero PCM from that segment reached the software output 8.44–8.81 s after G591 verified. All 46 segments (1160–1205) played in order, with 56.860 s of explicit holds. |
| Output timeout | At accepted frame 96,017 the device stopped making progress. One bounded reset recovered the stream. All 2,851,200 programme frames drained, with zero inserted holds. |
| Injected underrun | The writer recovered one injected ALSA underrun and drained the same 2,851,200 programme frames. Both saved PCM copies matched every accepted span. |
| Device disconnect | The old worker retained exactly 96,017 frames. The supervisor waited for rollback, fenced the old stream at G35 and admitted a new worker on verified segment 99. New nonzero PCM reached the software output 94.755 s after the failure. The new worker skipped 4,608,463 unavailable or stale programme frames and drained six fresh segments. During rollback the supervisor spent 56.010 s waiting to observe the restored CPU ceiling. |

The disconnect grade checks fresh output and the reported gap. Its PCM comparison excludes the first 480 frames of the newly started overlap-add decoder. In an earlier test the supervisor declined renewed admission before changing any settings because the required clock baseline was unavailable. A follow-up disconnect test retained the same first 96,017 frames and resumed at verified segment 46 after 40.733 s, skipping 2,089,903 programme frames. The ordinary admission checks succeeded on that run. A separate host test exercised the bounded retry policy with repeated refusals, a different refusal and an operator stop. All three ended with the output closed.

## Heat, delivery timing and the next test

On the earlier three-underrun replay, the A76 sensor read 49.724 °C at first music inference, peaked at 67.437 °C and had a median of 64.133 °C over the final five minutes. Skin peaked at 37.487 °C. The chip/skin guards were 80/45 °C. The longest interval between consecutive active temperature samples was 96.514 ms. The kernel lowered the effective A76 maximum from the requested 1,014 MHz to 416 MHz in 436 of 3,599 policy samples, 432 with an active CPU-frequency cooling state. The direct hardware clock was unavailable. The separate cold trial tripped the three-second sampling guard after a 4.458 s observation gap at a peak A76 temperature of 61.442 °C. No temperature trip or causal link between cooling and an individual stutter was established. Final thermal equilibrium did not qualify on the full replay. The mixer and operating-profile settings restored.

The recorded edition used 144 stripes. Using actual per-segment tape sample dependencies, the greatest positive delivery lag against original-pitch onset was **16.863 s** relative to the first playable segment. G477’s parity cost up to 8.046 s locally. Layout delay, receiver service time, software holds and hardware underruns have different clocks. A file-only repack of the same rows uses 140 stripes. Applying the measured tape intervals predicts **0.471 s** peak direct-delivery lag and **35.281 s** margin at the final segment onset. With a modeled erasure in every stripe the peak reaches 10.519 s. The initial ten-second-runout plan was 28:32. The sealed master below uses a longer runout. These figures exclude receiver service, driver behavior and any change on a new recording. All five single-data-group erasure positions passed software reconstruction.

One listener used blind, loudness-matched headphone excerpts. For Wagner, 6 kb/s was a skip, 12 and 18 were keeps, with a subjective 5–10% preference for 18 over 12. At identical 18 kb/s the upstream and Cubie FP32 decodes were both keeps and difficult to choose. The recalibrated fixed-point DFP10 NPU-assisted decode was a skip. On Vivaldi the listener skipped 6 and 12, kept 18 and later kept both upstream and Cubie FP32. These votes describe one listener and two passages.

The public code includes the staged layer packer, bounded ALSA short-write recovery and guarded decoder standby with deterministic tests. The complete experimental player remains under qualification. Remaining gates include uninterrupted full-side listening from a moving cassette, repeatable hardware output, full protected END reception and three independent writes across at least two tapes with frozen grades. Yamaha KX-10 / StickS3 transport work remains a separate automation goal. The AUREX transport in these tests was manually operated. [Layout regression](../tools/layered-music/test_layout.py) · [ALSA regression](../tests/native/alsa_write_pump.cpp) · [Guard regression](../tests/native/monitor.cpp) · [Validation plan](VALIDATION.md)

## Compact master qualification

Edition **1610679515** keeps the four performances, their order, the 12 EnCodec codebooks, segment scales, S16 waveform and −20 dBFS group RMS. It packs the same 11,178 rows into 140 stripes instead of 144. Five data groups and their parity group occupy 12 seconds on the master. Reducing padding brings the last required music forward. The music still has 82,608,335 stereo frames at 48 kHz. [Recording credits and track times](wagner-tracklist.md)

The writer rendered a **28:52.000** stereo PCM16 master. Twelve seconds of quiet leader and two seconds of alignment chirps precede protected START. END groups 842 and 843 occupy **28:18–28:20** and **28:20–28:22**, followed by **30 seconds of runout**. Both END copies finish 48 seconds earlier than in the previous master, measured from the first sender sample. The previous tape lost signal during the expected first END slot on two reads. Its physical cause remains undetermined.

| Host test on 29 December 2026 | Recovered result |
| --- | --- |
| Complete clean digital master through the S16 receiver | Both STARTs and both ENDs checked 20/20. Every data group arrived directly. |
| New waveform stretched to the previous read’s measured group intervals, G477 erased in both lanes | Both STARTs and both ENDs checked 20/20. Stripe parity restored G477. |
| Independent payload and audio checks | Both inputs recovered 5,255,040 sealed transport bytes and all 1,739 token/scale segments. The official host FP32 decoder produced the exact previous continuous WAV in 53.65 s. |
| Short protected-control cases | The modem rejected a foreign edition and data before START. The surviving START or END copy was identified individually. Removing both ENDs yielded no checked END. |

The timing comparison below uses the same captured intervals and the same erased group for both layouts. The service model also uses measured group-publication and FP32 compute times from the earlier Cubie. It has one decoded PCM slot and inserts holds in 480-frame units. The media-only column measures availability against original-pitch deadlines before receiver or codec service. Startup wait begins when the first PCM segment is ready.

| Layout | Startup wait | Media-only hold | Hold with modeled board service | Modeled START sample to first music |
| --- | ---: | ---: | ---: | ---: |
| Recorded, 144 stripes | 0 s | 16.863 s | 15.29 s | 10.849 s |
| Compact, 140 stripes | 0 s | 0.471 s | 0 s | 10.849 s |
| Recorded, 144 stripes | 2 s | 14.863 s | 13.29 s | 12.849 s |
| Compact, 140 stripes | 2 s | 0 s | 0 s | 12.849 s |

The measured 144-stripe saved-input replay to the physical HAT had 15.430 s of holds and zero driver underruns at zero startup wait. The new comparison is a software test. It preserves the measured group intervals and one observed erasure position. Tape noise, within-group speed variation, new dropout positions and driver scheduling still require a physical trial. The 544 sample values outside the four-count FP32 tolerance in the earlier hardware replay were measured separately from inserted silence.

The staged compact trial uses a **two-second startup wait**, zero extra token reserve and one PCM slot. Programme pitch and tempo stay at 48 kHz. Reproduce the table with `python3 tools/layered-music/replay_deadlines.py docs/results/wagner-compact-deadlines.csv`. The receipt includes master, payload and decoded WAV hashes. [Machine-readable qualification](results/wagner-compact-qualification.json) · [Segment deadlines](results/wagner-compact-deadlines.csv) · [Regression tests](../tools/layered-music/test_compact_run.py)

## Compact Cubie rehearsal

The first full Cubie rehearsal recovered all 5,255,040 sealed bytes and 1,739 music segments from the compact waveform at 1×. Two A76 cores decoded the verified tokens with FP32. A clocked ALSA null sink recorded every accepted stereo frame. The fixture followed the earlier tape’s measured group intervals and erased group 477. Stripe parity repaired it. All four protected controls checked 20/20 in the fixture.

**The first player inserted 1.180 s of silence.** It used a two-second startup wait, zero extra token reserve and one ready PCM slot. First nonzero PCM arrived 12.158 s after the protected START sample. The sink drained all 82,608,335 programme frames plus 56,640 hold frames. Two waits in Funeral March accounted for every hold.

| Zero-based segment | Accepted silence | Verified tokens available before inference started | Inference duration |
| ---: | ---: | ---: | ---: |
| 1539 | 0.010 s | 2.444 s | 0.523 s |
| 1701 | 1.170 s | 3.601 s | 0.527 s |

The serial player waited for the sink to take its preceding block before starting the next inference. Both late segments already had verified tokens. With the two logged gaps accounted for, all music frames matched the earlier complete Cubie programme. The 544 sample values outside the upstream four-count tolerance occurred in Evening Star. The two waits occurred in Funeral March. [First Cubie rehearsal receipt](results/wagner-compact-serial.json)

### Full-side rehearsal with the wired player’s RAM sample logs

**The Cubie played the full 28:41.007 programme to its clocked software sink with zero inserted hold frames.** The compact-edition rehearsal used the earlier tape’s measured group intervals and erased group 477 on both tracks. All three runs below used the same waveform, FP32 decoder and two-second startup wait. The PCM played at its original 48 kHz rate.

| Player and sample storage | Extent | START sample to first nonzero PCM | Accepted software holds |
| --- | --- | ---: | ---: |
| Serial inference, disk | Full side | 12.158 s | 1.180 s |
| Overlapped inference, disk | Stopped after the continuity failure. Last checked group 381. | 12.177 s | 6.720 s in the accepted prefix |
| Overlapped inference, RAM | Full side | 11.997 s | **0.000 s** |

In the second run, a 5.255 s interval between positive writes preceded the first hold. The sink thread was waiting for filesystem write access in 10 consecutive half-second samples. The preceding segment took 0.506 s to decode. Its tokens were already available. The complete accepted programme prefix matched the serial run after accounting for the recorded holds. [Stopped-run receipt](results/wagner-compact-overlap-disk.json)

The third run used the wired player’s existing RAM storage for both accepted PCM streams and a dedicated service thread on CPU 5. It copied the samples to disk after drain. Two A76 cores computed one verified segment while its predecessor occupied the single ready PCM slot. There was zero extra token reserve. The software sink’s longest interval between positive writes was 17.2 ms and its longest sample-logging callback took 2.49 ms. [Bounded decode change](results/wagner-compact-player-overlap.patch) · [RAM logging and service-core change](results/wagner-compact-player-ram.patch)

| Independent check | Measured result |
| --- | --- |
| Payload and controls | All 5,255,040 sealed bytes, 11,178 audio rows and 1,739 token/scale segments. Parity restored G477. Both protected STARTs and both protected ENDs checked in the test waveform. Each END checked 20/20 rows. |
| Startup | First usable tokens 9.439 s after START. First nonzero PCM 11.997 s after START, including the two-second wait after first PCM became ready. |
| Playout | 82,608,335 programme frames, 0 concealed segments, 0 inserted frames. First nonzero to drain took 1721.007 s. Both physical PCM devices were closed. |
| PCM | Every programme sample matched the previous complete Cubie decode. Every listening sample matched quarter gain with PCM16 rounding. Against the upstream software decoder, 544 sample values in *Evening Star* exceeded the four-count tolerance, with a peak difference of 15 counts. |

The tightest measured lead of an enqueued PCM block over its original-pitch onset on the running music clock was 985.4 ms, at zero-based segment 300. The separate nominal enqueue diagnostic reported 0 misses against its device-open schedule. The PCM files and sink log establish delivered sample count, hold duration and drain. The performance profile recorded `COMPLETE` and the guarded worker returned 0. The A76 sensor peaked at 65.22 °C. The longest temperature-sample interval was 2.019 s, the run met its final equilibrium criterion, and the operating profile was restored. [Complete board receipt](results/wagner-compact-cubie.json)

The zero-wait comparison is in the [timing table](#compact-master-qualification). The selected two-second wait is the setting exercised across the full Cubie rehearsal. A separate quiet WM8960 check prepared concurrent stereo S32 capture and mapped playback at 48 kHz, transferred zero frames, and restored the mixer. End-marker survival on the new recording, hardware continuity and the listener’s result require the physical read.

## Compact edition physical write

For the 30 December 2026 local-time run, the AUREX operator confirmed RECORD and reel motion on TDK B-60 Side B. The Cubie’s WM8960 then drained all 83,136,000 stereo frames of compact edition 1610679515 in 1732.015 s, with zero driver XRUNs. The master ran 28:52.000 at 48 kHz with −20 dBFS group RMS on each channel. Its two protected END groups occupied 28:18–28:22, followed by 30 seconds of runout. The sender restored the mixer and released the HAT. [Sender receipt](results/wagner-compact-write.json)
