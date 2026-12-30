/* SPDX-License-Identifier: GPL-3.0-only */
(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const piece = get("piece");
  const seek = get("clip-seek");
  const loop = get("clip-loop");
  const play = get("listen-play");
  const vote = get("vote");
  const reveal = get("reveal");
  const canvas = get("wave");
  const nativePlayers = document.querySelectorAll("audio");
  const rounds = new Map();
  const buffers = new Map();
  const editions = {
    "18": "three layers · 18 kb/s",
    "30": "five layers · 30 kb/s",
    joint: "experimental joint stereo fine-tune · 30 kb/s"
  };
  const modes = { layers: ["18", "30"], equal: ["30", "joint"] };
  const descriptions = {
    "mozart-k311": "First movement, 0:00–0:20. The three- and five-layer decodes use the recovered Side A tokens.",
    trepak: "Russian Dance, 0:12–0:32. This software preview uses PM Music’s stereo recording."
  };
  const duration = 20;
  let mode = "layers";
  let selected = "A";
  let context;
  let tracks = [];
  let offset = 0;
  let startTime = 0;
  let generation = 0;
  let loading = false;
  let animation;

  function round() {
    const key = piece.value + "/" + mode;
    if (!rounds.has(key)) {
      const pair = modes[mode].slice();
      if (crypto.getRandomValues(new Uint8Array(1))[0] & 1) pair.reverse();
      rounds.set(key, { A: pair[0], B: pair[1], Source: "source", vote: "", revealed: false });
    }
    return rounds.get(key);
  }

  function paintWave() {
    const scale = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const pen = canvas.getContext("2d");
    pen.scale(scale, scale);
    const peaks = atob(piece.selectedOptions[0].dataset.peaks);
    const band = width / peaks.length;
    pen.fillStyle = "#a4bfaa";
    for (let index = 0; index < peaks.length; index++) {
      const size = Math.max(1, peaks.charCodeAt(index) / 255 * (height - 4));
      pen.fillRect(index * band, (height - size) / 2, Math.max(1, band - .8), size);
    }
  }

  function showRound() {
    const r = round();
    for (const button of document.querySelectorAll("[data-mode]")) {
      button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    }
    for (const button of document.querySelectorAll("[data-listen]")) {
      button.setAttribute("aria-pressed", String(button.dataset.listen === selected));
    }
    get("piece-info").textContent = descriptions[piece.value];
    vote.value = r.vote;
    vote.disabled = r.revealed;
    reveal.disabled = !r.vote || r.revealed;
    get("result").textContent = r.revealed
      ? "A = " + editions[r.A] + ". B = " + editions[r.B] + ". Your vote: " + r.vote + "."
      : "";
  }

  function position() {
    if (!tracks.length) return offset;
    const t = offset + Math.max(0, context.currentTime - startTime);
    return loop.checked ? t % duration : Math.min(duration, t);
  }

  function showTime() {
    const t = position();
    seek.value = t;
    seek.setAttribute("aria-valuetext", t.toFixed(1) + " seconds");
    get("elapsed").value = "0:" + String(Math.floor(t)).padStart(2, "0");
    play.textContent = tracks.length || loading ? "Pause" : "Play";
  }

  function stop(at = position()) {
    generation++;
    loading = false;
    cancelAnimationFrame(animation);
    for (const { node, gain } of tracks) {
      node.onended = null;
      node.stop();
      node.disconnect();
      gain.disconnect();
    }
    tracks = [];
    offset = at;
    showTime();
    get("clip-status").textContent = "";
  }

  function tick() {
    showTime();
    if (tracks.length) animation = requestAnimationFrame(tick);
  }

  function bufferFor(key, variant) {
    const file = "listening/clips/" + key + "-" + variant + ".flac";
    if (!buffers.has(file)) {
      const decoded = fetch(file).then(async response => {
        if (!response.ok) throw new Error("Unavailable audio");
        const buffer = await context.decodeAudioData(await response.arrayBuffer());
        if (buffer.numberOfChannels !== 2 || Math.abs(buffer.duration - duration) > .001) {
          throw new Error("Unexpected audio layout");
        }
        return buffer;
      }).catch(error => {
        buffers.delete(file);
        throw error;
      });
      buffers.set(file, decoded);
    }
    return buffers.get(file);
  }

  async function start() {
    const ticket = ++generation;
    const r = round();
    const key = piece.value;
    if (offset >= duration) offset = 0;
    for (const player of nativePlayers) player.pause();
    loading = true;
    showTime();
    get("clip-status").textContent = "Loading the comparison…";
    try {
      context ??= new AudioContext({ sampleRate: 48000 });
      await context.resume();
      if (generation !== ticket) return;
      const letters = ["A", "B", "Source"];
      const audio = await Promise.all(letters.map(letter => bufferFor(key, r[letter])));
      if (generation !== ticket) return;
      loading = false;
      startTime = context.currentTime + .025;
      for (const [i, letter] of letters.entries()) {
        const node = context.createBufferSource();
        const gain = context.createGain();
        node.buffer = audio[i];
        node.loop = loop.checked;
        gain.gain.value = Number(letter === selected);
        node.connect(gain).connect(context.destination);
        tracks.push({ node, gain, letter });
        node.start(startTime, offset);
      }
      tracks[0].node.onended = () => {
        if (generation === ticket) stop(duration);
      };
      get("clip-status").textContent = "";
      tick();
    } catch (error) {
      if (generation !== ticket) return;
      stop();
      get("clip-status").textContent = "Audio could not start. Try Play again or open a FLAC under the credits.";
    }
  }

  function selectChannel(letter) {
    selected = letter;
    for (const { gain, letter: channel } of tracks) {
      const now = context.currentTime;
      const parameter = gain.gain;
      const level = parameter.value;
      parameter.cancelScheduledValues(now);
      parameter.setValueAtTime(level, now);
      parameter.linearRampToValueAtTime(Number(letter === channel), now + .012);
    }
    showRound();
  }

  function changeRound() {
    stop(0);
    selected = "A";
    showRound();
    paintWave();
  }

  play.onclick = () => (loading || tracks.length) ? stop() : start();
  for (const player of nativePlayers) player.addEventListener("play", () => stop());
  document.querySelectorAll("[data-listen]").forEach(button => {
    button.onclick = () => selectChannel(button.dataset.listen);
  });
  piece.onchange = changeRound;
  document.querySelectorAll("[data-mode]").forEach(button => {
    button.onclick = () => {
      if (mode === button.dataset.mode) return;
      mode = button.dataset.mode;
      changeRound();
    };
  });
  get("shuffle").onclick = () => {
    rounds.delete(piece.value + "/" + mode);
    changeRound();
    get("clip-status").textContent = "New blind round.";
  };
  vote.onchange = () => { round().vote = vote.value; showRound(); };
  reveal.onclick = () => {
    if (round().vote) { round().revealed = true; showRound(); }
  };
  seek.oninput = () => {
    const resume = loading || tracks.length > 0;
    stop(Number(seek.value));
    if (resume) start();
  };
  loop.onchange = () => {
    if (!tracks.length) return;
    // Rebase the shared clock at the current sample when leaving a later loop.
    const t = (offset + Math.max(0, context.currentTime - startTime)) % duration;
    stop(t);
    start();
  };
  get("blind-controls").hidden = false;
  document.querySelector(".piece-label").hidden = false;
  new ResizeObserver(paintWave).observe(canvas);
  showRound();
  showTime();
  paintWave();
})();
