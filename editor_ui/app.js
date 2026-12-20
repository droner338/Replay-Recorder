"use strict";
// Clip-Editor des Replay-Recorders. Spricht mit dem lokalen Server in clip_editor.py.

const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = (id) => document.getElementById(id);
const V = $("video");
const MIN_LEN = 0.5; // kürzeste Auswahl in Sekunden
let S = null; // Zustand des geöffneten Clips
let clips = []; // Clips in der Übersicht
let folderStamp = null; // ändert sich, wenn im Replays-Ordner etwas dazukommt oder verschwindet

// ---------------------------------------------------------------- Helfer
async function api(path, body) {
  const opt = body === undefined
    ? { headers: { "X-Token": TOKEN } }
    : { method: "POST", headers: { "X-Token": TOKEN, "Content-Type": "application/json" },
        body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Fehler ${r.status}`);
  return data;
}
const withToken = (path, extra = "") =>
  `${path}${path.includes("?") ? "&" : "?"}t=${encodeURIComponent(TOKEN)}${extra}`;
const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function fmt(sec, decimals = 1) {
  if (!isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60);
  const s = (sec - m * 60).toFixed(decimals).padStart(decimals ? 3 + decimals : 2, "0");
  return `${m}:${s}`.replace(".", ",");
}
function fmtSize(bytes) {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1).replace(".", ",")} GB`
                      : `${Math.max(1, Math.round(bytes / 1e6))} MB`;
}
function toast(text, ms = 4000) {
  const t = $("toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), ms);
}
// Dialog zeigen. onEscape: was Esc tut (Standard: schließen)
function modal(html, onEscape = closeModal) {
  $("modalBox").innerHTML = html;
  $("modal").hidden = false;
  modal.onEscape = onEscape;
  $("modalBox").querySelector("input, button.primary, button")?.focus();
}
function closeModal() { $("modal").hidden = true; }
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || $("modal").hidden) return;
  ev.preventDefault();
  ev.stopImmediatePropagation(); // sonst verlässt dasselbe Esc auch noch den Editor
  modal.onEscape();
});

async function waitJob(id, onProgress) {
  for (;;) {
    const job = await api(`/api/job?id=${encodeURIComponent(id)}`);
    if (job.status === "done") return job;
    if (job.status === "error") throw new Error(job.error || "Fehler");
    onProgress && onProgress(job.progress || 0);
    await sleep(300);
  }
}

// ---------------------------------------------------------------- Navigation
function route() {
  const hash = decodeURIComponent(location.hash.slice(1));
  if (hash.startsWith("edit=")) openEditor(hash.slice(5));
  else showClips();
}
function go(hash) {
  if (location.hash.slice(1) === hash || (!hash && !location.hash)) route();
  else location.hash = hash;
}
window.addEventListener("hashchange", route);
$("navClips").onclick = () => go("");
$("back").onclick = () => go("");
$("openFolder").onclick = () => api("/api/openfolder", {}).catch((e) => toast(e.message));
document.addEventListener("click", (e) => e.target.closest("button")?.blur());

// Vom Tray-Menü angeforderte Clips öffnen (und dem Programm zeigen, dass das Fenster offen ist)
setInterval(async () => {
  try {
    const p = await api("/api/pending");
    if (p.clip) go("edit=" + encodeURIComponent(p.clip));
    else if (p.show === "clips") go("");
    else if (folderStamp !== null && p.stamp !== folderStamp && !$("viewClips").hidden
             && $("modal").hidden) loadClips(); // neuer Clip gespeichert
  } catch { /* Programm wird gerade beendet */ }
}, 1500);

// ---------------------------------------------------------------- Clip-Übersicht
function showClips() {
  leaveEditor();
  $("viewEdit").hidden = true;
  $("viewClips").hidden = false;
  document.title = "Replay-Recorder – Clips";
  return loadClips();
}

async function loadClips() {
  let data;
  try { data = await api("/api/clips"); } catch (e) { toast(e.message); return; }
  clips = data.clips;
  folderStamp = data.stamp;
  $("noClips").hidden = clips.length > 0;
  const games = [...new Set(clips.map((c) => c.game || "Replay"))].sort((a, b) => a.localeCompare(b));
  const filter = $("gameFilter");
  const selected = games.includes(filter.value) ? filter.value : "";
  filter.innerHTML = `<option value="">Alle Spiele</option>`
    + games.map((g) => `<option value="${esc(g)}">${esc(g)}</option>`).join("");
  filter.value = selected;
  $("clipTools").hidden = clips.length < 2;
  filter.hidden = games.length < 2;
  renderClips();
}

