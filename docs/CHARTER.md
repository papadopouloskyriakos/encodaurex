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
