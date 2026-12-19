# Timing recovery and simulated cassette speed

`decode --recover` acquires the start and follows changing symbol timing from
stereo PCM alone. It uses the unchanged [version 1 waveform and packet parser](MODEM.md).
The default fixed decoder remains a control. Neither path plays audio or needs
the Radxa. These are software measurements, not evidence from a cassette deck.

## Run a complete capture

Run these commands from the repository root with Python 3.9 or newer.

```sh
ea_timing_dir=$(mktemp -d)
python3 -m encodaurex demo "$ea_timing_dir/original.wav"
python3 -m encodaurex decode "$ea_timing_dir/original.wav" "$ea_timing_dir/expected.bin"
python3 -m encodaurex simulate "$ea_timing_dir/original.wav" "$ea_timing_dir/capture.wav" \
  --offset -1 --wow 0.3 --wow-hz 0.55 --flutter 0.1 --flutter-hz 6 \
  --wow-phase 73 --flutter-phase 191 --lead 0.101
python3 -m encodaurex decode --recover "$ea_timing_dir/capture.wav" "$ea_timing_dir/recovered.bin"
cmp "$ea_timing_dir/expected.bin" "$ea_timing_dir/recovered.bin"
python3 -m unittest discover -s tests -v
```

Each output must be a new path. Decoding publishes a file only after both
channels, every packet and the final length and payload CRC pass. The decoder
does not receive the original duration, source bytes, speed settings or packet
count. It does not skip bad packets or try another start after a parsing error.

## Playback clock

The simulator advances a fractional source position by integrating playback
velocity at each output frame. It linearly interpolates both channels at the
same position. Positive offset is faster playback and gives a shorter capture.

```text
v(t) = 1 + (offset + wow * sin(2*pi*wow_hz*t + wow_phase*pi/180)
                  + flutter * sin(2*pi*flutter_hz*t + flutter_phase*pi/180)) / 100
p[0] = 0
p[n+1] = p[n] + v((n + 0.5) / 48000)
```

Offset and depths are percentages. Wow and flutter depths are peak values,
not RMS or peak-to-peak. Rates are Hz and phases are degrees. Time starts after
the optional leading silence. Defaults are zero offset and depths, 0.55 Hz wow,
6 Hz flutter and zero phases. `--lead` is seconds, rounded to the nearest frame.

Depths must be nonnegative and their sum with the absolute offset must not
exceed 10 percent. Rates must lie from 0.01 through 100 Hz and lead from zero
through two seconds. All controls must be finite. These are simulator bounds,
not a decoder performance guarantee.

The simulator runs until the position reaches the source's frame count. It
holds the last sample for any fractional final interval. It does not crop a
slower recording to the original duration or add a duration hint. Zero changes
reproduce the PCM exactly. Tests compare a ramp against an independent integral,
check monotonic motion and channel relationships, and account for the full tail.

## Receiver

Acquisition scans at most two seconds. A candidate needs both samples above
512 in absolute magnitude and sustained carrier energy on both channels in
each of the next two ten-sample windows. Each window must have a quadrature
correlation magnitude of at least 5,120, about 1,024 amplitude units for a clean
carrier. This rejects isolated clicks and modest hiss while retaining the
candidate's first index. It is not a general detector for arbitrary recordings.

The clock starts at 20 samples per symbol. Each symbol uses ten interpolated
samples from its central carrier cycle. Their quadrature phases are multiplied
by four so every QPSK quadrant maps to the same phase. The circular mean of the
two channels gives a residual phase modulo pi/2. Dividing by the carrier's
two-cycle phase slope gives a timing error in playback samples. The period and
next boundary follow these updates.

```text
error = residual * period / (4*pi)
period = period - 0.03 * error
position = position + period - 0.6 * error
```

The timing loop runs across packet boundaries and through repeated data without
needing symbol transitions. Periods outside 18 through 22 samples are rejected.
The differential quadrant decisions feed the existing packet parser. Both
channels must remain present. A 4,096-frame PCM cache and bounded packets keep
memory use independent of capture duration.

After the checked end record, recovery permits at most 250 ms of quiet PCM
with absolute sample values at most 512. The predicted final boundary has a
two-frame tolerance for interpolation and loop error. The quiet check starts
at the integer frame after the ceiling of that boundary. This may leave up to
two boundary samples unchecked. It does not permit missing symbols or packets.
Longer tails and unexpected trailing signals fail. The fixed decoder still
rejects any extra PCM and any incomplete or shifted symbol alignment.

## Measured cases

