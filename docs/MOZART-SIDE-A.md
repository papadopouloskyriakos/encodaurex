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

The final receiver checked 20,896 of 21,360 coded rows directly. Outer repair brought all 18,156 ordered source rows back. Two blocks had exactly the minimum number of checked rows for repair. Repeating the read on other tapes and playing the full five-layer side in real time on the Cubie are the next tests. [Verification receipt and digests](results/mozart-side-a.json)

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