const SORT = {
  new: (a, b) => b.mtime - a.mtime,
  old: (a, b) => a.mtime - b.mtime,
  size: (a, b) => b.size - a.size,
};
$("gameFilter").onchange = renderClips;
$("sort").onchange = () => { localStorage.setItem("clipSort", $("sort").value); renderClips(); };
$("sort").value = localStorage.getItem("clipSort") in SORT ? localStorage.getItem("clipSort") : "new";

function renderClips() {
  const game = $("gameFilter").value;
  const shown = clips.filter((c) => !game || (c.game || "Replay") === game)
    .sort(SORT[$("sort").value]);
  const total = shown.reduce((sum, c) => sum + c.size, 0);
  $("clipStats").textContent = shown.length
    ? `${shown.length} ${shown.length === 1 ? "Clip" : "Clips"} · ${fmtSize(total)}` : "";
  $("clipGrid").replaceChildren(...shown.map(clipCard));
}

function clipCard(c) {
  const card = document.createElement("div");
  card.className = "card";
  card.tabIndex = 0;
  card.innerHTML = `
    <div class="thumb">
      <img loading="lazy" alt="" src="${withToken("/thumb/" + encodeURIComponent(c.name), "&v=" + c.version)}">
      ${c.edited ? '<span class="tag">geschnitten</span>' : ""}
      <span class="dur">${fmt(c.duration, 0)}</span>
    </div>
    <div class="info">
      <div class="game" title="${esc(c.name)}">${esc(c.game || "Replay")}</div>
      <div class="muted">${esc(c.when)} · ${fmtSize(c.size)}</div>
    </div>
    <div class="cardActions">
      <button data-a="edit" class="primary">Bearbeiten</button>
      <button data-a="reveal" class="ghost" title="Im Ordner zeigen">Ordner</button>
      <div class="spacer"></div>
      <button data-a="trash" class="ghost danger" title="In den Papierkorb verschieben">Löschen</button>
    </div>`;
  card.addEventListener("click", (ev) => {
    const action = ev.target.closest("button")?.dataset.a || "edit";
    if (action === "edit") go("edit=" + encodeURIComponent(c.name));
    else if (action === "reveal") api("/api/reveal", { clip: c.name }).catch((e) => toast(e.message));
    else if (action === "trash") confirmTrash(c);
  });
  card.addEventListener("keydown", (ev) => {
    if (ev.target === card && ev.key === "Enter") go("edit=" + encodeURIComponent(c.name));
  });
  return card;
}

function confirmTrash(c) {
  modal(`<h2>Clip löschen?</h2>
    <p>„${esc(c.name)}“ wird in den Papierkorb verschoben. Von dort kannst du ihn wiederherstellen.</p>
    <div class="row"><div class="spacer"></div>
      <button id="mNo" class="ghost">Abbrechen</button>
      <button id="mYes" class="primary danger">In den Papierkorb</button></div>`);
  $("mNo").onclick = closeModal;
  $("mYes").onclick = async () => {
    closeModal();
    try {
      await api("/api/trash", { clip: c.name });
      toast("In den Papierkorb verschoben.");
      loadClips();
    } catch (e) { toast(e.message, 6000); }
  };
}

// ---------------------------------------------------------------- Editor
async function openEditor(name) {
  leaveEditor();
  $("viewClips").hidden = true;
  $("viewEdit").hidden = false;
  const hash = location.hash;
  let info;
  try { info = await api("/api/info?clip=" + encodeURIComponent(name)); }
  catch (e) { if (location.hash === hash) { toast(e.message, 6000); go(""); } return; }
  if (location.hash !== hash) return; // inzwischen woanders hingeklickt
  S = { clip: name, info, dur: info.duration, fps: info.fps || 60, start: 0, end: info.duration,
        stopAt: null, proxy: false };
  document.title = "Replay-Recorder – " + (info.game || name);
  $("clipTitle").textContent = info.game || "Replay";
  $("clipMeta").textContent = `${info.when} · ${fmt(info.duration)} · ${info.width}×${info.height}`
    + ` · ${info.codec.toUpperCase()} · ${fmtSize(info.size)}`;
  $("strip").style.backgroundImage = `url("${withToken("/strip/" + encodeURIComponent(name), "&v=" + info.version)}")`;
  $("mode").value = localStorage.getItem("cutMode") || "exact";
  $("videoNote").hidden = true;
  V.src = withToken("/media/" + encodeURIComponent(name));
  V.load();
  render();
}

function leaveEditor() {
  if (!V.paused) V.pause();
  S = null;
  V.removeAttribute("src");
  V.load();
  $("strip").style.backgroundImage = "";
}

