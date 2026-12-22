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

// ---- the panel's words, in Stream Deck's language: ui/lang/<language>.js sets WORDS
// (scripts, as a page opened from a file can't fetch one). English when there's none.
var WORDS = {};

function t(text) {
  return Object.hasOwn(WORDS, text) ? WORDS[text] : text;
}

// the page's own texts, noted before any list of the user's things is filled in
const STATIC = [];
{
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const n = walk.currentNode;
    const text = n.data.replace(/\s+/g, " ").trim();
    if (text && n.parentElement.tagName !== "SCRIPT") {
      STATIC.push(() => { n.data = n.data.replace(/^(\s*)[^]*?(\s*)$/, (_, a, b) => a + t(text) + b); });
    }
  }
  for (const el of document.querySelectorAll("[placeholder], [title], [aria-label]")) {
    for (const name of ["placeholder", "title", "aria-label"]) {
      const text = el.getAttribute(name);
      if (text) STATIC.push(() => el.setAttribute(name, t(text)));
    }
  }
}

function useLanguage(code, done) {
  if (!/^[a-zA-Z_]{2,5}$/.test(code || "") || code === "en") return done();
  const s = document.createElement("script");
  s.src = `lang/${code}.js`;
  s.onload = () => {
    document.documentElement.lang = code.replace("_", "-");
    for (const put of STATIC) put();
    done();
  };
  s.onerror = done;   // a language the plugin doesn't have: English
  document.head.append(s);
  return undefined;
}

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
