# Native tape bench

The C++20 bench runs without a Python interpreter. The Python tools remain
the independent compatibility reference. The [guarded native NPU player](PLAYBACK.md#native-c20-worker)
is a separate foreground application. Do not change its selected release
on the strength of a bench file test or a cable result.

## Build and rehearse

Install CMake, a C++20 compiler and the development packages for zlib, OpenSSL,
ALSA, cpp-httplib and nlohmann-json. Use a private install prefix.

```sh
cmake -S . -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel 2
cmake --install build/native --prefix "$PWD/build/install"
bench="$PWD/build/install/bin/encodaurex"
run=$(mktemp -d)
"$bench" trial prepare "$run/trial.wav"
"$bench" trial analyze "$run/trial.wav" --report "$run/rehearsal.json"
"$bench" console "$run/owner.key" 8473
```

Open `http://127.0.0.1:8473` and enter the contents of the private owner key
in your browser. For a remote console forward the **same** port over owner
SSH or use the [optional LAN HTTPS listener](#lan-access). Do not expose
the console to the internet or include the key in the URL.
The browser needs no external assets. Refreshing does not restart a job.
The console keeps the latest job in memory. Save music files before the
next job. C60 takes have a separate persistent archive. The browser also
keeps a short trial journal for the current tab.
The Player tab plays into the browser, not the HAT. Input files are
never accepted as proof of physical tape. Raw media is not kept in Git.

The native CLI supports v1 and v2 encode/decode, v2 scan, calibration,
deterministic original music, speed simulation and impairment. Use
`codec inspect` on an ECDC file and `player split INPUT.ecdc A.wav B.wav`
or `player recover B.wav A.wav OUTPUT.ecdc` for two self-identifying sides.
For optional CPU decode supply a matching ONNX Runtime SDK include directory
with `-DENCODAUREX_ORT_INCLUDE_DIR=...` and set `ENCODAUREX_ORT_LIBRARY` to
the absolute path of your trusted native ONNX Runtime library. Use
`cpu decode INPUT.ecdc OUTPUT.wav --model MODEL_DIR` or `cpu stream` with
the same input and model and no output path. Pipe PCM only from stdout.
The prepared model and weights are not distributed in the source repository.

## Use the control room

**Trial** shows the selected signal route before you run anything. **Setup guide**
explains the connections and manual steps for that route. Opening a guide or
switching views never starts a job. Physical actions still need confirmation.

**Results** shows the latest trial report returned by the bench. **Levels**
shows the measured tone RMS for each channel. **Trace** shows the stereo
capture envelope from start to finish. Neither is a live input monitor.
On a phone, open **Signal inspector** to see these without leaving the controls.

For a cable loop, cassette replay or imported WAV, choose **Save capture WAV**
beside **Export JSON**. The WAV is the original untrimmed recording, not the
reference signal or a reconstruction. A failed decode does not discard it.
If a complete WAV survives but no report was produced, only the WAV is
available. Reimport a saved file with **Trial → Import a captured WAV**.
Its new report is labelled **Imported WAV**, not physical tape evidence.

The latest-job download expires at the next job or console restart. For a
cassette attempt, **Trial → Take archive** keeps the original untrimmed WAV
even after a failed decode or a controlled stop with samples. It also keeps
the stimulus, expected payload, side, guarded HAT output setting, operator's
deck playback volume and separate reports. A stopped or timed-out job does
not earn a pass. Simulation and sending a signal do not produce captures.

**Journal** keeps the last 12 completed trial reports observed in this tab,
including analyzed failures. Filter by source, add a short note, compare two
reports or export a single entry with its note and original JSON. Jobs that
produced no analyzer report do not create an entry. The inspector follows the
selected entry in Journal. A dash means unavailable, not zero. Archive useful
entries before locking or closing the tab. **Lock tab** forgets the key and
the local journal. It does not stop an ongoing job or delete the Cubie's
latest result. Signing in again can retrieve that result.

## Work with music

Select **Player**. **Master a WAV** accepts a 48 kHz stereo PCM clip up to
12 seconds. **Use stereo sample** supplies a one-second 48 kHz WAV with a
440 Hz tone on the left followed by 660 Hz on the right. Selecting it neither
uploads nor plays it. Choose 3 or 6 kbit/s and save the two side WAVs. To check them,
select **Recover two side WAVs** and choose both files together in either
order. Save the reconstructed WAV, compressed file or report before starting
another job. **Listen to an ECDC file** decodes on the bench and plays in the
browser. An imported file or simulated flip is never reported as tape evidence.

The native CLI supports longer offline trials. `encoder` and `decoder` below
are trusted private model directories. The [native workstation exporter](CPP-PORT.md)
prepares both from the verified checkpoint. The separate Python implementation
is an independent reference. No Python, PyTorch or network model download is
needed for native music jobs on the Cubie.

```sh
"$tools/bin/encodaurex-export" encoder "$ea_weights" "$encoder" "$ort_library"
"$tools/bin/encodaurex-export" decoder "$ea_weights" "$decoder" "$ort_library"
"$bench" player record input.wav "$run/master" --encoder "$encoder" --model "$decoder" --bandwidth 6
"$bench" player replay "$run/master/side-b.wav" "$run/master/side-a.wav" "$run/receiver" --model "$decoder"
cmp "$run/master/clean-codec.wav" "$run/receiver/reconstructed.wav"
"$bench" player demo "$run/demo" --seconds 80 --encoder "$encoder" --model "$decoder"
```

`record` accepts up to 120 seconds. The output directory must be new. A
failed recovery publishes no result. The timing report models bounded queues
from verified packet arrival times and measured decoder times. The default
flip is 10 seconds and the reserve is the shorter of 18 seconds and the clip.
An exact reconstruction is not necessarily a continuous flip. An 80-second
virtual demonstration is not evidence of 80 seconds of sustained hardware playback.

Install the private graphs under `models/encoder` and `models/decoder` in the
console prefix. The matching library may be installed as
`runtime/libonnxruntime.so.1.32.0`. Without the models the trial remains usable.
On the Cubie the native CPU music worker uses one little core, not VIPLite.
A separate process checks all eight thermal zones before launch and throughout
inference. Admission requires three readings at or below 59 °C. A missing
sensor, a reading at 68 °C or the ten-minute runtime limit stops the job.
No clock, governor or mixer change is made by a virtual music job.

## Measured before the first cassette

On 23 December 2026 a browser-operated Cubie A7Z trial played the reference
through the ULTRA V3 headphone jack and captured its physical line input.
All 4,097 bytes matched with normal channel order, zero repairs, zero
missing packets and zero clipped samples. Raw solo-tone levels were about
−49.5 and −49.7 dBFS RMS. All 63 mixer controls returned to their previous
values. A separate unattended watchdog expiry restored the baseline without
an attached console. These are cable and rollback results, not tape results.

On one separate Cubie file decode the native modem took 0.102 s elapsed
and 0.054 s CPU with 10,536 KiB peak RSS. Python took 0.797 s elapsed
and 0.647 s CPU with 20,412 KiB peak RSS on the same 4,097-byte payload.
Both digests matched. Times include process startup. A single short run is
not a sustained playback, temperature or latency benchmark.

The system service binds to loopback only. Its key is in
`/var/lib/encodaurex-bench/owner.key` on the Cubie and is readable only by
the owner. Forward local port 8473 to the same loopback port on the Cubie.
The separate `bench-current` link selects the web bench. It does not select
the existing NPU player. Stopping `encodaurex-bench.service` disables the
web interface. The guard is a separate unprivileged system service. Never
stop the guard or change the release while its `armed` file exists.

## LAN access

Open `https://<Cubie LAN name or IPv4 address>:8473` and enter the same
owner key. The sign-in page is visible on the selected subnet. Operations,
reports and media still require the key. A browser that does not trust
the TLS certificate will warn. Verify the SHA-256 certificate fingerprint
over trusted SSH before entering the key. Never enter it over plain LAN HTTP.

The optional `encodaurex-lan.service` runs a dedicated HAProxy instance.
It listens only on the configured LAN IPv4 address, checks the client subnet
and accepts only the configured host and matching HTTPS origin. The existing
loopback service and SSH tunnel remain available independently. No router
port forwarding, public proxy, audio restart or firewall change is needed.

For a new installation, use the [proxy configuration](../hardware/cubie-a7z/ultra-v3/encodaurex-lan.cfg)
with HAProxy 3 and the [systemd unit](../hardware/cubie-a7z/ultra-v3/encodaurex-lan.service).
Install the configuration as `/etc/encodaurex-lan/proxy.cfg`. In the adjacent
`network` file set `BENCH_LAN_IP` to one private IPv4 address on the Cubie,
`BENCH_LAN_CIDR` to its actual LAN subnet and `BENCH_LAN_NAME` to its local
DNS name. Reserve the address in DHCP or update these settings if it changes.
Install a root-only `tls.pem` containing the certificate chain and private key
for that name and IP. Keep a public copy of the leaf as `console.crt` for
fingerprint verification. The proxy receives only its own TLS credential and
does not need the owner key. Restart it after certificate renewal. To restore
SSH-only access, run `sudo systemctl disable --now encodaurex-lan.service`.

### Optional Nginx Proxy Manager host

To serve the same console on a named HTTPS origin on port 443, add both
`BENCH_PROXY_NAME` (just the DNS name) and `BENCH_PROXY_IP` (the proxy's
single LAN source IPv4 address) to `/etc/encodaurex-lan/network`. Restart
only `encodaurex-lan.service`. The new host is accepted only from that
peer inside the existing LAN subnet. Forwarded IP headers are not used.
Omitting both settings keeps the direct LAN hosts alone on the allowlist.

In Nginx Proxy Manager, use that domain, forward over **https** to the
Cubie's LAN name on **8473**, and enable **Force SSL** with a certificate
for the browser-facing name. Set an access list for the intended LAN or VPN
clients. Preserve the browser's Host, Origin and Authorization headers.
Do not inject the owner key or replace Origin. Disable asset caching. For
WAV imports set `client_max_body_size 47m` and allow a 120-second upstream
timeout. No WebSocket upgrade or extra public port is needed.

Verify upstream TLS with `proxy_ssl_verify on`, `proxy_ssl_server_name on`,
`proxy_ssl_name` set to the Cubie's LAN certificate name and
`proxy_ssl_trusted_certificate` pointing to a read-only copy of its trusted
certificate in the proxy container. Never copy the Cubie's private key.
The new browser origin needs its own tab sign-in with the same owner key.
To remove proxy support, remove the two settings and restart the LAN unit.

## First C60

1. Select **Simulation** first. A clean rehearsal must return 4,097 of 4,097
   bytes with no repair. Its receipt is marked Simulation, not Tape.
2. A physical job requires the supported ULTRA V3 configuration and an active
   independent system watchdog. Keep other audio clients off the HAT. Do not
   force a busy device, lift the thermal protections or enable input monitoring.
3. Turn Surround off. Fit a blank recordable C60, clear the leader and connect
   HAT headphone out to deck AUX in. Select **Record to cassette** and choose
   the side. Press Record fully on the deck, then send the signal. Each send
   creates a new 128-bit take ID inside the 4,097 bytes. Cable and simulation
   keep their original fixed reference. **Signal sent** is not tape evidence.
4. **Stop → Rewind → Stop.** Disconnect the recording cable. Connect deck
   headphone out to HAT line-in. Enter the deck volume as a knob position,
   not the HAT output level. Start replay capture and wait for **Capture armed**
   before pressing Play. Allow for the recorded leader within the 20-second
   start-tone window. Capture ends after the end tone plus half a second or
   at the 32-second hard limit. Stop the deck. The independent 40-second I/O
   guard is unchanged. Use **Take archive → Use for replay** after a restart.
5. Check channel order, clipping, speed difference, repairs, missing packets
   and byte equality. Save both the capture WAV and its matching JSON before
   the next trial, especially after a failed decode. A clean pass is not the
   same as a corrected pass. An unrecoverable or ambiguous capture fails. A
   passing short trial does not establish full-side capacity or side-flip continuity.

The analyzer accepts uncompressed 48 kHz stereo 16- or 32-bit PCM WAVs
between 5 and 120 seconds. It looks for measured channel tones and an end
marker. The end tone must have the expected duration at the measured speed
and the capture must continue for at least 30 ms beyond its expected end.
The analyzer estimates speed relative to the generated trial and reports raw
levels before gain correction. Only the selected modem span is decoded.
The mandatory v2 end record, parity, digest and final known-byte comparison
remain independent checks. A missing field on failure is unknown, not zero.

### Reopen a take

In **Trial → Take archive**, choose the recording and the replay attempt.
**Save WAV** returns the received bytes unchanged. **Reanalyze** appends a
report. **Combine** uses two different attempts of the selected take. Both
must contain matching verified start and end records, normal routing and
no clipping. The receiver combines CRC-checked packets, rejects conflicts,
checks parity and the final digest and compares every decoded byte. It does
not fill gaps from the expected file. A combined pass does not change either
original verdict. Its report names both attempts and the recovered binary.
**Trace → Events** gives times from the start of the original recording.
Missing-packet spans are estimates. Clipping, tone windows and channel-level
dropouts are observations.

The owner-only `takes/` directory lives beside the service key. New work is
refused before arming if it would exceed 1 GiB of archive space or leave less
than 512 MiB free. No automatic deletion or replacement occurs. To reclaim
space, stop the service and move complete take directories to private storage.
The archive includes raw audio. Do not put it or the owner key in Git. To
rehearse with no hardware, open **File-only rehearsal**, create a take, save
its stimulus and analyze it against that take. The source remains **Imported
WAV**, even on an exact match. Normal WAV imports outside the archive still
check the fixed cable reference.

### File-only prototypes

To try the paced Live Tape receiver, use a whole ECDC file in a single native
v2 carrier. This prototype does not open ALSA or operate the two-sided deck.

```sh
"$bench" encode --format v2 clean.ecdc music-carrier.wav
cat music-carrier.wav | "$bench" player live --model "$decoder" > live.pcm 2> live.json
"$bench" fingerbot dry-run record lost
```

Live Tape reads canonical 48 kHz stereo PCM16 WAV from stdin, up to 120 s.
It emits stereo PCM16 to stdout as contiguous verified blocks become decodable,
without seeking or waiting for EOF. Streaming PCM is provisional until final
integrity passes. The receipt measures first PCM, first sound at or above 32
PCM counts, output-buffer gaps and parity recovery. These are software sink
timings, not measured loudspeaker latency. A truncated stream exits nonzero
even if provisional audio was emitted.

The Fingerbot dry run accepts `record`, `stop`, `rewind` or `play` and a
`delayed`, `duplicate`, `late` or `lost` simulated acknowledgement. The receipt
counts one transmission and never confirms mechanical movement. A timeout is
unknown, not a request to press again. There is no Zigbee connection. Keep
Stop accessible and use manual buttons for the first test.

## Repeat the software gates

```sh
ENCODAUREX_NATIVE="$bench" python3 tests/native_bench_gate.py -v
python3 tests/native_browser_gate.py http://127.0.0.1:8473 "$run/owner.key" "$run/screens"
python3 tests/control_room_browser_gate.py http://127.0.0.1:8473 "$run/owner.key"
python3 tests/capture_browser_gate.py http://127.0.0.1:8473 "$run/owner.key"
```

The native gate needs NumPy. The browser gates need Playwright and Chromium.
None opens a hardware device by default. Add `--physical` to the native browser gate only for a
guarded Cubie with the cable already connected. The Python test tools are
not dependencies of the deployed console.

To verify the music path, run these from the checkout with the verified
graphs, matching CPU library and local reference environment.

```sh
PYTHONPATH=. "$ea_python" tests/native_music_gate.py "$bench" "$ea_weights" "$encoder" "$decoder"
python3 tests/native_music_browser_gate.py http://127.0.0.1:8473 "$run/owner.key" one-second-stereo.wav
```

Both rates passed eight input lengths on the workstation. All compared codes
matched the official encoder. Reconstructed waveforms differed by at most one
16-bit PCM count. The 80-second virtual trial transported 60,992 bytes exactly
with one repaired block per side. The modeled 10-second flip was continuous.
The low-reserve negative control reported an underrun. No deck was used.
