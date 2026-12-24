"use strict";
const el = (id) => document.getElementById(id),
  views = ["trial", "player", "results", "journal"];
let key = sessionStorage.getItem("ea-owner") || "",
  state = {},
  view = "trial",
  metricPage = 0,
  lastSequence = -1,
  lastRecording = -1,
  pendingAction = "",
  pendingTake = "",
  polling = false,
  stateEpoch = 0,
  online = false,
  submitting = false,
  display = "levels";
const isBusy = () => ["running", "stopping"].includes(state.phase);
const copy = {
  simulate: [
    "Rehearse the signal",
    "Decode the 4,097-byte reference before connecting a cable or cassette. No audio leaves the bench.",
    "Run rehearsal",
  ],
  import: [
    "Inspect a recording",
    "Choose an untrimmed 48 kHz stereo WAV. An imported file does not establish its physical source.",
    "Analyze WAV",
  ],
  cable: [
    "Loop the two HAT jacks",
    "Connect headphone out to line-in with a stereo cable. The speakers stay muted.",
    "Run cable trial",
  ],
  record: [
    "Record the test signal",
    "Connect the HAT headphone output to the deck AUX input. Press Record on the C60 before starting.",
    "Send to deck",
  ],
  replay: [
    "Rewind, then play",
    "Stop → Rewind → Stop. Disconnect AUX in. Connect the deck headphone output to HAT line-in. Start capture, then press Play on the deck.",
    "Capture replay",
  ],
};
const setText = (id, value) => {
  el(id).textContent = value;
};
function showView(next) {
  view = next;
  views.forEach((name, idx) => {
    el(name).hidden = name !== view;
    let tab = document.querySelector(`[data-view="${name}"]`);
    if (name === view) {
      tab.setAttribute("aria-current", "page");
      setText("kicker", `WORKBENCH / 0${idx + 1}`);
    } else tab.removeAttribute("aria-current");
  });
  setText(
    "title",
    {
      trial: "Tape trial",
      player: "Music player",
      results: "Trial results",
      journal: "Run journal",
    }[view]
  );
  if (view === "journal") renderJournal();
  updateInspector();
}
document
  .querySelectorAll("[data-view]")
  .forEach((button) => (button.onclick = () => showView(button.dataset.view)));