// Clip lässt sich hier nicht abspielen (z.B. HEVC) -> H.264-Vorschau erstellen lassen
V.addEventListener("error", () => { if (S && V.getAttribute("src") && !S.proxy) makeProxy(); });
V.addEventListener("loadedmetadata", () => { if (S && V.videoWidth === 0 && !S.proxy) makeProxy(); });
async function makeProxy() {
  const clip = S.clip;
  S.proxy = true;
  const note = $("videoNote");
  note.hidden = false;
  note.textContent = "Dieses Videoformat kann hier nicht direkt abgespielt werden. Vorschau wird erstellt …";
  try {
    const res = await api("/api/proxy", { clip });
    if (res.job) await waitJob(res.job, (p) => {
      if (S && S.clip === clip) note.textContent = `Vorschau wird erstellt … ${Math.round(p * 100)} %`;
    });
    if (!S || S.clip !== clip) return;
    note.hidden = true;
    V.src = withToken("/media/" + encodeURIComponent(clip), "&proxy=1");
    V.load();
  } catch (e) { if (S && S.clip === clip) note.textContent = "Vorschau fehlgeschlagen: " + e.message; }
}

function render() {
  if (!S) return;
  const pct = (t) => `${(100 * t) / (S.dur || 1)}%`;
  $("sel").style.left = pct(S.start);
  $("sel").style.width = pct(S.end - S.start);
  $("shadeL").style.width = pct(S.start);
  $("shadeR").style.left = pct(S.end);
  $("hStart").style.left = pct(S.start);
  $("hEnd").style.left = pct(S.end);
  $("playhead").style.left = pct(Math.min(V.currentTime || 0, S.dur));
  $("time").textContent = `${fmt(V.currentTime)} / ${fmt(S.dur)}`;
  $("selInfo").textContent = `${fmt(S.start)} – ${fmt(S.end)}  (${fmt(S.end - S.start)})`;
  $("play").textContent = V.paused ? "▶" : "❚❚";
}
// "Auswahl abspielen": am Ende der Auswahl anhalten
function checkStop() {
  if (S && S.stopAt !== null && !V.paused && V.currentTime >= S.stopAt) {
    V.pause();
    V.currentTime = S.stopAt;
    S.stopAt = null;
  }
}
["timeupdate", "play", "pause", "seeked", "loadedmetadata"].forEach((ev) =>
  V.addEventListener(ev, () => { checkStop(); render(); }));

// Flüssige Anzeige (requestAnimationFrame), nur während das Video läuft – timeupdate oben ist
// der Ersatz, falls das Fenster im Hintergrund ist und keine Animationsbilder bekommt
function tick() {
  if (!S || V.paused) return;
  checkStop();
  render();
  requestAnimationFrame(tick);
}
V.addEventListener("play", () => requestAnimationFrame(tick));

// ---- Zeitleiste: klicken = springen, Griffe ziehen = zuschneiden
const TL = $("timeline");
let drag = null;
function timeAt(clientX) {
  const r = TL.getBoundingClientRect();
  return Math.min(S.dur, Math.max(0, ((clientX - r.left) / r.width) * S.dur));
}
function dragTo(ev) {
  const t = timeAt(ev.clientX);
  if (drag === "start") { S.start = Math.max(0, Math.min(t, S.end - MIN_LEN)); V.currentTime = S.start; }
  else if (drag === "end") { S.end = Math.min(S.dur, Math.max(t, S.start + MIN_LEN)); V.currentTime = S.end; }
  else { V.currentTime = t; S.stopAt = null; }
  render();
}
TL.addEventListener("pointerdown", (ev) => {
  if (!S) return;
  drag = ev.target === $("hStart") ? "start" : ev.target === $("hEnd") ? "end" : "seek";
  if (drag !== "seek") V.pause();
  TL.setPointerCapture(ev.pointerId);
  dragTo(ev);
});
TL.addEventListener("pointermove", (ev) => { if (drag) dragTo(ev); });
TL.addEventListener("pointerup", () => (drag = null));
TL.addEventListener("pointercancel", () => (drag = null));

// ---- Knöpfe und Tasten
function togglePlay() {
  if (!S) return;
  if (V.paused) { S.stopAt = null; V.play(); } else V.pause();
}
function setStart() { S.start = Math.max(0, Math.min(V.currentTime, S.end - MIN_LEN)); render(); }
function setEnd() { S.end = Math.min(S.dur, Math.max(V.currentTime, S.start + MIN_LEN)); render(); }
$("play").onclick = togglePlay;
$("setStart").onclick = setStart;
$("setEnd").onclick = setEnd;
$("playSel").onclick = () => { V.currentTime = S.start; S.stopAt = S.end; V.play(); };
$("resetSel").onclick = () => { S.start = 0; S.end = S.dur; render(); };
$("mode").onchange = () => localStorage.setItem("cutMode", $("mode").value);

