# Project charter

## Purpose

Find out whether compressed stereo music can be stored as data on Type I cassette
and recovered reliably enough for buffered playback. Establish what works through
repeatable measurements on the intended hardware.

The README describes the intended signal path and experimental targets.
[VALIDATION.md](VALIDATION.md) describes the initial checks. Compatibility, usable
capacity, runtime, speed and sound quality require measured evidence.

## Working conventions

- Keep shared intent and decisions in tracked documentation under `docs/`.
- Write simple English with plain punctuation and one comment per line.
- Separate proposals, observations and validated results.
- Record the setup, settings, measurement method and limits with each result.
- Keep changes focused and use short, descriptive, imperative commit subjects.
- Keep private settings, local agent notes, credentials and infrastructure details
  out of tracked files and commit messages.
- Keep source music, generated audio, raw captures, model weights, caches and build
  outputs out of Git. Track concise, nonprivate measurement summaries.

Codec, modulation, framing, error correction, buffering and software stack choices
remain open. Use the validation results to guide those decisions.

## Planned deliverables

### Tape data qualification

One physical TDK B-60 Side A read returned the complete sealed file at 23.43757 kb/s with offline S16 recovery. The next gate is three independently recorded writes across at least two tapes with the receiver frozen in advance. The project will score ordered file equality, correction margin and elapsed rate on each read. A reproducible receiver package and a causal implementation are separate engineering milestones. [Bench evidence and next experiments](TDK-FULL-SIDE.md#next-experiments)

The five-layer Mozart recording now has a prospective exact read with frozen r1. Multi-write and multi-tape qualification remain open. [Repeat-read measurements](MOZART-SIDE-A.md#repeat-reads-of-the-same-recording)

### Live Tape

**The 40 s physical pilot decoded live to a software clock. Full-side wired playback remains under qualification.** On the Wagner edition, the full offline reconstruction matched the codec reference. A complete clocked replay of the saved ADC signal through the real HAT had 15.920 s of holds and three driver XRUNs. [Side B validation](WAGNER-SIDE-B.md) The [paced WAV receiver](NATIVE-BENCH.md#file-only-prototypes) emits audio before EOF. The target is to read cassette audio continuously in real time through
demodulation, error correction and reordering, EnCodec decoding and audio output
while the tape runs. Begin playback without waiting for a full recording or file.

The user-selectable **Live Tape** mode, also labelled **0% additional buffering**,
means zero deliberate startup reserve. Output starts as soon as the first
verified, decodable audio is ready. Required packet and FEC buffering, codec
buffering and audio-device buffering remain, so this is not zero latency.
Retain buffered playback as an option. The workhorse and Cubie have completed the full-side file replay with a 24 s startup reserve and zero inserted silence. The native writer on Cubie completed all 173,591 writes within 10 ms in the full-side qualification. Its worst write finished 4.756 ms after the scheduled start, and receiver lag peaked at 20.712 s. The next hardware gate is the separately authorized wired test. [Measured full-side file replays](MOZART-SIDE-A.md#progress-toward-playback-at-tape-speed)

Candidate presets are **Low latency** at about 2 seconds, **Balanced** at about
5 seconds and **Protected** at about 24 seconds of deliberate startup reserve.
These are proposals to validate, not new defaults or continuity promises.
Less reserve starts music sooner but leaves less protection against dropouts
and side changes. Live Tape can pause during those interruptions and while
reacquiring usable data. More reserve delays startup and may bridge interruptions,
but it cannot guarantee gapless playback.

- [ ] Evaluate lower-latency packet ordering and interleaving while retaining
  error correction, integrity checks and correct audio order.
- [ ] Test virtual cassette traces first, including dropouts, damaged packets
  and side changes, with live and buffered settings.
- [x] Test actual A733 cassette input with MIC ULTRA+ on a short live pilot.
- [ ] Sustain full-side physical wired playback and verify the terminal, continuity and correction margin. [Wagner evidence](WAGNER-SIDE-B.md)
- [ ] Compare first-audio latency, gaps, underruns and recovery for live and
  buffered playback. Keep hardware measurements separate from virtual results
  and estimates before choosing presets or defaults.
