// A key's settings panel in the Stream Deck app. This file: what every part shares. Then
// one script per feature (sounds.js, pages.js, ...), and main.js, which talks to Stream
// Deck. Plain scripts sharing these globals: Stream Deck opens the panel from a
// file, where modules can't load.
"use strict";

const $ = (id) => document.getElementById(id);
let ws = null;
let uuid = "";
let actionUUID = "";
let settings = {};
let globals = {};
// what the plugin (bin/actions.js) sends to pick from
let state = {
  sounds: [], categories: [], toggles: {}, voices: [], presets: [],
  setups: [], apps: [], stations: [], simples: [], modes: [], fxKnobs: {},
};

// each feature's part of the panel:
//   fill()       the lists to pick from (sounds, voices, stations, ...), from `state`
//   values()     the key's settings into the form
//   visibility() rows that only show for some choices
const PANELS = [];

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

// a form control that saves one setting when it changes
function saves(id, toChange) {
  $(id).addEventListener("change", (e) => save(toChange(e.target)));
}

function option(value, text, selected) {
  const o = document.createElement("option");
  o.value = value;
  o.textContent = text;
  o.selected = Boolean(selected);
  return o;
}

// "— Pick … —", every item, and the key's own pick even when it isn't in the list now
function fillPick(sel, placeholder, items, current, missingLabel = current) {
  sel.replaceChildren(option("", placeholder, !current));
  for (const it of items) sel.append(option(it.value, it.label, it.value === current));
  if (current && !items.some((it) => it.value === current)) {
    sel.append(option(current, missingLabel, true));
  }
}

function fillAll() {
  for (const p of PANELS) p.fill?.();
}

function syncFormValues() {
  for (const p of PANELS) p.values?.();
  syncFormVisibility();
}

function syncFormVisibility() {
  for (const p of PANELS) p.visibility?.();
}
