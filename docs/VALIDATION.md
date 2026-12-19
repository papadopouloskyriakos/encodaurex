# Initial validation

Run these checks in order. Record the device models and revisions, board and audio
driver, operating system and kernel, sample format and rate, channel routing,
levels, cassette type and test duration. Mark untested items as untested. Keep raw
audio and captures outside tracked files. Publish concise measurement summaries.

The modem and virtual cassette already have [software measurements](SOFTWARE-RESULTS.md).
The [A733 playback profile](PLAYBACK.md) has separate NPU and HDMI PCM results.
Neither replaces the physical input checks below. The
[MIC ULTRA+ overlay candidate](../hardware/cubie-a7z/README.md) is not installed
and remains unvalidated on physical hardware.

1. **Confirm the hardware path.** Check the exact identities and driver support of
   the intended devices. Verify that the interface captures two independent line
   input channels. Check for mono capture, duplicate channels and playback-only
   devices.
   Check cable wiring and signal levels. Confirm the transport can record both
   channels and play them back through the intended capture path. These checks
   establish whether the proposed setup can support the experiment at all.

2. **Measure stereo loopback without tape.** Send a signal on the left channel
   alone, then the right, then both. Measure channel separation in dB, level,
   noise, clipping, sample loss and rate stability at the intended settings. This
   exposes routing and capture faults and provides a baseline for tape tests.

3. **Check framing and recovery with known data.** Use the software modem with
   a repeatable data sequence in physical loopback. Introduce damaged and missing
   sections to test synchronization, integrity checks, frame order and correction.
   Measure framing and correction overhead separately, corrected and rejected
   frames, and time to regain synchronization. Compare accepted data with the
   original to confirm correct recovery.

4. **Record and replay C60.** Use known data on both channels and measure each
   channel and their combined result over repeated runs, including full sides.
   Record raw errors where measurable, corrected and rejected frames, dropout
   counts and durations, and synchronization recovery time. State the number of
   bits or frames checked with each error rate. Report net valid throughput over
   elapsed time, both in short windows and over the full run, including gaps.
   Count unique, correctly recovered compressed payload bits per second. Exclude
   framing, correction data and duplicates. This shows how tape affects data
   recovery and reveals long interruptions hidden by an average gross rate.

5. **Measure decoding and buffering.** Try stereo EnCodec at the candidate
   6 kbit/s setting on the intended board. Compare decoding wall time with the
   duration of sound produced, and record CPU load, memory use and sustained
   real-time headroom. Feed verified tape data into the buffer and record startup
   delay, minimum and maximum fill, underruns and recovery. Compare net valid
   throughput with actual compressed data consumption over time. Measure buffer
   behavior and any audible gap during a real cassette flip, including the time
   needed to regain synchronization. Check decoded sound for continuity and
   audible defects. Use listening checks alongside data recovery measurements to
   assess sound quality.

6. **Validate C90 separately.** Repeat the tape, decoding and buffer checks with
   C90. Keep its results separate from C60. Establish capacity, reliability and
   playback behavior for each cassette length through its own measurements.

Use the results to judge feasibility and choose the next experiment. Measure usable
music capacity and continuity of playback directly.
