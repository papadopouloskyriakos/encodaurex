# Device profiles

Run `python3 tools/decks/deck.py show aurex` or `show kx-10` to see the selected settings. Both profiles prepare a 48 kHz stereo WAV for recording and receive an independently captured WAV. The commands operate on files. A new master gets a fresh edition number, recorded in `master.json`. Use that number when receiving the recording. All output directories must be new.

| Device | Recording path | Music and modem defaults |
| --- | --- | --- |
| Toshiba AUREX AX-W10C | DC bias, permanent-magnet erase | 20-book stereo RVQ, Cross9 stereo 16-QAM, 1 kHz timing tone, nine-group erasure repair |
| Yamaha KX-10 | High-frequency AC bias, Dolby HX Pro and separate erase head | 16 kb/s stereo Opus, S16-7 stereo 16-QAM at 6 kHz, 1.2 kHz timing tone, row-level error correction and one-group erasure repair |

The AUREX defaults use the modulation, five-layer music layout and receiver of the measured Mozart edition. New masters size their allocations to the input programme. That historical write carried 34.999 kb/s of ordered transport bytes during active modulation and 29.695 kb/s across the 30-minute master. Music, row indexes and padding all contribute to those transport rates. [AUREX measurements](../../docs/MOZART-SIDE-A.md)

On the Yamaha, the bias oscillator and HX Pro operate inside the deck. The modem sets its own symbol clock, carrier, pilot and output level. For rate trials, select one of the wire modes shown by `master --help` and supply the same mode to the receiver. Each mode uses its own checked wire identity. `--peak` sets the digital peak as a fraction of full scale. `--bitrate` selects the Opus bitrate for new music. The rate recorded in the receipt charges the actual encoded file size, padding, training and parity. The whole-master figure also charges the leader and tail. Physical qualification requires an independent replay.

## What crossed the tape

On TDK Side A the Yamaha receiver recovered the same 22,014-byte Vorbis file from two distinct S16-7 transmissions in an input-only replay. Both decoded to the original 384,000 stereo PCM frames. A wider timing-pilot filter and a phase estimate shared between the stereo tracks recovered the faster bursts. These figures use the duration of each received burst.

| Yamaha transmission | Verified music file, kb/s | Ordered transport, kb/s |
| --- | ---: | ---: |
| S16 control | 21.88 | 24.87 |
| S16-7, digital peak 0.81 | 31.41 | 35.71 |
| S16-7, digital peak 0.48 | 31.46 | 35.76 |

The two S16-7 bursts came from one write. On a subsequent independent write the receiver recovered zero complete files across 18 transmissions. S16-7 is the experimental Yamaha default. Use `--mode s16` for a recording made with the slower S16 format. The archive supports a short-burst result and leaves the repeatable 40 kb/s music-file target open.

In Yamaha receive receipts, `measured_burst_kbps` counts the bytes in the verified music file. `measured_transport_burst_kbps` includes the file declarations and group padding. Both charge the elapsed time occupied by parity, training and pilots. `capture_payload_kbps` charges the whole supplied capture, so cropping a recording changes that last rate. The AUREX's 34.999 kb/s likewise counts ordered transport bytes during active modulation.

## Master and recover music

Install NumPy, SciPy and FFmpeg with libopus. The AUREX PCM encoder additionally uses upstream EnCodec, PyTorch, the official 48 kHz weights and the four extension codebooks. It checks both model files against the published digests. To use an existing time-major 20-book archive, pass `--tokens` and the NPZ as input. It needs `codes`, `scales` and scalar `samples`. Supply the [prepared FP32 decoder](../cross9/PLAYER.md) to render recovered AUREX audio.

```sh
python3 tools/decks/deck.py master aurex music.wav aurex-master --stock "$stock" --extension "$extension"
python3 tools/decks/deck.py receive aurex capture.wav aurex-read --edition "$edition" --model "$model"

python3 tools/decks/deck.py master kx-10 music.wav yamaha-master
python3 tools/decks/deck.py receive kx-10 capture.wav yamaha-read --edition "$edition"
```

The Yamaha receiver verifies the opening and closing declarations, all source groups and the file digest before exporting `recovered.ogg` and decoded `audio.wav`. It also accepts the independently framed Vorbis test editions. The AUREX receiver checks both protected ends, the ordered transport digest, indexed rows and programme length. Without a decoder model it saves the verified group files. A successful receive writes `receive.json`.
