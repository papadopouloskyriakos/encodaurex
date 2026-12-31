# Music Assistant tape deck bridge

Connect KX-10 LINE OUT L/R to the ULTRA V3 stereo line input. Select the
deck’s TAPE monitor when listening to a cassette. Music Assistant’s **Tape Deck**
provider takes the base URL `http://<Cubie-LAN-address>:8474` and a bearer
token. Enter the URL without a path. Select the player that should receive the
cassette in Music Assistant.

Cubie captures the native 48 kHz stereo input continuously. Each signed
little-endian 32-bit ALSA sample contributes its high 16 bits to the network
stream. Cubie sends 20 ms packets so Music Assistant's 100 ms idle timer has
room for scheduling jitter. The level detector measures 100 ms windows.
Channels stay interleaved. Every listener receives the same live input,
including during tape stops. This path has no codec, modem or tape decoder.

## Install on the configured Cubie

The service uses the existing ULTRA V3 bench account, hardware guard,
LAN configuration, PipeWire user bus and StickS3 firmware. The USB path
comes from the bench user's `~/.config/encodaurex/sticks3.port`.
Install the Debian runtime dependencies on the board and run the installer
from a verified release checkout or its Git archive. Supply the full commit ID
when installing from an archive.

```sh
sudo apt-get install --no-install-recommends python3-aiohttp python3-serial alsa-utils pipewire-bin
sudo tools/tape-bridge/install "$(git rev-parse HEAD)"
sudo systemctl status encodaurex-tape-bridge.service
sudo cat /etc/encodaurex-tape-bridge/token
```

The installer enables systemd lingering for the bench account so its PipeWire
user bus survives logout and starts at boot. It creates a root-only token once.
systemd passes the token to the service
with `LoadCredential`. Use it only on the trusted LAN. The service binds the
specific `BENCH_LAN_IP` in `/etc/encodaurex-lan/network`. It runs separately
from the bench console. Set any of the following in
`/etc/encodaurex-tape-bridge/settings` and restart the bridge to apply changes.

| Setting | Default | Meaning |
| --- | ---: | --- |
| `BRIDGE_THRESHOLD_DBFS` | −45 | Stereo RMS threshold in dBFS |
| `BRIDGE_ON_SECONDS` | 3 | Uninterrupted time above threshold before programme starts |
| `BRIDGE_OFF_SECONDS` | 20 | Uninterrupted time below threshold before programme ends |
| `BRIDGE_STREAM_GAIN_DB` | 0 | Boost the outgoing cassette audio by 0–24 dB. The level meter and detector always use the original input. |

Unity gain preserves every captured 16-bit sample. For a quiet tape, measure
its loudest passage before applying gain. Peaks above full scale will clip.

Each deployment retains its source under
`/usr/local/libexec/encodaurex-tape-bridge/releases/<commit>`. To roll back,
rerun the installer from the earlier verified source with its commit. To
decommission the listener, run
`sudo systemctl disable --now encodaurex-tape-bridge.service`. If lingering
was previously off and no other headless audio job needs it, run
`sudo loginctl disable-linger <bench-user>` to restore that setting.

## HTTP v1

All endpoints require `Authorization: Bearer <token>`. A missing or invalid
credential returns 401.

| Request | Response |
| --- | --- |
| `GET /v1/state` | Current `audio_present`, `level_dbfs`, `transport`, `busy`, `sample_rate` and `channels` as JSON |
| `GET /v1/events` | SSE with the initial state, each state change and a keepalive comment at least every 15 s |
| `GET /v1/stream` | Endless raw s16le stereo PCM at 48 kHz, or 503 while busy |
| `POST /v1/transport/{key}` | Empty request body. 202 with `{"sent":true}` after an acknowledged transmission, or `{"sent":false}` if unconfirmed. Busy or concurrent presses return 409. Unknown keys return 404. |

Keys are exactly `play`, `stop`, `rewind` and `fast-forward`. Each accepted
command offers its fixed NEC frame and issues at most one USB PRESS. An
acknowledgement confirms transmission at the StickS3. The deck provides no
position or motion feedback. Transport starts at `unknown` after a restart and
shows the most recently acknowledged key.

## Foreground bench and tape work

Opening the existing guard lock breaks the bridge’s Linux file lease. The
foreground open waits while the bridge ends its capture, restores and verifies
all 63 mixer settings, and releases the Audio1 reservation and guard lock.
The foreground caller can then take its usual nonblocking flock on the first
attempt. While the foreground owner holds the guard, the bridge reports busy.
Listeners receive fresh audio when they reconnect after that job releases it.
The independent bench watchdog also covers bridge mixer changes and is renewed
during long listening sessions.

For a compound board job that sends IR before opening the ADC, or closes the
ADC between passes, wrap the **whole job** so those intervals retain foreground
priority too. Run as the bench user.

```sh
/usr/local/libexec/encodaurex-tape-bridge/current/tools/tape-bridge/foreground COMMAND [ARG ...]
```

The wrapper holds an extra open descriptor on the same guard inode. Each
hardware step still takes its normal exclusive flock and watchdog ticket.
A controller spanning several SSH sessions can keep one wrapper process
alive on the board from before the first transport command until after the
final STOP. Releasing the descriptor lets the bridge resume automatically.

## Host verification

On Linux with file lease support, install `python3-aiohttp` and
`python3-serial`, then run the following from the repository root.

```sh
python3 -m unittest discover -s tests -p test_tape_bridge.py -v
```

The suite passes clocked stereo samples through the HTTP service, invokes the
production StickS3 sender on a simulated USB PTY, and races a foreground
opener against the real guard-lock implementation. It requires no deck.
