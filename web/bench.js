"use strict";
const el = (id) => document.getElementById(id),
  views = ["trial", "player", "results"];
let key = sessionStorage.getItem("ea-owner") || "",
  state = {},
  view = "trial",
  metricPage = 0,
  lastSequence = -1,
  awaitingReplay = false,
  pendingAction = "",
  polling = false;
const copy = {
  simulate: [
    "Choose a signal path",
    "Rehearse with the known signal before using a cable or cassette.",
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
    "Stop and rewind the cassette. Connect the deck headphone output to HAT line-in. Start capture, then press Play on the deck.",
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
    }[view]
  );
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
  const canvas = el("meters"),
    rect = canvas.getBoundingClientRect(),
    scale = devicePixelRatio || 1;
  canvas.width = Math.round(rect.width * scale);
  canvas.height = Math.round(rect.height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const w = rect.width,
    h = rect.height,
    left = 26,
    right = w - 15,
    levels = state.report?.tone_dbfs || null;
  ctx.font = "10px monospace";
  ctx.fillStyle = "#b0c0c1";
  ctx.textAlign = "center";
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
  setText("meterlabel", levels ? "MEASURED · LAST TRIAL" : "NO MEASUREMENT");
  const envelope = state.report?.envelope_dbfs;
  if (envelope?.length) {
    for (let side = 0; side < 2; side++) {
      ctx.strokeStyle = side ? "#ffb24c" : "#69d2be";
      ctx.beginPath();
      for (let idx = 0; idx < envelope.length; idx++) {
        const x = left + (idx * (right - left)) / (envelope.length - 1);
        const raw = Math.max(-90, Math.min(0, envelope[idx][side]));
        const y = h * 0.98 - ((raw + 90) * h * 0.15) / 90;
        if (idx) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
      }
      ctx.stroke();
    }
  }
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
  let busy = ["running", "stopping"].includes(state.phase);
  renderMusic(busy);
  if (state.phase === "recorded") awaitingReplay = true;
  if (
    awaitingReplay &&
    state.operation === "replay" &&
    state.phase === "complete"
  )
    awaitingReplay = false;
  let mode = el("mode").value;
  const actual = mode === "record" && awaitingReplay ? "replay" : mode;
  const [title, hint, action] = copy[actual];
  setText("actionTitle", title);
  setText("hint", hint);
  setText("run", busy ? "Trial in progress…" : action);
  setText(
    "step",
    actual === "replay"
      ? "03 / REPLAY"
      : actual === "record"
      ? "02 / RECORD"
      : "01 / PREPARE"
  );
  el("file").hidden = mode !== "import";
  el("run").disabled =
    busy ||
    !key ||
    (mode === "import" && !el("file").files.length) ||
    (["record", "cable"].includes(mode) && !state.hardware);
  el("mode").disabled = busy;
  el("stop").disabled = !busy || state.phase === "stopping";
  setText(
    "source",
    state.source === "none" || !state.source ? "No source" : state.source
  );
  setText(
    "linkstate",
    key && state.phase ? "Owner connected" : "Not connected"
  );
  let report = state.report;
  setText(
    "status",
    state.detail ||
      {
        ready: "Ready. No audio device is running.",
        running: "Job running on the bench.",
        recorded: "Signal sent. Stop and rewind the deck.",
        stopping: "Stopping and restoring the bench…",
        stopped: "Job stopped.",
        complete: "Job complete.",
        failed: report?.reason || "Trial did not pass.",
      }[state.phase] ||
      "Connect to the owner console."
  );
  setText(
    "verdict",
    report
      ? {
          pass_clean: "Clean pass",
          pass_repaired: "Pass with repair",
          pass_with_loss: "Pass with packet loss",
          fail: "Trial did not pass",
        }[report.verdict]
      : "No result yet"
  );
  setText(
    "resultsource",
    report ? `EVIDENCE / ${state.source.toUpperCase()}` : "BENCH / REPORT"
  );
  setText(
    "summary",
    report
      ? report.reason ||
          (report.exact_bytes
            ? "Every payload byte matches the reference."
            : "Data was not verified.")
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
  el("reporttools").hidden = !report;
  meter();
}
async function refresh() {
  if (!key || polling) return;
  polling = true;
  try {
    const next = await (await api("state")).json();
    const changed = JSON.stringify(next) !== JSON.stringify(state);
    if (changed) {
      state = next;
      if (state.report && state.sequence !== lastSequence) {
        metricPage = 0;
        lastSequence = state.sequence;
        showView("results");
      }
      render();
    }
  } catch (error) {
    setText("status", error.message);
  } finally {
    polling = false;
  }
}
el("unlock").onsubmit = async (event) => {
  event.preventDefault();
  key = el("key").value.trim();
  try {
    state = await (await api("state")).json();
    sessionStorage.setItem("ea-owner", key);
    el("key").value = "";
    el("access").close();
    render();
  } catch {
    setText(
      "authError",
      "That key did not connect. Check the owner key and try again."
    );
  }
};
el("access").addEventListener("cancel", (event) => event.preventDefault());
el("mode").onchange = () => {
  if (el("mode").value !== "record") awaitingReplay = false;
  render();
};
el("file").onchange = render;
async function job(action) {
  try {
    el("run").disabled = true;
    const upload = action === "import" ? el("file").files[0] : null;
    if (upload && upload.size > 47 * 1024 * 1024)
      throw Error("Choose a capture no longer than 120 seconds.");
    let options = { method: "POST", headers: { "X-Bench-Arm": action } };
    if (upload) options.body = upload;
    state = await (await api("run/" + action, options)).json();
    render();
    await refresh();
  } catch (error) {
    render();
    setText("status", error.message);
  }
}
el("run").onclick = () => {
  let action = el("mode").value;
  if (action === "record" && awaitingReplay) action = "replay";
  if (["cable", "record", "replay"].includes(action)) {
    pendingAction = action;
    setText("armTitle", copy[action][0]);
    setText("armHint", copy[action][1]);
    el("arm").returnValue = "";
    el("arm").showModal();
  } else job(action);
};
el("arm").onclose = () => {
  if (el("arm").returnValue === "confirm") job(pendingAction);
};
el("stop").onclick = async () => {
  try {
    await api("stop", { method: "POST" });
    await refresh();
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
el("export").onclick = () =>
  download(
    new Blob([JSON.stringify(state.report, null, 2) + "\n"], {
      type: "application/json",
    }),
    "encodaurex-trial.json"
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
    !key ||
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
    render();
    setText("status", error.message);
  }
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
showView("trial");
render();
if (!key) el("access").showModal();
else refresh();
setInterval(refresh, 450);