async function api(path, options = {}) {
  const response = await fetch("/api/" + path, {
    ...options,
    headers: { Authorization: "Bearer " + key, ...options.headers },
  });
  if (response.status === 401) {
    online = false;
    state = {};
    entries = [];
    sessionStorage.removeItem("ea-journal");
    sessionStorage.removeItem("ea-last-receipt");
    clearAudio();
    key = "";
    sessionStorage.removeItem("ea-owner");
    if (!el("access").open) el("access").showModal();
    throw Error("Owner key required.");
  }
  if (!response.ok) {
    let reason = "Request failed (" + response.status + ").";
    try {
      reason = (await response.json()).error || reason;
    } catch {}
    throw Error(reason);
  }
  return response;
}
function meter() {
  el("eventLog").hidden =
    display !== "trace" || !inspectorReport()?.events?.length;
  const canvas = el("meters"),
    rect = canvas.getBoundingClientRect(),
    scale = devicePixelRatio || 1;
  if (!rect.width || !rect.height) return;
  canvas.width = Math.round(rect.width * scale);
  canvas.height = Math.round(rect.height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const w = rect.width,
    h = rect.height,
    left = 26,
    right = w - 15,
    report = inspectorReport(),
    levels = report?.tone_dbfs || null;
  ctx.font = "10px monospace";
  ctx.fillStyle = "#b0c0c1";
  ctx.textAlign = "center";
  if (display === "trace") {
    const envelope = report?.envelope_dbfs;
    for (const side of [0, 1]) {
      const top = (side * h) / 2 + 5,
        bottom = top + h / 2 - 11;
      ctx.fillStyle = "#b5c3bc";
      ctx.fillText(side ? "R" : "L", 8, (top + bottom) / 2 + 3);
      ctx.fillStyle = "#20383e";
      ctx.fillRect(left, top, right - left, bottom - top);
      if (!envelope?.length) continue;
      ctx.strokeStyle = side ? "#ffb24c" : "#82d1c0";
      ctx.lineWidth = 2;
      ctx.beginPath();
      envelope.forEach((pair, index) => {
        const x =
          left + (index * (right - left)) / Math.max(1, envelope.length - 1);
        const y =
          top - (Math.max(-90, Math.min(0, pair[side])) * (bottom - top)) / 90;
        if (index) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
      });
      ctx.stroke();
      for (const event of report?.events || []) {
        const onRight = event.label.startsWith("Right"),
          onLeft = event.label.startsWith("Left");
        if ((onRight && !side) || (onLeft && side)) continue;
        const unit = (right - left) / report.duration_seconds;
        ctx.fillStyle = /tone/i.test(event.label)
          ? "#82d1c0"
          : event.estimated
          ? "#ffb24c"
          : "#fa7767";
        ctx.fillRect(
          left + event.start * unit,
          bottom - 4,
          Math.max(2, (event.end - event.start) * unit),
          4
        );
      }
    }
    setText(
      "meterlabel",
      envelope?.length ? "L / R ENVELOPE · −90 TO 0 dBFS" : "NO TRACE"
    );
    canvas.setAttribute(
      "aria-label",
      envelope?.length
        ? `Stereo capture envelope, ${envelope.length} time bins per channel, from start to end.`
        : "No captured trace yet"
    );
    return;
  }
  for (let db = -72; db <= 0; db += 12) {
    let x = left + ((db + 72) / 72) * (right - left);
    ctx.fillText(String(db), x, h * 0.2);
    ctx.fillStyle = "#38515b";
    ctx.fillRect(x, h * 0.24, 1, h * 0.57);
    ctx.fillStyle = "#b0c0c1";
  }
  for (let side = 0; side < 2; side++) {
    const y = h * (side ? 0.66 : 0.38),
      cells = 48,
      width = (right - left) / cells;
    ctx.textAlign = "left";
    ctx.fillText(side ? "R" : "L", 2, y + 8);
    for (let cell = 0; cell < cells; cell++) {
      ctx.fillStyle =
        levels && -72 + (72 * (cell + 1)) / cells <= levels[side]
          ? cell > 44
            ? "#ef6147"
            : "#69d2be"
          : "#29434c";
      ctx.fillRect(left + cell * width, y, Math.max(1, width - 2), h * 0.105);
    }
    ctx.fillStyle = "#b0c0c1";
  }
  setText(
    "meterlabel",
    levels
      ? `TONE RMS · L ${levels[0].toFixed(1)} / R ${levels[1].toFixed(1)}`
      : "NO MEASUREMENT"
  );
  canvas.setAttribute(
    "aria-label",
    levels
      ? `Measured left ${levels[0].toFixed(1)} and right ${levels[1].toFixed(
          1
        )} dBFS`
      : "No measured levels yet"
  );
}
new ResizeObserver(meter).observe(el("meters"));
const fmt = (value) =>
  value == null
    ? "—"
    : typeof value === "number"
    ? Number(value.toFixed(2)).toString()
    : String(value);
function render() {
  const busy = isBusy() || submitting;
  renderMusic(busy);
  const canReplay = state.replay_available === true;
  el("mode").querySelector('[value="replay"]').disabled = !canReplay;
  if (
    canReplay &&
    state.phase === "recorded" &&
    state.sequence !== lastRecording
  ) {
    lastRecording = state.sequence;
    el("mode").value = "replay";
  }
  let mode = el("mode").value;
  setText("routeFrom", setup[mode][0]);
  setText("routeTo", setup[mode][1]);
  const [title, hint, action] = copy[mode];
  setText("actionTitle", title);
  setText("hint", hint);
  setText("run", busy ? "Trial in progress…" : action);
  setText(
    "step",
    mode === "replay"
      ? "03 / REPLAY"
      : mode === "record"
      ? "02 / RECORD"
      : "01 / PREPARE"
  );
  el("file").hidden = mode !== "import";
  el("run").disabled =
    busy ||
    !online ||
    (mode === "import" && !el("file").files.length) ||
    (mode === "replay" && !canReplay) ||
    (["record", "replay", "cable"].includes(mode) && !state.hardware);
  el("mode").disabled = busy;
  el("stop").disabled = !online || !isBusy() || state.phase === "stopping";
  el("lock").disabled = !key;
  document.body.classList.toggle("connected", online);
  document.body.classList.toggle("working", online && isBusy());
  setText(
    "hatState",
    !online ? "Unknown" : state.hardware ? "ULTRA V3 detected" : "Not detected"
  );
  setText(
    "plateMode",
    !online ? "OFFLINE" : isBusy() ? "PROCESSING" : "STANDBY"
  );
  setText("linkstate", online ? "Owner connected" : "Not connected");
  let report = state.report;
  setText(
    "status",
    state.detail ||
      {
        ready: "Ready for a trial.",
        running:
          state.operation === "replay"
            ? state.listening
              ? "Capture armed. Press Play on the deck now."
              : "Opening line-in. Keep the deck stopped."
            : "Job running on the bench.",
        recorded: "Signal sent, not verified. Stop → Rewind → Stop.",
        stopping: "Stopping and restoring the bench…",
        stopped: "Job stopped.",
        complete:
          state.operation === "replay" && report?.exact_bytes
            ? "Capture saved. This tape replay matches the selected take."
            : "Job complete.",
        failed: report?.reason || "Trial did not pass.",
      }[state.phase] ||
      "Connect to the owner console."
  );
  setText(
    "verdict",
    report
      ? verdict(report)
      : state.capture_id
      ? "Capture without a report"
      : "No result yet"
  );
  setText(
    "resultsource",
    report || state.capture_id
      ? `EVIDENCE / ${state.source.toUpperCase()}`
      : "BENCH / REPORT"
  );
  setText(
    "summary",
    report
      ? (report.reason &&
          [
            report.reason,
            ...(report.events || [])
              .filter((event) => /dropout|clipping|routing/i.test(event.label))
              .slice(0, 2)
              .map((event) => `${event.label} at ${event.start.toFixed(2)} s`),
          ].join(" · ")) ||
          (report.exact_bytes
            ? "Every payload byte matches the reference."
            : "Data was not verified.")
      : state.capture_id
      ? "The bench retained the recording. This run has no analyzer verdict."
      : "Run or import a trial to inspect the measured evidence."
  );
  el("metrics").replaceChildren();
  if (report) {
    let rows = metricPage
      ? [
          [
            "Speed difference",
            report.speed_difference_percent == null
              ? null
              : fmt(report.speed_difference_percent) + "%",
          ],
          ["Missing packets", report.missing_packets?.length],
          ["Clipped samples", report.clipped_samples],
        ]
      : [
          ["Recovered bytes", report.recovered_bytes],
          ["Channel order", report.channel_order],
          ["Repaired blocks", report.repaired_blocks],
        ];
    for (const [label, value] of rows) {
      let dt = document.createElement("dt"),
        dd = document.createElement("dd");
      dt.textContent = label;
      dd.textContent = fmt(value);
      el("metrics").append(dt, dd);
    }
  }
  el("reporttools").hidden = !report && !state.capture_id;
  el("page").hidden = el("export").hidden = !report;
  renderCapture();
  setText("page", metricPage ? "Recovery metrics →" : "Signal metrics →");
  if (view === "journal") renderJournal();
  updateInspector();
}
function receiveState(next, navigate = true) {
  online = true;
  state = next;
  if (!state.report && !state.capture_id) resetReceipt();
  else if (state.sequence !== lastSequence) {
    if (state.report) remember();
    metricPage = 0;
    lastSequence = state.sequence;
    if (navigate && view === "trial") showView("results");
  }
  render();
}
async function refresh() {
  if (!key || polling) return;
  polling = true;
  const epoch = stateEpoch;
  try {
    const next = await (await api("state")).json();
    if (epoch !== stateEpoch) return;
    const changed = JSON.stringify(next) !== JSON.stringify(state);
    if (changed || !online) receiveState(next);
  } catch (error) {
    if (epoch !== stateEpoch) return;
    online = false;
    render();
    setText(
      "status",
      key ? "Bench unreachable. Waiting to reconnect…" : error.message
    );
  } finally {
    polling = false;
  }
}
el("unlock").onsubmit = async (event) => {
  event.preventDefault();
  key = el("key").value.trim();
  try {
    const next = await (await api("state")).json();
    sessionStorage.setItem("ea-owner", key);
    el("key").value = "";
    el("access").close();
    setText("authError", "");
    receiveState(next, false);
  } catch {
    setText(
      "authError",
      "That key did not connect. Check the owner key and try again."
    );
  }
};
el("access").addEventListener("cancel", (event) => event.preventDefault());
el("mode").onchange = render;
el("file").onchange = render;
async function job(action) {
  if (submitting || isBusy() || !online) return;
  submitting = true;
  stateEpoch++;
  try {
    el("run").disabled = true;
    const upload = action === "import" ? el("file").files[0] : null;
    if (upload && upload.size > 47 * 1024 * 1024)
      throw Error("Choose a capture no longer than 120 seconds.");
    let options = { method: "POST", headers: { "X-Bench-Arm": action } };
    if (action === "record" || action === "replay") {
      options.headers["X-C60-Checklist"] = action;
      options.headers["X-Tape-Side"] = el("tapeSide").value;
      options.headers["X-Take"] = pendingTake;
      options.headers["X-Deck-Level"] = encodeURIComponent(
        el("deckVolume").value.trim()
      ).slice(0, 64);
    }
    if (upload) options.body = upload;
    receiveState(await (await api("run/" + action, options)).json());
  } catch (error) {
    submitting = false;
    render();
    setText("status", error.message);
    return;
  }
  submitting = false;
  render();
}
el("run").onclick = () => {
  let action = el("mode").value;
  if (["cable", "record", "replay"].includes(action)) {
    pendingAction = action;
    pendingTake = state.selected_take || "";
    setText("armTitle", copy[action][0]);
    setText("armHint", copy[action][1]);
    const manual = action !== "cable",
      record = action === "record";
    el("manualSteps").hidden = el("manualSteps").disabled = !manual;
    el("checkSteps").replaceChildren(
      ...(manual ? setup[action].slice(2) : []).map((step) => {
        const item = document.createElement("li"),
          label = document.createElement("label"),
          check = document.createElement("input");
        check.type = "checkbox";
        check.required = true;
        label.append(check, " " + step);
        item.append(label);
        return item;
      })
    );
    el("sideField").hidden = !record;
    el("volumeField").hidden = record;
    el("deckVolume").required = manual && !record;
    setText(
      "armTake",
      record
        ? "HAT output is fixed at mixer step 103. Sending does not verify the tape."
        : `Take ${
            state.selected_take || "—"
          }. Press Play only after capture is armed.`
    );
    el("arm").returnValue = "";
    el("arm").showModal();
  } else job(action);
};
el("arm").onclose = () => {
  if (el("arm").returnValue === "confirm") job(pendingAction);
};
el("stop").onclick = async () => {
  try {
    stateEpoch++;
    receiveState(await (await api("stop", { method: "POST" })).json());
  } catch (error) {
    setText("status", error.message);
  }
};
function download(blob, name) {
  let url = URL.createObjectURL(blob),
    link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
el("page").onclick = () => {
  metricPage = 1 - metricPage;
  render();
};
let savingCapture = null;
function renderCapture() {
  el("saveCapture").hidden = el("captureHint").hidden = !state.capture_id;
  el("saveCapture").disabled = !online || savingCapture !== null;
}
const captureName = () =>
  `encodaurex-${state.operation}-${state.sequence}-${state.capture_id}-capture`;
el("saveCapture").onclick = async () => {
  if (!online || !state.capture_id || savingCapture !== null) return;
  savingCapture = state.capture_id;
  const name = `${captureName()}.wav`;
  renderCapture();
  try {
    const response = await api(`capture/${savingCapture}.wav`);
    download(await response.blob(), name);
  } catch (error) {
    setText("status", error.message);
  } finally {
    savingCapture = null;
    renderCapture();
  }
};
el("export").onclick = () =>
  download(
    new Blob([JSON.stringify(state.report, null, 2) + "\n"], {
      type: "application/json",
    }),
    state.capture_id ? `${captureName()}.json` : "encodaurex-trial.json"
  );
el("downloadWav").onclick = async () => {
  try {
    download(await (await api("stimulus")).blob(), "encodaurex-trial.wav");
  } catch (error) {
    setText("status", error.message);
  }
};
el("loadAudio").onclick = async () => {
  try {
    const player = el("audio");
    clearAudio();
    player.src = URL.createObjectURL(await (await api("stimulus")).blob());
    player.hidden = false;
    el("loadAudio").hidden = true;
  } catch (error) {
    setText("status", error.message);
  }
};
const musicCopy = {
  reference: [
    "Trial reference",
    "Listen to the known signal in this browser. The HAT outputs stay off.",
  ],
  master: [
    "Make a two-sided recording",
    "Choose up to 12 seconds of 48 kHz stereo PCM. Save both sides before starting another job.",
    "Master both sides",
  ],
  sides: [
    "Recover a recording",
    "Select both side WAVs together, in either order. Each capture can be up to 24 seconds.",
    "Recover and decode",
  ],
  listen: [
    "Decode a music file",
    "Choose an ECDC clip up to 12 seconds. Decode on the bench and listen in this browser.",
    "Decode clip",
  ],
};
let musicStamp = "",
  audioJob = -1;
function clearAudio() {
  const audio = el("audio");
  if (audio.src) {
    audio.pause();
    URL.revokeObjectURL(audio.src);
    audio.removeAttribute("src");
    audio.load();
  }
  audio.hidden = true;
  audioJob = -1;
}
function renderMusic(busy) {
  const mode = el("musicMode").value,
    reference = mode === "reference",
    entry = musicCopy[mode];
  if (audioJob >= 0 && audioJob !== state.sequence) clearAudio();
  setText("musicTitle", entry[0]);
  setText(
    "musicHint",
    reference || state.music_available
      ? entry[1]
      : "Verified music models are not installed on this bench."
  );
  const input = el("musicInput");
  input.hidden = reference;
  el("useDemo").hidden = mode !== "master";
  el("useDemo").disabled = busy;
  input.multiple = mode === "sides";
  input.accept = mode === "listen" ? ".ecdc" : ".wav,audio/wav";
  el("loadAudio").hidden = !reference || !el("audio").hidden;
  el("downloadWav").hidden = !reference;
  el("musicRate").hidden = mode !== "master";
  const ready =
    !reference &&
    state.operation === mode &&
    state.phase === "complete" &&
    state.music_files?.length;
  el("musicResults").hidden = !ready;
  el("musicRun").hidden = reference;
  if (!reference) setText("musicRun", busy ? "Processing…" : entry[2]);
  el("musicRun").disabled =
    !online ||
    busy ||
    !state.music_available ||
    input.files.length !== (mode === "sides" ? 2 : 1);
  el("musicMode").disabled = busy;
  input.disabled = busy;
  el("musicRate").disabled = busy;
  const stamp = ready ? `${state.sequence}/${mode}` : "";
  if (stamp !== musicStamp) {
    musicStamp = stamp;
    el("musicAsset").replaceChildren();
    for (const name of ready ? state.music_files : []) {
      el("musicAsset").add(new Option(name, name));
    }
  }
  el("monitorMusic").disabled = !el("musicAsset").value.endsWith(".wav");
}
el("musicMode").onchange = () => {
  clearAudio();
  el("musicInput").value = "";
  render();
};
el("musicInput").onchange = render;
el("musicAsset").onchange = render;
el("musicRun").onclick = async () => {
  if (submitting || isBusy() || !online) return;
  submitting = true;
  stateEpoch++;
  const mode = el("musicMode").value,
    files = el("musicInput").files;
  try {
    el("musicRun").disabled = true;
    clearAudio();
    let body = files[0];
    if (mode === "sides") {
      body = new FormData();
      body.append("first", files[0]);
      body.append("second", files[1]);
    }
    state = await (
      await api("music/" + mode, {
        method: "POST",
        headers: { "X-Codec-Rate": el("musicRate").value },
        body,
      })
    ).json();
    render();
  } catch (error) {
    submitting = false;
    render();
    setText("status", error.message);
    return;
  }
  submitting = false;
  render();
};
async function musicFile(listen) {
  try {
    const name = el("musicAsset").value,
      id = state.sequence,
      blob = await (await api(`music/${id}/${name}`)).blob();
    if (id !== state.sequence) throw Error("Music job changed.");
    if (!listen) download(blob, name);
    else {
      clearAudio();
      const audio = el("audio");
      audio.src = URL.createObjectURL(blob);
      audio.hidden = false;
      audioJob = id;
      await audio.play();
    }
  } catch (error) {
    setText("status", error.message);
  }
}
el("saveMusic").onclick = () => musicFile(false);
el("monitorMusic").onclick = () => musicFile(true);
if (
  ["master", "sides", "listen"].includes(
    sessionStorage.getItem("ea-music-mode")
  )
)
  el("musicMode").value = sessionStorage.getItem("ea-music-mode");
el("musicMode").addEventListener("change", () =>
  sessionStorage.setItem("ea-music-mode", el("musicMode").value)
);

const setup = {
  simulate: [
    "Reference WAV",
    "Native analyzer",
    "Leave all audio cables as they are.",
    "Run the rehearsal and check for 4,097 exact bytes.",
    "Use this result as a baseline in the journal.",
  ],
  import: [
    "Captured WAV",
    "Native analyzer",
    "Choose uncompressed stereo PCM at 48 kHz, 16 or 32 bits.",
    "Keep both markers and the untrimmed ending. Use 5 to 120 seconds.",
    "Note where the capture came from. Import does not prove a tape path.",
  ],
  cable: [
    "HAT headphone out",
    "HAT line-in",
    "Connect the two HAT jacks with a stereo cable. Leave J3 unused.",
    "Close other audio clients and leave input monitoring off.",
    "Run the trial and inspect channel order, clipping and byte recovery.",
  ],
  record: [
    "HAT headphone out",
    "Deck AUX in",
    "Surround off. Blank recordable C60 loaded and clear leader passed.",
    "Connect HAT headphone out to deck AUX in. Leave input monitoring off.",
    "Press Record on the deck before sending the signal. Stop the deck afterward.",
  ],
  replay: [
    "Deck headphone out",
    "HAT line-in",
    "Stop → Rewind to before the tones → Stop.",
    "Recording cable disconnected. Deck headphone out connected to HAT line-in. Surround off.",
    "Deck stopped. Wait for ‘Capture armed’, then press Play within 20 seconds. Stop the deck afterward.",
  ],
};
el("guideOpen").onclick = () => {
  const [from, to, ...steps] = setup[el("mode").value];
  setText("guideRoute", `${from} → ${to}`);
  el("guideList").replaceChildren(
    ...steps.map((step) => {
      const item = document.createElement("li");
      item.textContent = step;
      return item;
    })
  );
  el("guide").showModal();
};
document.querySelectorAll("[data-close]").forEach((button) => {
  button.onclick = () => el(button.dataset.close).close();
});

let catalog = [],
  archiveBusy = false;
const pickTake = () =>
  catalog.find((take) => take.take_id === el("archiveTake").value);
function pickOptions(id, options, fallback) {
  const select = el(id),
    before = select.value;
  select.replaceChildren(
    ...options.map(([value, label]) => new Option(label, value))
  );
  if (!options.length) select.append(new Option(fallback, ""));
  else if (options.some(([value]) => value === before)) select.value = before;
}
function drawArchive() {
  const take = pickTake(),
    attempts = take?.attempts || [];
  const options = attempts.map((pass) => [
    pass.attempt,
    `${pass.source} · ${pass.attempt.slice(0, 8)} · ${
      pass.saved ? "WAV saved" : "No WAV"
    }`,
  ]);
  pickOptions("archiveAttempt", options, "No attempts yet");
  const attempt = attempts.find(
    (pass) => pass.attempt === el("archiveAttempt").value
  );
  document.querySelector(".archiveFields").hidden = !attempts.length;
  el("archiveOther").parentElement.hidden = attempts.length < 2;
  pickOptions(
    "archiveOther",
    options.filter(([id]) => id !== attempt?.attempt),
    "No second attempt"
  );
  pickOptions(
    "archiveReport",
    (attempt?.reports || []).map((file, index) => [
      file,
      `Version ${attempt.reports.length - index}${
        index === 0 ? " · latest" : ""
      }`,
    ]),
    "No report yet"
  );
  for (const [id, allowed] of Object.entries({
    selectTake: take?.sent,
    saveStimulus: take,
    prepareTake: true,
    captureFile: attempt?.saved,
    recheck: attempt?.saved,
    merge: attempt?.saved && el("archiveOther").value,
    reportFile: el("archiveReport").value,
    importTake: take && el("takeUpload").files.length,
  }))
    el(id).disabled = archiveBusy || !allowed;
}
async function loadArchive(selected) {
  catalog = await (await api("archive")).json();
  pickOptions(
    "archiveTake",
    catalog.map((take) => [
      take.take_id,
      `${new Date(take.created * 1000).toLocaleString()} · ${
        take.source
      } · Side ${take.side} · ${take.take_id.slice(0, 8)}`,
    ]),
    "No recordings yet"
  );
  if (selected) el("archiveTake").value = selected;
  drawArchive();
}
el("archiveOpen").onclick = async () => {
  el("takeArchive").showModal();
  setText("archiveStatus", "Loading archive…");
  try {
    await loadArchive();
    setText(
      "archiveStatus",
      catalog.length
        ? ""
        : "No takes yet. Start a rehearsal or a manual recording."
    );
  } catch (error) {
    setText("archiveStatus", error.message);
  }
};
for (const id of [
  "archiveTake",
  "archiveAttempt",
  "archiveOther",
  "takeUpload",
])
  el(id).onchange = drawArchive;
for (const [id, action] of Object.entries({
  selectTake: "select",
  recheck: "reanalyze",
  merge: "combine",
  prepareTake: "prepare",
  importTake: "import",
  saveStimulus: "stimulus.wav",
  captureFile: "capture.wav",
  reportFile: "report",
})) {
  el(id).onclick = async () => {
    if (archiveBusy) return;
    const take = el("archiveTake").value,
      pass = el("archiveAttempt").value;
    archiveBusy = true;
    drawArchive();
    setText("archiveStatus", "Working…");
    try {
      if (action.endsWith(".wav") || action === "report") {
        const name = action === "report" ? el("archiveReport").value : action;
        const url = `archive/${take}/${
          action === "stimulus.wav" ? "" : pass + "/"
        }${name}`;
        download(await (await api(url)).blob(), `${take}-${pass}-${name}`);
        setText("archiveStatus", "Download ready.");
      } else {
        const result = await (
          await api(`archive/${action}`, {
            method: "POST",
            headers: {
              "X-Take": take,
              "X-Attempt": pass,
              "X-Other": el("archiveOther").value,
            },
            body:
              action === "prepare"
                ? "A"
                : action === "import"
                ? el("takeUpload").files[0]
                : null,
          })
        ).json();
        if (action === "select") {
          await refresh();
          el("mode").value = "replay";
          render();
          el("takeArchive").close();
        } else {
          await loadArchive(result.take_id);
          if (result.attempt) el("archiveAttempt").value = result.attempt;
          setText(
            "archiveStatus",
            result.verdict
              ? `${verdict(result)} · ${result.reason || "Every byte matches."}`
              : "Rehearsal prepared. No signal sent."
          );
        }
      }
    } catch (error) {
      setText("archiveStatus", error.message);
    } finally {
      archiveBusy = false;
      drawArchive();
    }
  };
}

function verdict(report) {
  return (
    {
      pass_clean: "Clean pass",
      pass_combined: "Recovered across two replays",
      pass_repaired: "Pass with repair",
      pass_with_loss: "Pass with packet loss",
      fail: "Trial did not pass",
    }[report.verdict] || "Unclassified"
  );
}
function readJournal() {
  if (!key) return [];
  try {
    const saved = JSON.parse(sessionStorage.getItem("ea-journal"));
    return Array.isArray(saved)
      ? saved.filter((entry) => entry?.report && entry?.id).slice(0, 12)
      : [];
  } catch {
    return [];
  }
}
let entries = readJournal();
function saveJournal() {
  try {
    sessionStorage.setItem("ea-journal", JSON.stringify(entries));
  } catch {
    setText(
      "status",
      "Tab storage is full. Export the report before reloading."
    );
  }
}
function remember() {
  const report = state.report,
    newest = entries[0];
  if (!report || !online || !["complete", "failed"].includes(state.phase))
    return;
  if (
    newest &&
    sessionStorage.getItem("ea-last-receipt") === newest.id &&
    newest.sequence === state.sequence &&
    JSON.stringify(newest.report) === JSON.stringify(report)
  )
    return;
  entries.unshift({
    id: crypto.randomUUID(),
    observed: new Date().toISOString(),
    sequence: state.sequence,
    source: report.source,
    report,
    note: "",
  });
  entries.length = Math.min(entries.length, 12);
  saveJournal();
  sessionStorage.setItem("ea-last-receipt", entries[0].id);
}
function resetReceipt() {
  lastSequence = -1;
  sessionStorage.removeItem("ea-last-receipt");
}
const selectedEntry = () =>
  entries.find((entry) => entry.id === el("journalRun").value);
const entryLabel = (entry) =>
  `#${entry.sequence} · ${entry.source} · ${new Date(
    entry.observed
  ).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  })}`;
function renderJournal() {
  const previous = el("journalRun").value;
  const visible = entries.filter(
    (entry) =>
      !el("journalFilter").value || entry.source === el("journalFilter").value
  );
  const options = visible.map(
    (entry) => new Option(entryLabel(entry), entry.id)
  );
  el("journalRun").replaceChildren(...options);
  if (visible.some((entry) => entry.id === previous))
    el("journalRun").value = previous;
  const entry = selectedEntry();
  el("journalPick").hidden = el("journalDetail").hidden = !entry;
  el("journalEmpty").hidden = !!entry;
  if (entry) {
    setText(
      "journalReceipt",
      `${verdict(entry.report)} · ${fmt(entry.report.recovered_bytes)} / ${fmt(
        entry.report.expected_bytes
      )} bytes`
    );
    if (el("runNote").value !== entry.note) el("runNote").value = entry.note;
    el("compareOpen").disabled = entries.length < 2;
  }
}
el("journalFilter").onchange = el("journalRun").onchange = () => {
  renderJournal();
  updateInspector();
};
el("runNote").oninput = () => {
  const entry = selectedEntry();
  if (entry) {
    entry.note = el("runNote").value;
    saveJournal();
  }
};
el("openJournal").onclick = () => showView("journal");
el("journalExport").onclick = () => {
  const entry = selectedEntry();
  if (entry)
    download(
      new Blob([JSON.stringify(entry, null, 2) + "\n"], {
        type: "application/json",
      }),
      `encodaurex-run-${entry.sequence}.json`
    );
};
function compareEntries() {
  const current = selectedEntry(),
    base = entries.find((entry) => entry.id === el("baseline").value);
  if (!current || !base) {
    el("compare").close();
    return;
  }
  setText("compareCurrent", `Selected ${entryLabel(current)}`);
  const metrics = [
    ["Verdict", verdict],
    ["Recovered bytes", (report) => report.recovered_bytes],
    ["Repairs", (report) => report.repaired_blocks],
    ["Missing packets", (report) => report.missing_packets?.length],
    ["Clipped samples", (report) => report.clipped_samples],
    ["Speed offset (%)", (report) => report.speed_difference_percent],
    ["Channel order", (report) => report.channel_order],
  ];
  el("compareBody").replaceChildren(
    ...metrics.map(([name, get]) => {
      const row = document.createElement("tr");
      const heading = document.createElement("th");
      heading.scope = "row";
      heading.textContent = name;
      row.append(heading);
      for (const entry of [current, base])
        row.insertCell().textContent = fmt(get(entry.report));
      return row;
    })
  );
}
el("compareOpen").onclick = () => {
  const others = entries.filter((entry) => entry !== selectedEntry());
  if (!others.length) return;
  el("baseline").replaceChildren(
    ...others.map((entry) => new Option(entryLabel(entry), entry.id))
  );
  compareEntries();
  el("compare").showModal();
};
el("baseline").onchange = compareEntries;
function inspectorReport() {
  return view === "journal" ? selectedEntry()?.report : state.report;
}
function updateInspector() {
  setText("source", inspectorReport()?.source || "No source");
  meter();
}
el("eventLog").onclick = () => {
  const events = [...(inspectorReport()?.events || [])].sort(
    (left, right) => left.start - right.start
  );
  el("eventRows").replaceChildren(
    ...events.map((event) => {
      const row = document.createElement("li");
      row.textContent = `${event.start.toFixed(2)}–${event.end.toFixed(
        2
      )} s · ${event.label}${event.estimated ? " (estimated)" : ""}`;
      return row;
    })
  );
  el("traceEvents").showModal();
};
for (const [id, name] of [
  ["showTrace", "trace"],
  ["showLevels", "levels"],
]) {
  el(id).onclick = () => {
    display = name;
    el("showTrace").setAttribute("aria-pressed", String(display === "trace"));
    el("showLevels").setAttribute("aria-pressed", String(display === "levels"));
    meter();
  };
}

el("useDemo").onclick = () => {
  const rate = 48000,
    bytes = rate * 4,
    buffer = new ArrayBuffer(44 + bytes),
    data = new DataView(buffer);
  const tag = (offset, text) =>
    [...text].forEach((letter, index) =>
      data.setUint8(offset + index, letter.charCodeAt(0))
    );
  tag(0, "RIFF");
  data.setUint32(4, 36 + bytes, true);
  tag(8, "WAVE");
  tag(12, "fmt ");
  data.setUint32(16, 16, true);
  data.setUint16(20, 1, true);
  data.setUint16(22, 2, true);
  data.setUint32(24, rate, true);
  data.setUint32(28, rate * 4, true);
  data.setUint16(32, 4, true);
  data.setUint16(34, 16, true);
  tag(36, "data");
  data.setUint32(40, bytes, true);
  for (let frame = 0; frame < rate; frame++) {
    const right = frame >= rate / 2,
      time = (frame % (rate / 2)) / rate;
    const envelope = Math.min(1, time * 150, (0.5 - time) * 150);
    const sample = Math.round(
      5120 * envelope * Math.sin(2 * Math.PI * (right ? 660 : 440) * time)
    );
    data.setInt16(44 + 4 * frame + (right ? 2 : 0), sample, true);
  }
  const files = new DataTransfer();
  files.items.add(
    new File([buffer], "left-right-check.wav", { type: "audio/wav" })
  );
  el("musicInput").files = files.files;
  render();
  setText(
    "status",
    "Sample selected. One second, left then right. Ready to master."
  );
};
el("lock").onclick = () => {
  for (const name of [
    "ea-owner",
    "ea-journal",
    "ea-music-mode",
    "ea-last-receipt",
  ])
    sessionStorage.removeItem(name);
  location.reload();
};
const narrow = matchMedia("(max-width: 760px)");
const instrument = document.querySelector(".rackInner");
function inspectorLayout() {
  el("rack").hidden = narrow.matches;
  el("inspectOpen").hidden = !narrow.matches;
  if (!narrow.matches && el("scopeDialog").open) el("scopeDialog").close();
  el(narrow.matches ? "mobileInstrument" : "rack").append(instrument);
}
el("inspectOpen").onclick = () => {
  el("scopeDialog").showModal();
  updateInspector();
};
narrow.addEventListener("change", inspectorLayout);
inspectorLayout();
showView("trial");
render();
if (!key) el("access").showModal();
else refresh();
async function poll() {
  if (!el("access").open && !submitting) await refresh();
  setTimeout(poll, isBusy() ? 450 : document.hidden ? 5000 : 1500);
}
setTimeout(poll, 450);
