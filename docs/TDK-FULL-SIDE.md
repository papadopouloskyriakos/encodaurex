# A full TDK B-60 side recovered byte for byte

On 28–29 December 2026 (CET), EncodAurex wrote one file to Side A of a TDK B-60 and played the side back once. An experimental receiver recovered **5,348,880 ordered user bytes** from the saved stereo recording. An independent grader compared every byte with the source sealed before recording. All **855 payload groups** matched, including the final byte. This was an offline data-throughput test. Full-side live decoding and music playback remain open goals.

## Bench and timing

A Radxa Cubie A7Z drove the Toshiba AUREX AX-W10C AUX input through the headphone output of a RaspiAudio MIC ULTRA+ (ULTRA V3). After a full rewind, the deck's wired headphone output fed the HAT's stereo line input. The revised S16 modem used interleaved stereo 16-QAM at the same −6 dB relative setting as the short screen. Each group in the digital master measured −20 dBFS RMS. This level describes the waveform sent to the deck.

| Time basis | Duration | Net user rate |
| --- | ---: | ---: |
| Operator's PLAYING report to reported physical side end | 1,825.745484 s | **23.43757 kb/s** |
| Complete scheduled master, including leader and tail | 1,800 s | 23.7728 kb/s |
| Entire archived stereo capture, including pre-roll and runout | 1,889.536667 s | 22.64631 kb/s |

Each rate uses the same 42,791,040 unique user bits and decimal kb/s. The operator interval includes the timing uncertainty of the two reports. The capture contains 90,697,760 signed 32-bit stereo frames at 48 kHz. The sender drained all 86,400,000 master frames with zero underruns. Capture had zero overruns and zero clipped samples on either lane. Both START copies and both END copies checked at 20/20 rows each. The recording continues for 88.322 s after the last decoded END.

## What the receivers recovered

The first receiver was frozen before grading. Each subsequent pass used the same captured samples and retained every previously checked row. **Prefix** counts uninterrupted user bytes starting at byte zero. The exact-byte column also counts verified bytes beyond a gap. Checked inner rows include the four control groups.

| Receiver on the same WAV | Checked rows / 17,180 | Complete payload groups / 855 | Independently exact bytes | Prefix in bytes |
| --- | ---: | ---: | ---: | ---: |
| Frozen receiver | 15,019 | 647 | 4,827,424 | 844,560 |
| Add per-lane pilot gain correction | 15,152 | 654 | 4,870,112 | 857,440 |
| Add five-tap stereo equalization | 16,936 | 844 | 5,325,328 | 4,015,616 |
| Add half-symbol-spaced stereo equalization and checked-row training | 17,010 | **855** | **5,348,880** | **5,348,880** |

Group 137 illustrates the gain correction. The frozen receiver found all 20 training slots but accepted zero rows. In one slot the right lane's public pilots indicated about five times the gain estimated from training. Normalizing against those pilots recovered 20/20 rows and all 6,256 user bytes directly.

The last pass revisited eleven incomplete groups. It combined both tracks through nine half-symbol-spaced taps per input, tracked local gain and phase, and limited the weight of unreliable symbol decisions. Re-encoding rows that had already passed their checks supplied additional training symbols. A checked header established the group and edition before known header bits were applied to another row's inner decoder. The receiver used the archived WAV, public protocol fields and its own checked rows. The independent grader opened the sealed source after assembly.

Of 14,535 payload source rows, 14,387 decoded directly and 148 came from outer parity. All 855 groups had at least 17 checked rows before outer repair. Of these, 736 had all 20. The grader found zero missing ranges, conflicting identities or mismatched source rows. The recovered file matched the SHA-256 in the protected on-tape manifests and in the independent pre-recording source seal. A second software replay starting from the same WAV reproduced the row decisions at all four stages and the complete output file. Both software runs used the one physical read.

| Identifier | Value |
| --- | --- |
| Edition | `2964121888` |
| Source and recovered file SHA-256 | `ebe3508f52a5722e39693b72e394f7385297b236a206ad98b4fb54a639c8b37f` |
| Physical capture WAV SHA-256 | `9e61e7b174205192b620a036b12f44a0152b2f21b05027dd745a4b7bc17d991f` |

**The correction-margin check failed.** The worst accepted 208-byte partition differed from its pre-decoder hard decisions in 30 bytes. The preset limit was four. The frozen receiver also fell short of ordered recovery, with 611 missing ranges. The exact file demonstrates what was recoverable from this single read with offline processing. Repeatability across recordings and real-time decoding require their own tests.

## How the bench reached this result

| Local date in 2026 | Physical milestone |
| --- | --- |
| 23 December | A stereo cable loop returned 4,097 verified bytes and confirmed left/right channel order. |
| 24 December | A lower-band C60 diagnostic recovered a complete 4,097-byte file from tape. |
| 28 December | Earlier TDK music tests recovered sealed codec files from saved reads. A separate 90-second paired screen recovered 12/12 revised S16 payload groups and 75,072 exact bytes, with one outer repair. Its worst partition changed 16 bytes against the four-byte limit. |
| 28–29 December | One 30-minute S16 master and one physical Side A read yielded the complete file reported above. |
| 29 December | A 40 s Wagner programme decoded live on the Cubie. A subsequent full Side B carried 28:41 of music. Both full-side reads recovered the sealed transport offline and missed both protected END copies. The full, clocked replay from saved ADC to real HAT delivered all segments with holds and three device XRUNs. |
| 30 December | One Mozart Side A write and one playback yielded all 6,681,408 transport bytes offline. The five-layer render matched its pre-write encoded WAV. [Mozart measurements](MOZART-SIDE-A.md) · [Listen](https://papadopouloskyriakos.github.io/encodaurex/#compare) |

[Wagner Side B timeline, listening files and grades](WAGNER-SIDE-B.md)

## Next experiments

1. Package a reproducible WAV-to-file decoder. Bound lookahead and buffering, then measure a causal version against the archived result.
2. Freeze the receiver and acceptance criteria before **three independent writes across at least two tapes**. Grade each read separately for prefix, whole-file equality, correction margin and actual elapsed rate.
3. For Live Tape, measure first-audio latency, decode and sink deadlines, underruns and continuity through a side change. Evaluate listening quality with matched source passages.
4. Commission Yamaha KX-10 transport control with the M5Stack StickS3 as a separate automation goal. Verify each commanded deck state against physical observation before using it for repeat trials.

[Project overview](../README.md) · [Validation plan](VALIDATION.md) · [Live Tape goals](CHARTER.md#live-tape)