document.addEventListener("keydown", (ev) => {
  if (!S || $("viewEdit").hidden || !$("modal").hidden) return;
  if (ev.target.matches?.("input, select, textarea") || ev.ctrlKey || ev.altKey || ev.metaKey) return;
  const step = ev.shiftKey ? 1 / S.fps : 1;
  switch (ev.key) {
    case " ": togglePlay(); break;
    case "ArrowLeft": V.pause(); V.currentTime = Math.max(0, V.currentTime - step); break;
    case "ArrowRight": V.pause(); V.currentTime = Math.min(S.dur, V.currentTime + step); break;
    case "i": case "I": setStart(); break;
    case "o": case "O": setEnd(); break;
    case "Home": V.currentTime = S.start; break;
    case "End": V.currentTime = S.end; break;
    case "Escape": go(""); break;
    default: return;
  }
  ev.preventDefault();
  render();
});

// ---------------------------------------------------------------- Speichern / YouTube
const wholeClip = () => S.start < 0.05 && S.end > S.dur - 0.05;

async function exportSelection() {
  modal(`<h2>Auswahl wird gespeichert …</h2>
    <div class="bar"><div id="mBar"></div></div>
    <div class="row"><span id="mTxt" class="muted">Starte …</span><div class="spacer"></div>
      <button id="mCancel" class="ghost">Abbrechen</button></div>`);
  let jobId = null, cancelled = false;
  const cancel = () => {
    cancelled = true;
    if (jobId) api("/api/cancel", { job: jobId }).catch(() => {});
  };
  $("mCancel").onclick = modal.onEscape = cancel;
  const res = await api("/api/export", { clip: S.clip, start: S.start, end: S.end, mode: $("mode").value });
  if (!res.job) { closeModal(); return res.result; }
  jobId = res.job;
  if (cancelled) cancel(); // Abbruch, bevor der Auftrag bekannt war
  const job = await waitJob(jobId, (p) => {
    $("mBar").style.width = `${(p * 100).toFixed(1)}%`;
    $("mTxt").textContent = `${Math.round(p * 100)} %`;
  });
  closeModal();
  return job.result;
}

function exportFailed(e) {
  closeModal();
  toast(e.message === "Abgebrochen." ? e.message : "Fehler: " + e.message, 7000);
}

$("exportBtn").onclick = async () => {
  if (wholeClip()) { toast("Setze zuerst Anfang oder Ende, sonst gibt es nichts abzuschneiden."); return; }
  try {
    const name = await exportSelection();
    modal(`<h2>Gespeichert</h2><p>${esc(name)}</p><p class="muted">Das Original bleibt unverändert.</p>
      <div class="row"><button id="mReveal" class="ghost">Im Ordner zeigen</button>
        <button id="mOpen" class="ghost">Neue Datei öffnen</button><div class="spacer"></div>
        <button id="mOk" class="primary">OK</button></div>`);
    $("mReveal").onclick = () => api("/api/reveal", { clip: name }).catch((e) => toast(e.message));
    $("mOpen").onclick = () => { closeModal(); go("edit=" + encodeURIComponent(name)); };
    $("mOk").onclick = closeModal;
  } catch (e) { exportFailed(e); }
};

$("ytBtn").onclick = () => {
  if (!V.paused) V.pause();
  modal(`<h2>Auf YouTube hochladen</h2>
    <label class="field">Titel<input id="mTitle" maxlength="100" value="${esc(S.info.title)}"></label>
    <ol class="steps">
      <li>${wholeClip() ? "Der ganze Clip wird hochgeladen." : `Die Auswahl (${fmt(S.end - S.start)}) wird als neue Datei gespeichert.`}</li>
      <li>Die Upload-Seite von YouTube öffnet sich in deinem Browser, die Datei wird im Explorer markiert.</li>
      <li>Ziehe die Datei ins YouTube-Fenster. Sie heißt wie der Titel, deshalb übernimmt YouTube ihn automatisch.</li>
    </ol>
    <div class="row"><div class="spacer"></div>
      <button id="mNo" class="ghost">Abbrechen</button>
      <button id="mGo" class="primary">Weiter zu YouTube</button></div>`);
  const input = $("mTitle");
  input.focus();
  input.select();
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") $("mGo").click(); });
  $("mNo").onclick = closeModal;
  $("mGo").onclick = async () => {
    const title = input.value.trim() || S.info.title;
    try {
      const file = wholeClip() ? S.clip : await exportSelection();
      const res = await api("/api/youtube", { clip: file, title });
      modal(`<h2>Fast geschafft</h2>
        <p>Ziehe die markierte Datei <b>${esc(res.file || file)}</b> aus dem Explorer in das YouTube-Fenster.</p>
        <p class="muted">Der Titel wird aus dem Dateinamen übernommen. Sieht er dort anders aus,
          liegt er zusätzlich in der Zwischenablage: <kbd>Strg</kbd>+<kbd>V</kbd>.</p>
        <div class="row"><div class="spacer"></div><button id="mOk" class="primary">OK</button></div>`);
      $("mOk").onclick = closeModal;
    } catch (e) { exportFailed(e); }
  };
};

route();
