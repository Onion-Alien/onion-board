// A key's settings panel in the Stream Deck app. The plugin (bin/actions.js) sends the
// sounds, categories, voices, FX presets, setups, stations, apps, and modes to pick from.
"use strict";

const $ = (id) => document.getElementById(id);
let ws = null;
let uuid = "";
let actionUUID = "";
let actionKind = "";
let settings = {};
let globals = {};
let state = {
  sounds: [], categories: [], toggles: {}, voices: [], presets: [],
  setups: [], apps: [], stations: [], simples: [], modes: [], fxKnobs: {},
};

function send(event, payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ event, context: uuid, action: actionUUID, payload }));
  }
}

function save(change) {
  settings = { ...settings, ...change };
  send("setSettings", settings);
  syncFormVisibility();
}

function option(value, text, selected) {
  const o = document.createElement("option");
  o.value = value;
  o.textContent = text;
  o.selected = Boolean(selected);
  return o;
}

function fmtDur(s) {
  const sec = Math.round(Number(s) || 0);
  if (!sec) return "";
  const m = Math.floor(sec / 60);
  const r = sec % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function showStatus(p) {
  const box = $("status");
  box.classList.toggle("ok", Boolean(p.connected));
  box.classList.toggle("bad", !p.connected);
  $("status-text").textContent = p.connected
    ? `Connected • Onion Board${p.version ? ` ${p.version}` : ""}`
    : "Not connected";
  $("problem").hidden = !p.message;
  $("problem").textContent = p.message || "";
  $("get").hidden = p.problem !== "no_app";
}

function fillSoundCatFilter() {
  const sel = $("sound-cat");
  const prev = sel.value;
  sel.replaceChildren(option("", "All categories", prev === ""));
  for (const c of state.categories) sel.append(option(c, c, c === prev));
}

function fillSounds() {
  const q = $("search").value.trim().toLowerCase();
  const cat = $("sound-cat").value;
  const list = $("sound-list");
  list.replaceChildren();

  const shown = state.sounds.filter((s) => {
    if (cat && !(s.categories || []).includes(cat)) return false;
    if (q && !s.name.toLowerCase().includes(q)) return false;
    return true;
  });

  if (settings.sound && !state.sounds.some((s) => s.id === settings.sound) && !q && !cat) {
    list.append(makeSoundRow({ id: settings.sound, name: `${settings.name || "?"} (not found)`, color: "#666", duration: 0 }, true, true));
  }

  for (const s of shown) {
    list.append(makeSoundRow(s, s.id === settings.sound, false));
  }
  $("none").hidden = state.sounds.length > 0 || !state.connected;
}

function makeSoundRow(s, selected, missing) {
  const row = document.createElement("div");
  row.className = `sound-item${selected ? " selected" : ""}`;
  row.setAttribute("role", "option");
  row.setAttribute("aria-selected", String(selected));

  const sw = document.createElement("span");
  sw.className = "swatch";
  sw.style.background = s.color || "#7c5cff";

  const name = document.createElement("span");
  name.className = "sound-name";
  name.textContent = s.name;

  const dur = document.createElement("span");
  dur.className = "sound-dur";
  dur.textContent = fmtDur(s.duration);

  row.append(sw, name, dur);

  if (!missing) {
    const play = document.createElement("button");
    play.type = "button";
    play.className = "play-btn";
    play.textContent = "▶";
    play.title = "Preview sound";
    play.addEventListener("click", (e) => {
      e.stopPropagation();
      send("sendToPlugin", { preview: s.id });
    });
    row.append(play);
  }

  row.addEventListener("click", () => {
    if (missing) return;
    save({ sound: s.id, name: s.name });
    fillSounds();
  });
  return row;
}

function fillCategories() {
  const sel = $("category");
  const now = settings.category ?? "*";
  sel.replaceChildren(
    option("*", "The category showing", now === "*"),
    option("", "Any sound", now === ""),
  );
  for (const c of state.categories) sel.append(option(c, c, c === now));
}

function fillScopeSelect(sel, current) {
  const now = current ?? "*";
  sel.replaceChildren(
    option("*", "Active category", now === "*"),
    option("", "All sounds", now === ""),
  );
  for (const c of state.categories) sel.append(option(c, c, c === now));
}

function fillToggles() {
  const sel = $("what");
  const now = settings.what || "live";
  sel.replaceChildren();
  for (const [k, label] of Object.entries(state.toggles)) {
    sel.append(option(k, label, k === now));
  }
}

function fillVoices() {
  const sel = $("voice-name");
  const now = settings.voice || "";
  sel.replaceChildren(option("", "— Pick a voice —", !now));
  for (const v of state.voices) {
    sel.append(option(v.name, v.shown || v.name, v.name === now));
  }
  if (now && !state.voices.some((v) => v.name === now)) {
    sel.append(option(now, now, true));
  }
}

function fillControlLists() {
  const catSel = $("ctrl-cat");
  const kind = settings.kind || "last";
  const curCat = settings.category ?? (kind === "category" ? "next" : "");
  catSel.replaceChildren();
  if (kind === "category") {
    catSel.append(
      option("next", "Next category", curCat === "next"),
      option("prev", "Previous category", curCat === "prev"),
      option("", "All sounds", curCat === ""),
    );
  } else {
    catSel.append(option("", "Active category", curCat === ""));
  }
  for (const c of state.categories) catSel.append(option(c, c, c === curCat));

  const modeSel = $("ctrl-mode");
  const curMode = settings.mode || "game";
  modeSel.replaceChildren();
  const simples = state.simples.length
    ? state.simples
    : [
        { key: "game", label: "Game" },
        { key: "voice", label: "Voice chat" },
        { key: "clean", label: "Clean" },
        { key: "advanced", label: "Advanced" },
      ];
  for (const s of simples) modeSel.append(option(s.key, s.label, s.key === curMode));
  for (const m of state.modes) {
    if (!simples.some((s) => s.key === m.key)) {
      modeSel.append(option(m.key, m.label, m.key === curMode));
    }
  }
}

function fillFx() {
  const pSel = $("fx-preset");
  const curP = settings.preset || "";
  pSel.replaceChildren(option("", "— Pick an FX preset —", !curP));
  for (const p of state.presets) pSel.append(option(p, p, p === curP));
  if (curP && !state.presets.includes(curP)) pSel.append(option(curP, curP, true));

  const sSel = $("fx-setup");
  const curS = settings.setup || "";
  sSel.replaceChildren(option("", "— Pick a voice combo —", !curS));
  for (const s of state.setups) sSel.append(option(s, s, s === curS));
  if (curS && !state.setups.includes(curS)) sSel.append(option(curS, curS, true));
}

function fillRadio() {
  const sel = $("radio-station");
  const cur = settings.station || "";
  sel.replaceChildren(option("", "— Pick a favorite station —", !cur));
  for (const st of state.stations) sel.append(option(st.id, st.name, st.id === cur));
  if (cur && !state.stations.some((st) => st.id === cur)) {
    sel.append(option(cur, settings.stationName || cur, true));
  }
}

function fillApps(sel, cur) {
  sel.replaceChildren(option("", "— Pick a program —", !cur));
  for (const a of state.apps) {
    const label = a.running ? `${a.name} (running)` : a.name;
    sel.append(option(a.exe, label, a.exe === cur || a.name === cur));
  }
  if (cur && !state.apps.some((a) => a.exe === cur || a.name === cur)) {
    sel.append(option(cur, cur, true));
  }
}

function fillDialFx() {
  const sel = $("dial-fx-param");
  const cur = settings.param || "speed";
  sel.replaceChildren();
  for (const [k, label] of Object.entries(state.fxKnobs || {})) {
    sel.append(option(k, label, k === cur));
  }
}

function syncFormValues() {
  $("play-mode").value = settings.pressMode || "default";
  $("stop-clear-queue").checked = Boolean(settings.clearQueue);
  $("voice-mode").value = settings.mode || "pick";
  $("voice-toggle-off").checked = settings.toggleOff !== false;
  $("voice-seconds").value = settings.seconds ? String(settings.seconds) : "";
  $("say-mode").value = settings.mode || "text";
  $("say-text").value = settings.text || "";
  $("say-label").value = settings.label || "";
  $("ctrl-kind").value = settings.kind || "last";
  $("ctrl-shuffle").checked = Boolean(settings.shuffle);
  $("fx-mode").value = settings.mode || "preset";
  $("fx-tab").value = settings.tab || "sounds";
  $("fx-toggle-off").checked = settings.toggleOff !== false;
  $("radio-mode").value = settings.mode || "station";
  $("radio-list").value = settings.list || "";
  $("radio-toggle-off").checked = settings.toggleOff !== false;
  $("slot-num").value = String(settings.slot || 1);
  $("slot-mode").value = settings.pressMode || "default";
  $("slot-pagesize").value = settings.pageSize ? String(settings.pageSize) : "";
  $("page-dir").value = settings.dir || "next";
  $("page-num").value = String(settings.page || 1);
  $("page-pagesize").value = settings.pageSize ? String(settings.pageSize) : "";
  $("dial-vol-target").value = settings.target || "sounds";
  $("dial-vol-step").value = String(settings.step || 5);
  $("dial-fx-keep").checked = Boolean(settings.pressKeepPitch);
  $("dial-browse-target").value = settings.target || "voices";
  syncFormVisibility();
}

function syncFormVisibility() {
  $("voice-pick-row").hidden = ($("voice-mode").value || "pick") !== "pick";
  $("say-text-rows").hidden = ($("say-mode").value || "text") !== "text";

  const ck = $("ctrl-kind").value || "last";
  $("ctrl-cat-row").hidden = ck !== "category" && ck !== "queue_cat";
  $("ctrl-mode-row").hidden = ck !== "mode";
  $("ctrl-shuffle-row").hidden = ck !== "queue_cat";

  const fm = $("fx-mode").value || "preset";
  $("fx-preset-row").hidden = fm !== "preset";
  $("fx-setup-row").hidden = fm !== "setup";
  $("fx-toggle-row").hidden = fm === "reset";

  const rm = $("radio-mode").value || "station";
  $("radio-station-row").hidden = rm !== "station";
  $("radio-list-row").hidden = rm !== "random";

  $("page-num-row").hidden = ($("page-dir").value || "next") !== "set";
  $("dial-vol-app-row").hidden = ($("dial-vol-target").value || "sounds") !== "app";
  $("dial-fx-keep-row").hidden = ($("dial-fx-param").value || "speed") !== "speed";
}

let listsSig = "";

function fromPlugin(p) {
  state = p;
  showStatus(p);
  const now = JSON.stringify([
    p.sounds, p.categories, p.toggles, p.voices, p.presets,
    p.setups, p.apps, p.stations, p.simples, p.modes, p.fxKnobs, p.connected,
  ]);
  if (now === listsSig) return;
  listsSig = now;
  fillSoundCatFilter();
  fillSounds();
  fillCategories();
  fillToggles();
  fillVoices();
  fillControlLists();
  fillFx();
  fillRadio();
  fillApps($("app-name"), settings.app || "");
  fillApps($("dial-vol-app"), settings.app || "");
  fillScopeSelect($("slot-scope"), settings.scope);
  fillScopeSelect($("page-scope"), settings.scope);
  fillDialFx();
  syncFormValues();
}

// Event bindings
$("retry").addEventListener("click", () => send("sendToPlugin", { refresh: true }));
$("stop-preview").addEventListener("click", () => send("sendToPlugin", { stopPreview: true }));
$("search").addEventListener("input", fillSounds);
$("sound-cat").addEventListener("change", fillSounds);
$("play-mode").addEventListener("change", (e) => save({ pressMode: e.target.value }));
$("stop-clear-queue").addEventListener("change", (e) => save({ clearQueue: e.target.checked }));
$("category").addEventListener("change", (e) => save({ category: e.target.value }));
$("what").addEventListener("change", (e) => save({ what: e.target.value }));

$("voice-mode").addEventListener("change", (e) => save({ mode: e.target.value }));
$("voice-name").addEventListener("change", (e) => save({ voice: e.target.value }));
$("voice-toggle-off").addEventListener("change", (e) => save({ toggleOff: e.target.checked }));
$("voice-seconds").addEventListener("change", (e) => save({ seconds: Number(e.target.value) || 0 }));

$("say-mode").addEventListener("change", (e) => save({ mode: e.target.value }));
$("say-text").addEventListener("change", (e) => save({ text: e.target.value }));
$("say-label").addEventListener("change", (e) => save({ label: e.target.value }));

$("ctrl-kind").addEventListener("change", (e) => {
  save({ kind: e.target.value });
  fillControlLists();
});
$("ctrl-cat").addEventListener("change", (e) => save({ category: e.target.value }));
$("ctrl-mode").addEventListener("change", (e) => save({ mode: e.target.value }));
$("ctrl-shuffle").addEventListener("change", (e) => save({ shuffle: e.target.checked }));

$("fx-mode").addEventListener("change", (e) => save({ mode: e.target.value }));
$("fx-preset").addEventListener("change", (e) => save({ preset: e.target.value }));
$("fx-setup").addEventListener("change", (e) => save({ setup: e.target.value }));
$("fx-tab").addEventListener("change", (e) => save({ tab: e.target.value }));
$("fx-toggle-off").addEventListener("change", (e) => save({ toggleOff: e.target.checked }));

$("radio-mode").addEventListener("change", (e) => save({ mode: e.target.value }));
$("radio-station").addEventListener("change", (e) => {
  const st = state.stations.find((x) => x.id === e.target.value);
  save({ station: e.target.value, stationName: st?.name || "" });
});
$("radio-list").addEventListener("change", (e) => save({ list: e.target.value }));
$("radio-toggle-off").addEventListener("change", (e) => save({ toggleOff: e.target.checked }));

$("app-name").addEventListener("change", (e) => save({ app: e.target.value }));

$("slot-num").addEventListener("change", (e) => save({ slot: Math.max(1, Math.min(32, Number(e.target.value) || 1)) }));
$("slot-scope").addEventListener("change", (e) => save({ scope: e.target.value }));
$("slot-mode").addEventListener("change", (e) => save({ pressMode: e.target.value }));
$("slot-pagesize").addEventListener("change", (e) => save({ pageSize: Number(e.target.value) || 0 }));

$("page-dir").addEventListener("change", (e) => save({ dir: e.target.value }));
$("page-num").addEventListener("change", (e) => save({ page: Math.max(1, Number(e.target.value) || 1) }));
$("page-scope").addEventListener("change", (e) => save({ scope: e.target.value }));
$("page-pagesize").addEventListener("change", (e) => save({ pageSize: Number(e.target.value) || 0 }));

$("dial-vol-target").addEventListener("change", (e) => save({ target: e.target.value }));
$("dial-vol-app").addEventListener("change", (e) => save({ app: e.target.value }));
$("dial-vol-step").addEventListener("change", (e) => save({ step: Number(e.target.value) || 5 }));

$("dial-fx-param").addEventListener("change", (e) => save({ param: e.target.value }));
$("dial-fx-keep").addEventListener("change", (e) => save({ pressKeepPitch: e.target.checked }));
$("dial-browse-target").addEventListener("change", (e) => save({ target: e.target.value }));

$("get-link").addEventListener("click", (e) => {
  e.preventDefault();
  send("sendToPlugin", { open: "site" });
});

for (const id of ["port", "token"]) {
  $(id).addEventListener("change", () => {
    globals = { port: $("port").value.trim(), token: $("token").value.trim() };
    send("setGlobalSettings", globals);
    send("sendToPlugin", { refresh: true });
  });
}

// Stream Deck calls this when the panel opens
// eslint-disable-next-line no-unused-vars
function connectElgatoStreamDeckSocket(port, inUUID, registerEvent, info, actionInfo) {
  uuid = inUUID;
  const a = JSON.parse(actionInfo);
  actionUUID = a.action;
  actionKind = actionUUID.split(".").pop();
  settings = a.payload?.settings || {};
  document.body.dataset.action = actionKind;
  syncFormValues();

  ws = new WebSocket(`ws://127.0.0.1:${port}`);
  ws.onopen = () => {
    ws.send(JSON.stringify({ event: registerEvent, uuid }));
    send("getGlobalSettings");
    send("sendToPlugin", { refresh: true });
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.event === "sendToPropertyInspector") fromPlugin(msg.payload);
    else if (msg.event === "didReceiveSettings") {
      settings = msg.payload?.settings || {};
      syncFormValues();
    } else if (msg.event === "didReceiveGlobalSettings") {
      globals = msg.payload?.settings || {};
      $("port").value = globals.port || "";
      $("token").value = globals.token || "";
      $("manual").open = Boolean(globals.token);
    }
  };
  // while the panel is open: pick up sounds added in Onion Board, and it starting up
  setInterval(() => send("sendToPlugin", { refresh: true }), 3000);
}
