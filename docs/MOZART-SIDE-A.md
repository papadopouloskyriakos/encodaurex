# Five layers of Mozart on one cassette side

On 30 December 2026 a single TDK B-60 Side A carried a **28:55.903 stereo Mozart programme** through one AUREX recording and one playback. Rendering the recovered music tokens reproduced the pre-write five-layer WAV down to its last stereo frame. The codec compresses the original piano recording lossily. Tape transport added zero differences to the encoded reference. [Listen to the opening of K. 311](https://papadopouloskyriakos.github.io/encodaurex/#compare)

## What came back from tape

The Cubie sent 86,400,000 stereo frames and saved 86,900,784 frames at 48 kHz on playback. The writer and capture each logged zero XRUNs. Both protected ENDs checked, with 13.415 seconds of signal saved after the second.

All subsequent work used the same saved stereo input. The original frozen receiver found 12 of 19 controls before it was interrupted. The post-write receiver used the local chirp to track tape speed. It located all 1,068 group windows. Targeted blind retries used public training symbols, pilots and already checked packets from the recording. A separate assembly recovered the ordered file using the checked observations and outer code before comparing its digest to the pre-write seal.

| Offline receive stage | Controls | Complete blocks | Exact ordered source bytes recovered |
| --- | ---: | ---: | ---: |
| Chirp-clock receiver | 19/19 | 41/122 | 4,672,128 |
| Including spectrum retry | 19/19 | 43/122 | 4,762,288 |
| Including targeted retries on the same ADC | 19/19 | **122/122** | **6,681,408** |

The final receiver checked 20,896 of 21,360 coded rows directly. Outer repair brought all 18,156 ordered source rows back. Two blocks had exactly the minimum number of checked rows for repair. Independent writes on additional tapes remain a physical qualification step. [Verification receipt and digests](results/mozart-side-a.json)

## Repeat reads of the same recording

All four playbacks used the same Side A write. The listening files above come from the first playback.

| Playback | Physical input and offline result |
| --- | --- |
| 01 | The post-write receiver recovered every ordered byte after blind retries. |
| 02 | The original frozen result recovered 92.79% of ordered bytes. A spacing retry reached 94.10%. A later standalone r1 run recovered the complete file from this read alone. |
| 03 | Capture stopped after one input XRUN. The 455.916 ms interval between successful reads exceeded the 341.333 ms ring. Eight protected controls survived. The partial recording remains a failed full-side test. |
| 04 | The isolated capture worker saved 87,595,024 stereo frames at 48 kHz, with zero XRUNs. The growing mirror matched and retained 608,668 frames after the second END. The largest successful-read interval was 94.552 ms and the smallest sampled ring headroom was 254.333 ms. |

For read04, r1 was frozen before PLAY. Its first cold run checked **21,180 of 21,360 coded rows**, recovered 18,003 source rows directly and repaired 153 more. The weakest block, groups 133–139, had one spare coded row. The receiver sealed its blind assembly before reference comparison. All **122 blocks, 19 controls and 6,681,408 ordered bytes** matched. No fallback was needed. [Read04 measurement receipt](results/mozart-read04.json)

### Progress toward playback at tape speed

A development receiver releases a group's 17 systematic source rows once their packet and source CRCs check. If a row is missing, it waits for that block's outer repair. A separate final check covers the ordered digest and protected ENDs. On the workhorse, advancing windows of the saved read04 signal released 1,026 groups directly and the other 42 at block processing. All bytes matched in 252.19 seconds of unpaced processing with ten workers.

A short Cubie test exposed 21.667 seconds of the same saved signal on a 48 kHz clock. Five receive workers checked both STARTs and all 180 coded rows of the first repair block. The 56,304 released bytes matched the sealed prefix. The run took 40.606 seconds including the deliberate input cut. The maximum sampled lag behind input was 16.330 seconds. This measured demodulation. The later joined file tests below include the FP32 decoder and its software output clock. [Bench figures and test boundaries](results/mozart-read04.json)

### Joined modem and five-layer playback

Both machines started from frame zero of the original read04 ADC. The receiver released samples at 48 kHz. The FP32 player used a 24-second startup reserve, queued up to 40 segments and wrote stereo PCM to a file on the playback clock. The capture begins about 84 seconds before the first protected START. First PCM and first play below are seconds after model setup.

| Machine | Verified source bytes | Segments | First PCM (s) | First play (s) | Peak sampled input lag (s) | Holds / duration | Peak PCM16 error |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Workhorse | 6,681,408 | 1754 | 96.157 | 120.158 | 1.311 | 0 / 0.000 s | 2 |
| Cubie A7Z | 6,681,408 | 1754 | 97.727 | 121.727 | 6.463 | 0 / 0.000 s | 2 |

The first PCM was ready 8.590 s after the player observed START on the workhorse and 6.886 s on Cubie. The reference comparison spans 83,323,353 and 83,323,353 aligned frames respectively, with SNR of 80.40 and 80.40 dB. It verifies that every inserted hold is silent before removing it from the comparison. The file clock also recorded 131 and 2,061 writes more than one 10 ms period late. The longest late wakes were 0.086 s and 4.478 s. Hardware underruns require a wired test.

Earlier Cubie runs stopped at the 45 s input-lag limit after 437,920 and 2,145,808 verified bytes. The released receiver shares FFT work across the chirp bank, runs a checked mixed-precision equalizer and lets group workers use the coordinator core when it is free. The guard observed both audio endpoints closed 5,959 times during the measured run. Peak temperature was 72.5 °C. The saved output was continuous because the file writer caught up after late wakeups. [Combined measurements](results/mozart-file-replay.json)

Separate unpaced workhorse runs on the full read02 and read04 captures both recovered 6,681,408 ordered bytes. The two FP32 output WAVs matched each other byte for byte and both were within two PCM16 counts of the original pre-write five-layer render across 83,323,353 stereo frames. The frozen cold receiver also repeated its complete independent verification of both physical captures.

### File output deadlines on Cubie

In a direct-to-eMMC test of 57 segments the slowest WAV write took 80.94 ms. Giving the file writer its own CPU still left 18 late writes. The revised player accepts each period into a preallocated memory file on CPU 5. A separate thread copies 250 ms blocks to eMMC and syncs the completed WAV. With the storage delay isolated, the full side still had one ordinary scheduler wakeup 10.449 ms late. The first dedicated file-clock profile woke 3 ms early at ordinary priority and waits until the period start to write. Each period retains its original start time and 10 ms deadline, including when the archive fills its 16 seconds of storage.

| Machine | Periods | Late wakeups | Late completed writes | Worst wakeup (ms) | Worst completed write (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cubie A7Z | 173,591 | 0 | 0 | 8.654 | 8.946 |
| Workhorse | 173,591 | 322 | 326 | 288.861 | 288.904 |

Both tests started from frame zero of read04 with a 24 s reserve and a 3 ms wake lead. The workhorse missed the software timing grade under this profile. Each persisted WAV contained all 83,323,353 frames with zero holds and zero missing-source frames. On each machine its PCM matched the earlier full-side replay byte for byte, within two PCM16 counts of the pre-write reference.

Cubie first produced PCM 6.911 s after observing START. The clock thread used 542.5 CPU seconds over 1,735.9 seconds of programme. Peak sampled input lag was 11.841 s. The slowest eMMC archive write took 9.322 s and the final file sync took 129.053 ms. The guard recorded 6,004 closed-endpoint observations and a peak temperature of 75.8 °C. Physical headphone output and Yamaha playback remain unmeasured for this edition. [File-clock qualification](results/mozart-output-clock.json)

A repeat through the installed operator command met all 177,790 write deadlines, including periods that contained silence. Its slowest write finished in 7.400 ms. The single-thread decoder first ran out of ready PCM after segment 1,320 and inserted 286 holds totalling 41.99 seconds. The operator command returned 4. Removing the logged silence left all 83,323,353 programme frames byte-identical to the previous Cubie run. Aggregate decoder time rose from 1,443.10 to 1,617.48 seconds between the two runs.

Two ONNX inference threads on CPUs 6 and 7 eliminated the holds. With a 3 ms clock lead, one period still reached the file 16.475 ms after its scheduled start. Of that delay, 16.284 ms had elapsed before the clock woke up.

The earlier Cubie operator profile kept the ordinary-priority writer runnable on CPU 5 between consecutive 10 ms periods. It waits for each scheduled period start before writing its samples. On the full side all 173,591 complete writes met the limit. The slowest finished 8.922 ms after the scheduled start. The decoder delivered 1,754 segments with zero holds or missing frames. Peak sample error against the pre-write reference was 2 PCM16 counts. The clock used 1,725.9 CPU seconds over 1,735.9 s of programme. Peak board temperature was 77.3 °C. The receiver reached 44.819 s of sampled input lag against its 45 s cutoff. [Full-side measurements](results/mozart-output-clock.json)

The development host repeated read04 with two inference threads and the same full-period clock lead. All 83,323,353 frames matched its earlier PCM with zero holds. It missed 419 of the 173,591 completed-write deadlines, with a worst time of 425.264 ms.

### Receiver lag during full-side playback

An installed repeat with two decoder threads reached the 45 s receiver cutoff after 6,130,880 correct bytes. Its last sampled lag was 47.466 s. All 160,380 output periods up to that point met their deadlines, and the player reported PARTIAL. The progressive receiver had been reconstructing every outer block even when every systematic source row had already passed its CRCs.

On two archived reads the receiver checked all available parity directly on intact blocks and used the frozen reconstruction for erasures. Both paths agreed on all 18,156 source rows from each read. This avoided reconstruction on 100 of 122 blocks on read02 and 113 of 122 on read04. A fresh read04 waveform replay on the development host matched all 1,068 group files and all 6,681,408 source bytes.

### Direct, timed PCM writes on Cubie

The player queues up to 25 periods for a native thread on CPU 5. Its timer is set 1 ms before each period so it can wait for the original scheduled start. A standby thread on CPU 4 can claim the period 2 ms after its scheduled start. The first eligible thread to claim the next period writes it once with `pwrite` to a bounded memory file and samples the monotonic clock after the full write returns. A separate thread archives completed blocks to the WAV. The ordinary scheduling policy, 24 s startup reserve, 45 s receiver-lag cutoff and 10 ms completion deadline apply throughout.

| Saved read04 replay | Source bytes | Late writes / periods | Worst completed write | Peak input lag | Inserted hold frames |
| --- | ---: | ---: | ---: | ---: | ---: |
| Previous installed player | 6,130,880 | 0 / 160,380 | 8.171 ms | 47.466 s | 0 |
| Direct parity check only | 6,487,472 | 2 / 169,785 | 11.901 ms | 45.117 s | 0 |
| Linked kernel writes | 6,681,408 | 4 / 173,591 | 14.331 ms | 16.364 s | 0 |
| Linked kernel writes with a reserved core | 6,681,408 | 17 / 173,591 | 17.821 ms | 24.138 s | 0 |
| Single native writer on Cubie | 6,681,408 | 26 / 173,591 | 13.685 ms | 22.471 s | 0 |
| Native writer with standby on Cubie | 6,681,408 | 0 / 173,591 | 4.756 ms | 20.712 s | 0 |
| Native writer with standby on the development host | 6,681,408 | 19 / 173,591 | 50.387 ms | 0.530 s | 0 |

The Cubie qualification recovered both END markers and all 1,754 music segments. All 83,323,353 stereo frames matched the earlier complete Cubie WAV byte for byte. The peak difference from the pre-write reference was 2 PCM16 counts. Decoded PCM was ready 6.668 s after the receiver observed START. The queue peaked at 35 segments. The standby wrote 1,399 periods. The two clock threads together used 179.8 CPU seconds over 1,735.9 seconds of programme. Both audio endpoints were closed at all 5,967 guard observations. [Full measurements](results/mozart-output-clock.json)

### Waveform tests on the weakest blocks

Each trial started from the original stereo ADC at groups 833–839 on read02 or 133–139 on read04. Each seven-group block needed 119 source rows, or 43,792 bytes. Alongside the clean control we tested 10, 30 and 100 ms stereo dropouts, loss of either channel for one group, and smooth speed drift with signed peak deviations of 0.5% and 1%. The receiver saw the changed waveform. The comparison used the sealed source only after decoding.

All 20 trials recovered **43,792 correct bytes, zero missing and zero wrong**. The earlier receiver recovered 31,280 bytes on each of the three read02 dropouts. Keeping decimation on the protected allocation’s sample grid let the spacing retry recover the other 12,512 bytes in each case. The additional trial that duplicated a surviving lane or interpolated the rate estimate yielded no further bytes.

Median block-location CPU time fell from 4.56 to 1.95 seconds on read02 and from 4.57 to 1.74 seconds on read04. Median cumulative group decoding and outer repair took 11.07 seconds on read02 and 7.96 seconds on read04, compared with 12.62 and 5.16 seconds for the earlier receiver. These workhorse measurements cover ten cases per block. [Per-case bytes and processing times](results/mozart-weak-blocks.csv)

### Player completion and interruption

The file player follows every ordered row and compares its byte count and SHA-256 with the receiver’s terminal report. Completion also requires the two STARTs, 15 PRIMARY controls and two ENDs in order, and delivery of the requested programme frames. Twenty-four player scenarios exercised the real FP32 decoder and its CLI. A false receiver completion flag, a wrong reported digest or count and a missing or duplicate END all produced `PARTIAL` and exit 3. With a one-second idle timeout, a silent pipe and an unfinished JSON line produced timeout receipts and exited 1.22 and 1.12 seconds after sink startup, respectively.

Cutting read04 before the first playable group gave an empty WAV and a null first-audio time. A later cut produced 522,720 frames in 11 segments. Both cuts returned receiver exit 2 and player exit 3. Missing-group and restart tests compared samples with uninterrupted output. After a missing group the player wrote silence for the two affected segments. Beyond the following 480-frame overlap, samples matched exactly in both tests. [Player procedure](../tools/cross9/PLAYER.md)

## Three different rate measurements

| Quantity | What the clock covers | Rate |
| --- | --- | ---: |
| Stereo transport, both lanes combined | 1,527.240 s of active payload bursts | 34.999 kb/s |
| Same 6,681,408 transport bytes | Full 1,800 s transmitted master, including framing and runout | 29.695 kb/s |
| Five-layer stereo music codec | 20 ten-bit indices at 150 steps per second, before segment overlap, scales and framing | 30 kb/s nominal |

The five music layers each carry four codebooks. The first four layers are the 16 stock stereo EnCodec books. The fifth adds four learned residual books before the same waveform decoder. All five recovered lanes, all 1,754 segment lengths and all 1,754 stored scales matched the pre-write values. The resulting 48 kHz WAV matched across **83,323,353 stereo frames**.

## Listening notes

The three-layer and five-layer K. 311 clips decode the same recovered music tokens, using the first 12 books or all 20. The labelled Source is the original encoder input. Trepak is a separate software preview from an artist-released stereo recording. In the equal-rate round the five-layer excerpt is identical to the first round. The other contender is an experimental stereo codec fine-tuned end to end at 20 books for 160 training steps. Both passages were held out of that fine-tune. Both encoders used 78,981 bytes for each independently decodable 20-second excerpt including overlap context, scales and framing (31.5924 kb/s on that denominator). The FLAC files deliver the matched listening samples losslessly.

In one listener’s blind rounds, three layers were preferred on Mozart K. 311 and K. 333, and five on K. 511 and Trepak. In the equal-rate round the listener preferred the existing five-layer render to the joint fine-tune on each of the two passages. Each observation is one vote on one excerpt. [Compare the two 30 kb/s encoders](https://papadopouloskyriakos.github.io/encodaurex/#compare) · [Recording credits and reuse](listening/CREDITS.md)