The following captures used 8,193 deterministic bytes and complete recordings.
All recovery passes compared the exact bytes. Both decoders received the same
PCM in each row. Rates use every captured frame, including overhead.

| Capture | Frames | Fixed | Recovery | Verified kbit/s |
| --- | --- | --- | --- | --- |
| Clean | 345,720 | Pass | Pass | 9.100174 |
| +0.1 percent offset | 345,375 | Reject | Pass | 9.109264 |
| -0.1 percent offset | 346,067 | Reject | Pass | 9.091049 |
| +1 percent offset | 342,298 | Reject | Pass | 9.191149 |
| -1 percent offset | 349,213 | Reject | Pass | 9.009149 |
| 0.3 percent wow at 0.55 Hz | 345,719 | Reject | Pass | 9.100200 |
| 0.1 percent flutter at 6 Hz | 345,720 | Pass | Pass | 9.100174 |
| -1 percent offset with both, phases 73 and 191 degrees | 349,214 | Reject | Pass | 9.009123 |
| Same-length wow and flutter | 345,720 | Reject | Pass | 9.100174 |

The same-length regression uses 0.35 percent wow for four cycles and 0.12
percent flutter for 57 cycles in 7.2025 seconds. The rates are `4 / 7.2025`
and `57 / 7.2025` Hz. Timing moves about 99 frames peak to peak but returns to
zero net shift. Both WAVs have exactly 345,720 frames. This rules out recovery
by correcting total duration alone. The test removes one terminal frame only
if floating point integration adds it. Production code has no such adjustment.

An independent 32,769-byte test uses cubic interpolation, a -0.4 percent offset,
0.32 percent triangular drift at 0.43 Hz and 0.11 percent chirped flutter. Its
flutter phase is `2*pi*(5.2*t + 0.025*t*t) + 0.7` radians and its triangle is
`4*abs((0.43*t + 0.17) % 1 - 0.5) - 1`. It adds 1,777 leading frames. The source
payload and original WAV are deleted before a separate decoder process runs.
All 32,769 bytes pass in 1,376,872 capture frames, or 28.684833 seconds, at
9.139046 verified kbit/s. A local Python 3.11 run took about 0.77 seconds to
decode and 3.65 seconds to synthesize this capture. These are host wall times,
not audio duration or a Radxa forecast.

Other regressions cover empty inputs, packet boundaries, 24,577 repetitive
bytes, different phases, an unaligned 4,807-frame lead, an early click and
Gaussian hiss with sigma 150 PCM counts. That noisy case uses gains 0.46 and
0.64, -0.46 percent offset and 0.35/0.12 percent wow/flutter. A separate stress
capture with 0.3 percent wow and 2 percent flutter at 40 Hz, phase 73 degrees,
also recovered 8,193 bytes. These points do not establish a general range.

Actual dropouts, swapped or duplicated channels, damaged payload CRCs, bad
headers, packet loss, missing ends and truncation fail without a recovered
output. Existing output paths remain intact. The original 18 fixed-decoder
tests are unchanged. The full suite includes independent simulator checks and
the cubic capture test.

## Reported independent long capture

A separate tester reported a one-off Python 3.12.16 check of a nominal
45-minute C90 side. This was not run on the development host and is not a local
unit test. A different version 1 encoder and cubic interpolation at the
analytical speed integral produced 129,599,980 stereo frames, or 2,699.999583
seconds. A separate CLI process received only PCM and recovered all 3,110,818
bytes exactly at 9.217240 net kbit/s. Fixed timing rejected the same recording.

The reported speed terms had peak depths of 0.18, 0.35 and 0.12 percent with
27, 1,971 and 21,087 cycles over the capture, approximately 0.01, 0.73 and
7.81 Hz. Channel gains were 0.46 and 0.64, leakage was 0.035 and 0.020, and
independent Gaussian noise had sigma 45 PCM counts. This was synthetic PCM
without physical hardware or a music codec. It is an independent report, not
a measured tape capacity or performance guarantee.

## Still unverified

Real tape can introduce filtering, crosstalk, clipping, channel skew, dropouts
and more difficult acquisition conditions. Those remain unverified on tape.
The v1 path described here has no FEC or dropout repair and remains strict
about integrity. The later opt-in [v2 transport](TRANSPORT-V2.md) adds packet
reacquisition and FEC. The [virtual player](VIRTUAL-PLAYER.md) integrates
EnCodec, and the [bounded A733 profile](PLAYBACK.md) has separate NPU playback
and HDMI PCM measurements. Continuous live cassette capture remains open.
