// Run: node --test addons/streamdeck/test/   (Node 24, like Stream Deck's own)
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, rmSync, readFileSync, readdirSync, utimesSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FX_KNOBS, OnionBoard, PROBLEMS, TOGGLES, keyTitle, readConnection, soundImage, configPath } from
  "../com.onionalien.onionboard.sdPlugin/bin/onionboard.js";
import {
  Plugin, PLAY, STOP, RANDOM, TOGGLE, VOICE, SAY, CONTROL, FX, LEVEL, RADIO, APP,
  SLOT, PAGE, DIAL_VOLUME, DIAL_FX, DIAL_BROWSE,
  FAST_POLL_MS, POLL_MS, IDLE_POLL_MS,
} from "../com.onionalien.onionboard.sdPlugin/bin/actions.js";

const TOKEN = "k".repeat(32);
const ROOT = new URL("../com.onionalien.onionboard.sdPlugin/", import.meta.url);

function tempConfig(cfg) {
  const dir = mkdtempSync(join(tmpdir(), "ob-sd-"));
  const path = join(dir, "config.json");
  if (cfg !== undefined) writeFileSync(path, typeof cfg === "string" ? cfg : JSON.stringify(cfg));
  return { dir, path, done: () => rmSync(dir, { recursive: true, force: true }) };
}

// a stand-in for Onion Board's API: answers like soundboard/control/api/remote.py
function fakeApp(state = {}) {
  const s = { playing: [], playing_progress: {}, live: true, voice: false, voice_name: "",
              mic: true, hear: false, hotkeys: true, mic_gate: false, paused: false,
              alerts_on: true, chat_on: true, category: "", volume: 100,
              speed: 1.0, pitch: 0, keep_pitch: false, effects: { bass: 0, reverb: 0 }, preset: "",
              simple: "game", mode: "game", queue: [],
              radio: { available: true, on: false, live: true, hear: true, volume: 100, station: null },
              sounds: [{ id: "s0", name: "Airhorn", color: "#ff5c8a", categories: ["Memes"], duration: 2.0 },
                       { id: "s1", name: "Sad trombone", color: "#1fb6ff", categories: [], duration: 5.0 }],
              categories: ["Memes"],
              voices: [{ name: "Robot", shown: "Robot", saved: false }, { name: "Helium", shown: "Helium", saved: false }],
              presets: ["Canyon", "Underwater"],
              setups: ["Stream"], setupsOn: { sounds: "" },
              apps: [{ name: "Spotify", exe: "Spotify.exe", running: true, sending: false, volume: 80 }],
              stations: [{ id: "st1", name: "Lofi Girl", fav: true, playing: false }],
              calls: [], down: false, ...state };
  s.fetch = async (url, opts) => {
    if (s.delay) await new Promise((done) => { setTimeout(done, s.delay); });
    if (s.down) throw new TypeError("fetch failed");
    const u = new URL(url);
    const action = u.pathname.replace("/api/", "");
    const p = Object.fromEntries(u.searchParams);
    s.calls.push([action, p, opts.headers["X-Token"], u.host]);
    const reply = (status, body) => ({ status, ok: status < 400, json: async () => body });
    if (opts.headers["X-Token"] !== TOKEN) return reply(401, { error: "wrong key" });
    if (action === "status") {
      return reply(200, {
        version: "9.9.9", playing: s.playing, playing_progress: s.playing_progress,
        paused: s.paused, live: s.live, voice: s.voice, voice_name: s.voice_name,
        mic: s.mic, hear: s.hear, hotkeys: s.hotkeys, mic_gate: s.mic_gate,
        alerts_on: s.alerts_on, chat_on: s.chat_on, category: s.category,
        volume: s.volume, speed: s.speed, pitch: s.pitch, keep_pitch: s.keep_pitch,
        effects: s.effects, preset: s.preset, simple: s.simple, mode: s.mode,
        queue: s.queue, radio: s.radio, ...(s.keys ? { keys: s.keys } : {}),
        ...(s.language ? { language: s.language } : {}),
      });
    }
    if (action === "sounds") return reply(200, s.sounds);
    if (action === "categories") return reply(200, s.categories);
    if (action === "voices") return reply(200, { voice: s.voice, voice_name: s.voice_name, voices: s.voices });
    if (action === "effects") {
      if (p.reset) { s.effects = { bass: 0, reverb: 0 }; s.preset = ""; }
      else if (p.preset) { s.preset = p.preset; }
      else {
        for (const k of ["bass", "treble", "muffle", "reverb", "echo", "crunch"]) {
          if (p[k] !== undefined) s.effects[k] = Number(p[k]);
        }
      }
      return reply(200, { effects: s.effects, preset: s.preset, presets: s.presets });
    }
    if (action === "setups") return reply(200, { setups: s.setups, on: s.setupsOn });
    if (action === "setup") {
      s.setupsOn[p.tab || "sounds"] = p.name || "";
      return reply(200, { setups: s.setups, on: s.setupsOn });
    }
    if (action === "apps") return reply(200, s.apps);
    if (action === "app") {
      const a = s.apps.find((x) => x.exe.toLowerCase() === p.name?.toLowerCase() || x.name.toLowerCase() === p.name?.toLowerCase());
      if (!a) return reply(404, { error: "no app" });
      if (p.send) a.sending = p.send === "toggle" ? !a.sending : p.send === "1";
      if (p.volume !== undefined) a.volume = Number(p.volume);
      return reply(200, a);
    }
    if (action === "stations") return reply(200, { stations: s.stations });
    if (action === "mode") {
      if (p.simple) { s.simple = p.simple; s.mode = p.simple; }
      if (p.set) { s.mode = p.set; }
      return reply(200, { simple: s.simple, mode: s.mode, simples: [{ key: "game", label: "Game" }], modes: [] });
    }
    if (action === "key_image" && p.control) {
      return reply(200, { control: p.control, image: `data:image/png;base64,${p.control}-${s.keys}-${p.on}` });
    }
    if (action === "key_image") {
      const m = s.sounds.find((x) => x.id === p.id);
      if (!m) return reply(404, { error: "no such sound" });
      const prog = p.progress ? `-${p.progress}` : "";
      return reply(200, { id: m.id, look: m.look,
                          image: `data:image/png;base64,${m.id}-${m.look}-${p.playing}${prog}` });
    }
    if (action === "play") {
      const m = s.sounds.find((x) => x.id === p.id || x.name.toLowerCase() === p.name?.toLowerCase());
      if (!m) return reply(404, { error: "no such sound" });
      s.playing = [m.id];
      return reply(200, { playing: m.id, name: m.name });
    }
    if (action === "stop") {
      s.playing = p.id ? s.playing.filter((x) => x !== p.id) : [];
      if (!p.id) { s.radio.on = false; s.voice = false; }   // a plain stop: the radio and voices too
      return reply(200, { stopped: p.id || "all" });
    }
    if (action === "stop_sounds") { s.playing = []; s.queue = []; return reply(200, { stopped: "sounds" }); }
    if (action === "queue") {
      if (p.clear) s.queue = [];
      else if (p.id) s.queue.push({ id: p.id, name: p.id });
      return reply(200, { queue: s.queue });
    }
    if (action === "random") return reply(200, { playing: "s1", name: "Sad trombone" });
    if (action === "last") return reply(200, { playing: "s0", name: "Airhorn" });
    if (action === "replay") return reply(200, { saved: true });
    if (action === "say") return reply(200, { saying: p.text || "ok" });
    if (action === "category") {
      if (p.name !== undefined) s.category = p.name;
      else if (p.step === "next") s.category = s.categories[0] || "";
      return reply(200, { category: s.category });
    }
    if (action === "volume") { s.volume = Number(p.set ?? s.volume); return reply(200, { volume: s.volume }); }
    if (action === "speed") {
      if (p.set !== undefined) s.speed = Number(p.set);
      if (p.keep === "toggle") s.keep_pitch = !s.keep_pitch;
      return reply(200, { speed: s.speed, keep_pitch: s.keep_pitch });
    }
    if (action === "pitch") { s.pitch = Number(p.set ?? s.pitch); return reply(200, { pitch: s.pitch }); }
    if (action === "reset") { s.speed = 1.0; s.pitch = 0; s.preset = ""; return reply(200, { speed: 1.0, pitch: 0 }); }
    if (action === "voice") {
      if (p.name) { s.voice = true; s.voice_name = p.name; }
      else if (p.random) { s.voice = true; s.voice_name = "Helium"; }
      else { s.voice = p.on === "toggle" ? !s.voice : p.on === "1"; }
      return reply(200, { voice: s.voice, voice_name: s.voice_name });
    }
    if (action === "radio") {
      if (p.id) { s.radio.on = true; s.radio.station = s.stations.find((x) => x.id === p.id) || { id: p.id, name: p.id }; }
      else { s.radio.on = p.on === "toggle" ? !s.radio.on : p.on === "1"; }
      return reply(200, s.radio);
    }
    if (action === "radio_random") { s.radio.on = true; return reply(200, s.radio); }
    if (action === "radio_star") return reply(200, { fav: true });
    if (action === "radio_live" || action === "radio_hear") {
      const k = action.slice(6);
      s.radio[k] = p.on === "toggle" ? !s.radio[k] : p.on === "1";
      return reply(200, s.radio);
    }
    if (action === "radio_volume") { s.radio.volume = Number(p.set ?? s.radio.volume); return reply(200, s.radio); }
    if (action === "alerts") { s.alerts_on = p.on === "toggle" ? !s.alerts_on : p.on === "1"; return reply(200, { on: s.alerts_on }); }
    if (action === "chat_rules") { s.chat_on = p.on === "1"; return reply(200, { rules: { on: s.chat_on } }); }
    if (["live", "mic", "hotkeys", "hear", "mic_gate"].includes(action)) {
      s[action] = p.on === "toggle" ? !s[action] : p.on === "1";
      return reply(200, { [action]: s[action] });
    }
    if (action === "pause") {
      s.paused = p.on === "toggle" ? !s.paused : p.on === "1";
      return reply(200, { paused: s.paused });
    }
    return reply(404, { error: "unknown" });
  };
  return s;
}

function setup(cfg = { api_enabled: true, api_port: 7575, api_token: TOKEN }, app = fakeApp()) {
  const conf = tempConfig(cfg);
  const sent = [];
  const board = new OnionBoard({ path: conf.path, fetch: app.fetch });
  // no real timers: the tests call tick() themselves
  const timers = { setTimeout: () => 1, clearTimeout: () => {} };
  const plugin = new Plugin((m) => sent.push(m), { board, timers });
  return { plugin, sent, app, conf, board };
}

const appear = (action, context, settings = {}) =>
  ({ event: "willAppear", action, context, payload: { settings } });
const of = (sent, event, context) => sent.filter((m) => m.event === event && m.context === context);

test("finds the port and key in Onion Board's config.json", async () => {
  const c = tempConfig("\uFEFF" + JSON.stringify({ api_enabled: true, api_port: 8000, api_token: "abc" }));
  try {
    assert.deepEqual(await readConnection(c.path), { enabled: true, port: 8000, token: "abc" });
    writeFileSync(c.path, JSON.stringify({ api_port: "x" }));
    assert.deepEqual(await readConnection(c.path), { enabled: false, port: 7474, token: "" });
    writeFileSync(c.path, "{half a file");
    assert.equal(await readConnection(c.path), null);
    assert.equal(await readConnection(join(c.dir, "nope.json")), null);
  } finally {
    c.done();
  }
  assert.match(configPath({ APPDATA: "X:\\appdata" }), /OnionBoard[\\/]config\.json$/);
});

test("says what's wrong: not installed, Remote off, not running, wrong key", async () => {
  const app = fakeApp();
  const none = new OnionBoard({ path: join(tmpdir(), "no-such-dir-ob", "config.json"), fetch: app.fetch });
  assert.equal((await none.call("status")).problem, "no_app");

  const c = tempConfig({ api_enabled: false, api_token: TOKEN });
  try {
    const b = new OnionBoard({ path: c.path, fetch: app.fetch });
    assert.equal((await b.call("status")).problem, "remote_off");
    assert.equal(app.calls.length, 0);   // never knocks while Remote is off

    // turned on in Settings: picked up without restarting Stream Deck
    writeFileSync(c.path, JSON.stringify({ api_enabled: true, api_port: 7575, api_token: TOKEN }));
    utimesSync(c.path, new Date(), new Date(Date.now() + 5000));
    const ok = await b.call("status");
    assert.ok(ok.ok);
    assert.deepEqual(app.calls.at(-1).slice(2), [TOKEN, "127.0.0.1:7575"]);

    app.down = true;
    assert.equal((await b.call("status")).problem, "not_running");
    app.down = false;

    b.setManual({ port: "7575", token: "wrong" });
    assert.equal((await b.call("status")).problem, "bad_key");
    b.setManual({ token: "" });   // emptied: back to reading config.json
    assert.ok((await b.call("status")).ok);
  } finally {
    c.done();
  }
});

test("a Play key shows its sound's name and colour, and lights up while it plays", async () => {
  const { plugin, sent, app, conf } = setup();
  try {
    await plugin.handle(appear(PLAY, "k1", { sound: "s1", name: "Sad trombone" }));
    await plugin.tick();
    assert.equal(of(sent, "setTitle", "k1").at(-1).payload.title, "Sad\ntrombone");
    const idle = of(sent, "setImage", "k1").at(-1).payload.image;
    assert.equal(idle, soundImage({ color: "#1fb6ff" }));

    await plugin.handle({ event: "keyDown", action: PLAY, context: "k1",
                          payload: { settings: { sound: "s1", name: "Sad trombone" } } });
    assert.deepEqual(app.calls.find((c) => c[0] === "play")[1], { id: "s1" });
    assert.equal(of(sent, "setImage", "k1").at(-1).payload.image,
                 soundImage({ color: "#1fb6ff", playing: true }));

    // nothing changed: nothing more is sent to Stream Deck
    const before = sent.length;
    await plugin.tick();
    assert.equal(sent.length, before);

    app.playing = [];
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k1").at(-1).payload.image, idle);
  } finally {
    conf.done();
  }
});

test("a Play key whose pad was made again plays it by name; no sound picked shows an alert", async () => {
  const { plugin, sent, app, conf } = setup();
  try {
    await plugin.handle({ event: "keyDown", action: PLAY, context: "k1",
                          payload: { settings: { sound: "old-id", name: "airhorn" } } });
    assert.deepEqual(app.calls.filter((c) => c[0] === "play").map((c) => c[1]),
                     [{ id: "old-id" }, { name: "airhorn" }]);
    assert.deepEqual(app.playing, ["s0"]);
    await plugin.handle({ event: "keyDown", action: PLAY, context: "k2", payload: { settings: {} } });
    assert.equal(of(sent, "showAlert", "k2").length, 1);
  } finally {
    conf.done();
  }
});

test("Stop, Random and a switch do what they say", async () => {
  const { plugin, sent, app, conf } = setup();
  try {
    app.playing = ["s0"];
    await plugin.handle({ event: "keyDown", action: STOP, context: "a", payload: { settings: {} } });
    assert.deepEqual(app.playing, []);
    assert.equal(of(sent, "showOk", "a").length, 1);

    const random = async (settings) => {
      await plugin.handle({ event: "keyDown", action: RANDOM, context: "r", payload: { settings } });
      return app.calls.filter((c) => c[0] === "random").at(-1)[1];
    };
    assert.deepEqual(await random({}), {});                      // the category showing
    assert.deepEqual(await random({ category: "*" }), {});
    assert.deepEqual(await random({ category: "" }), { category: "" });   // any sound
    assert.deepEqual(await random({ category: "Memes" }), { category: "Memes" });

    await plugin.handle(appear(TOGGLE, "t", { what: "voice" }));
    await plugin.tick();
    assert.deepEqual(of(sent, "setState", "t").at(-1).payload, { state: 1 });   // off
    assert.equal(of(sent, "setTitle", "t").at(-1).payload.title, "Voice\nOff");
    await plugin.handle({ event: "keyDown", action: TOGGLE, context: "t",
                          payload: { settings: { what: "voice" } } });
    assert.equal(app.voice, true);
    assert.deepEqual(of(sent, "setState", "t").at(-1).payload, { state: 0 });
    assert.equal(of(sent, "setTitle", "t").at(-1).payload.title, "Voice\nOn");

    // changed in the app (or by its own hotkey): the key follows
    app.hotkeys = false;
    await plugin.handle(appear(TOGGLE, "h", { what: "hotkeys" }));
    await plugin.tick();
    assert.deepEqual(of(sent, "setState", "h").at(-1).payload, { state: 1 });
  } finally {
    conf.done();
  }
});

test("a title the user typed isn't written over", async () => {
  const { plugin, sent, conf } = setup();
  try {
    await plugin.handle(appear(PLAY, "k", { sound: "s0", name: "Airhorn" }));
    await plugin.tick();
    await plugin.handle({ event: "titleParametersDidChange", context: "k", action: PLAY,
                          payload: { title: "Airhorn" } });   // ours, echoed back
    await plugin.handle({ event: "titleParametersDidChange", context: "k", action: PLAY,
                          payload: { title: "HONK" } });
    const n = of(sent, "setTitle", "k").length;
    plugin.sounds.get("s0").name = "Air horn";
    plugin.shown.delete("k");
    await plugin.draw("k");
    assert.equal(of(sent, "setTitle", "k").length, n);
    await plugin.handle({ event: "titleParametersDidChange", context: "k", action: PLAY,
                          payload: { title: "" } });   // cleared: the sound's name again
    assert.equal(of(sent, "setTitle", "k").at(-1).payload.title, "Air horn");
  } finally {
    conf.done();
  }
});

test("Onion Board closed: keys go grey with a !, the panel says why", async () => {
  const app = fakeApp({ down: true });
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    await plugin.handle(appear(PLAY, "k", { sound: "s0", name: "Airhorn" }));
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image,
                 soundImage({ color: undefined, problem: "not_running" }));
    assert.equal(of(sent, "setTitle", "k").at(-1).payload.title, "Airhorn");   // from settings
    await plugin.handle({ event: "propertyInspectorDidAppear", action: PLAY, context: "k" });
    const pi = of(sent, "sendToPropertyInspector", "k").at(-1).payload;
    assert.equal(pi.connected, false);
    assert.equal(pi.problem, "not_running");
    assert.match(pi.message, /isn't running/);

    app.down = false;
    await plugin.handle({ event: "sendToPlugin", action: PLAY, context: "k", payload: { refresh: true } });
    const ok = of(sent, "sendToPropertyInspector", "k").at(-1).payload;
    assert.equal(ok.connected, true);
    assert.equal(ok.version, "9.9.9");
    assert.deepEqual(ok.sounds.map((s) => s.name), ["Airhorn", "Sad trombone"]);
    assert.deepEqual(ok.categories, ["Memes"]);
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image, soundImage({ color: "#ff5c8a" }));
  } finally {
    conf.done();
  }
});

test("the last key gone stops asking Onion Board", async () => {
  const { plugin, conf } = setup();
  let cleared = 0;
  plugin.timers = { setTimeout: () => 7, clearTimeout: () => { cleared += 1; } };
  try {
    await plugin.handle(appear(STOP, "a"));
    assert.equal(plugin.timer, 7);
    await plugin.handle({ event: "willDisappear", action: STOP, context: "a" });
    assert.equal(plugin.timer, null);
    assert.equal(cleared, 1);
  } finally {
    conf.done();
  }
});

test("names wrap to fit a key", () => {
  assert.equal(keyTitle("Airhorn"), "Airhorn");
  assert.equal(keyTitle("Sad trombone"), "Sad\ntrombone");
  assert.equal(keyTitle("Bruh"), "Bruh");
  assert.equal(keyTitle("Supercalifragilistic"), "Supercali\nfragilist\nic");
  assert.equal(keyTitle("one two three four five six seven eight nine"), "one two\nthree\nfour fiv…");
  assert.equal(keyTitle(""), "");
});

test("the manifest's pictures, layouts and files exist", () => {
  const m = JSON.parse(readFileSync(new URL("manifest.json", ROOT), "utf8"));
  const exists = (p, exts) => exts.some((e) => {
    try { readFileSync(new URL(p + e, ROOT)); return true; } catch { return false; }
  });
  const pics = [m.Icon, m.CategoryIcon, ...m.Actions.flatMap((a) => [a.Icon, ...a.States.map((s) => s.Image)])];
  for (const p of pics) assert.ok(exists(p, [".svg", ".png"]), p);
  for (const a of m.Actions) {
    if (a.Encoder?.layout) {
      const layout = JSON.parse(readFileSync(new URL(a.Encoder.layout, ROOT), "utf8"));
      assert.ok(Array.isArray(layout.items) && layout.items.length > 0, a.Encoder.layout);
    }
  }
  assert.ok(exists(m.CodePath, [""]) && exists(m.PropertyInspectorPath, [""]));
  assert.deepEqual(m.Actions.map((a) => a.UUID), [
    PLAY, STOP, RANDOM, TOGGLE, VOICE, SAY, CONTROL, FX, LEVEL, RADIO, APP,
    SLOT, PAGE, DIAL_VOLUME, DIAL_FX, DIAL_BROWSE,
  ]);
});

test("a play key shows the pad as Onion Board draws it, and fetches it again only when it changes", async () => {
  const app = fakeApp();
  app.sounds = app.sounds.map((x) => ({ ...x, look: "a1" }));
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    await plugin.handle(appear(PLAY, "k", { sound: "s0", name: "Airhorn" }));
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image, "data:image/png;base64,s0-a1-0");
    assert.equal(of(sent, "setTitle", "k").at(-1)?.payload.title ?? "", "");   // the name is in the picture
    const asked = () => app.calls.filter(([a]) => a === "key_image").length;
    const n = asked();
    await plugin.tick();
    assert.equal(asked(), n);                                   // kept, not fetched every second
    app.playing = ["s0"];
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image, "data:image/png;base64,s0-a1-1");
    app.playing = [];
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image, "data:image/png;base64,s0-a1-0");
    assert.equal(asked(), n + 1);                               // the idle one was kept too
    app.sounds[0] = { ...app.sounds[0], look: "b2" };            // renamed / new picture / theme
    plugin.soundsAt = 0;
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image, "data:image/png;base64,s0-b2-0");
    assert.ok(![...plugin.cards.keys()].some((k) => k.includes("|a1|")));
    app.down = true;                                            // can't be reached: the grey key
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k").at(-1).payload.image,
                 soundImage({ color: "#ff5c8a", problem: plugin.problem }));
  } finally {
    conf.done();
  }
});

test("Stop, Random and switch keys are cards Onion Board draws, kept until the theme changes", async () => {
  const app = fakeApp({ keys: "t1", voice: true });
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    await plugin.handle(appear(STOP, "s"));
    await plugin.handle(appear(RANDOM, "r"));
    await plugin.handle(appear(TOGGLE, "v", { what: "voice" }));
    await plugin.tick();
    assert.equal(of(sent, "setImage", "s").at(-1).payload.image, "data:image/png;base64,stop-t1-0");
    assert.equal(of(sent, "setImage", "r").at(-1).payload.image, "data:image/png;base64,random-t1-0");
    assert.equal(of(sent, "setImage", "v").at(-1).payload.image, "data:image/png;base64,voice-t1-1");
    assert.equal(of(sent, "setTitle", "v").at(-1).payload.title, "");   // the card says it
    const asked = () => app.calls.filter(([a]) => a === "key_image").length;
    const n = asked();
    plugin.soundsAt = 0;                  // the sound list coming in again keeps them
    await plugin.tick();
    assert.equal(asked(), n);
    await plugin.handle({ event: "keyDown", action: TOGGLE, context: "v", payload: { settings: { what: "voice" } } });
    assert.equal(of(sent, "setImage", "v").at(-1).payload.image, "data:image/png;base64,voice-t1-0");
    app.keys = "t2";                      // another theme or language: drawn again
    await plugin.tick();
    assert.equal(of(sent, "setImage", "s").at(-1).payload.image, "data:image/png;base64,stop-t2-0");
    app.down = true;                      // can't be reached: back to the plugin's own pictures
    await plugin.tick();
    assert.deepEqual(of(sent, "setImage", "s").at(-1).payload, { target: 0 });
    assert.deepEqual(of(sent, "setImage", "v").at(-1).payload, { target: 0 });
    assert.equal(of(sent, "setTitle", "v").at(-1).payload.title, "Voice\nOff");
  } finally {
    conf.done();
  }
});


test("Play sound press modes: toggle, hold-to-play, queue, solo, and live progress", async () => {
  const app = fakeApp();
  app.sounds = app.sounds.map((x) => ({ ...x, look: "a1" }));
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    // toggle mode: plays when stopped, stops when playing
    await plugin.handle(appear(PLAY, "k1", { sound: "s0", pressMode: "toggle" }));
    await plugin.tick();
    await plugin.handle({ event: "keyDown", action: PLAY, context: "k1", payload: { settings: { sound: "s0", pressMode: "toggle" } } });
    assert.deepEqual(app.playing, ["s0"]);
    await plugin.handle({ event: "keyDown", action: PLAY, context: "k1", payload: { settings: { sound: "s0", pressMode: "toggle" } } });
    assert.deepEqual(app.playing, []);

    // hold-to-play: keyDown plays, keyUp stops
    await plugin.handle(appear(PLAY, "k2", { sound: "s1", pressMode: "hold" }));
    await plugin.handle({ event: "keyDown", action: PLAY, context: "k2", payload: { settings: { sound: "s1", pressMode: "hold" } } });
    assert.deepEqual(app.playing, ["s1"]);
    await plugin.handle({ event: "keyUp", action: PLAY, context: "k2", payload: { settings: { sound: "s1", pressMode: "hold" } } });
    assert.deepEqual(app.playing, []);

    // queue mode
    await plugin.handle({ event: "keyDown", action: PLAY, context: "k1", payload: { settings: { sound: "s0", pressMode: "queue" } } });
    assert.equal(app.queue.length, 1);

    // live playback progress on long sounds (>= 3s)
    app.playing = ["s1"];
    app.playing_progress = { s1: 0.42 };
    await plugin.tick();
    assert.equal(of(sent, "setImage", "k2").at(-1).payload.image, "data:image/png;base64,s1-a1-1-0.4");
  } finally {
    conf.done();
  }
});

test("expanded switches, voice picker, say, control, fx, radio, and app actions", async () => {
  const app = fakeApp({ keys: "t1" });
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    // expanded switches
    await plugin.handle(appear(TOGGLE, "h", { what: "hear" }));
    await plugin.handle(appear(TOGGLE, "mg", { what: "mic_gate" }));
    await plugin.handle(appear(TOGGLE, "p", { what: "pause" }));
    await plugin.handle(appear(TOGGLE, "al", { what: "alerts" }));
    await plugin.handle(appear(TOGGLE, "ch", { what: "chat" }));
    await plugin.tick();
    await plugin.handle({ event: "keyDown", action: TOGGLE, context: "h", payload: { settings: { what: "hear" } } });
    assert.equal(app.hear, true);
    await plugin.handle({ event: "keyDown", action: TOGGLE, context: "al", payload: { settings: { what: "alerts" } } });
    assert.equal(app.alerts_on, false);
    await plugin.handle({ event: "keyDown", action: TOGGLE, context: "ch", payload: { settings: { what: "chat" } } });
    assert.equal(app.chat_on, false);

    // voice picker (on + toggle off)
    await plugin.handle(appear(VOICE, "v", { mode: "pick", voice: "Robot", seconds: 30, toggleOff: true }));
    await plugin.handle({ event: "keyDown", action: VOICE, context: "v", payload: { settings: { mode: "pick", voice: "Robot", seconds: 30, toggleOff: true } } });
    assert.equal(app.voice, true);
    assert.equal(app.voice_name, "Robot");
    await plugin.handle({ event: "keyDown", action: VOICE, context: "v", payload: { settings: { mode: "pick", voice: "Robot", seconds: 30, toggleOff: true } } });
    assert.equal(app.voice, false);

    // say (TTS)
    await plugin.handle({ event: "keyDown", action: SAY, context: "say1", payload: { settings: { mode: "text", text: "Hello chat" } } });
    assert.ok(app.calls.some(([a, p]) => a === "say" && p.text === "Hello chat"));

    // control: replay, category, mode
    await plugin.handle({ event: "keyDown", action: CONTROL, context: "c1", payload: { settings: { kind: "replay" } } });
    assert.ok(app.calls.some(([a]) => a === "replay"));
    await plugin.handle({ event: "keyDown", action: CONTROL, context: "c2", payload: { settings: { kind: "category", category: "Memes" } } });
    assert.equal(app.category, "Memes");
    await plugin.handle({ event: "keyDown", action: CONTROL, context: "c3", payload: { settings: { kind: "mode", mode: "voice" } } });
    assert.equal(app.simple, "voice");

    // fx preset & setup & reset
    await plugin.handle({ event: "keyDown", action: FX, context: "fx1", payload: { settings: { mode: "preset", preset: "Canyon" } } });
    assert.equal(app.preset, "Canyon");
    await plugin.handle({ event: "keyDown", action: FX, context: "fx2", payload: { settings: { mode: "setup", setup: "Stream", tab: "sounds" } } });
    assert.equal(app.setupsOn.sounds, "Stream");
    await plugin.handle({ event: "keyDown", action: FX, context: "fx3", payload: { settings: { mode: "reset" } } });
    assert.equal(app.preset, "");

    // radio & app audio
    await plugin.handle({ event: "keyDown", action: RADIO, context: "r1", payload: { settings: { mode: "station", station: "st1" } } });
    assert.equal(app.radio.on, true);
    await plugin.handle({ event: "keyDown", action: APP, context: "a1", payload: { settings: { app: "Spotify.exe" } } });
    assert.equal(app.apps[0].sending, true);
    assert.ok(sent.length > 0);
  } finally {
    conf.done();
  }
});

test("Dynamic sound slots and Dynamic page mirror categories and paginate cleanly", async () => {
  const app = fakeApp({
    sounds: [
      { id: "s0", name: "One", color: "#ff0000", categories: ["Memes"], look: "l0" },
      { id: "s1", name: "Two", color: "#00ff00", categories: ["Memes"], look: "l1" },
      { id: "s2", name: "Three", color: "#0000ff", categories: ["Memes"], look: "l2" },
    ],
    category: "Memes",
  });
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    await plugin.handle(appear(SLOT, "sl1", { slot: 1, scope: "*" }));
    await plugin.handle(appear(SLOT, "sl2", { slot: 2, scope: "*" }));
    await plugin.handle(appear(PAGE, "pg", { dir: "next", scope: "*" }));
    await plugin.tick();

    // Page 1 shows s0 and s1
    assert.equal(of(sent, "setImage", "sl1").at(-1).payload.image, "data:image/png;base64,s0-l0-0");
    assert.equal(of(sent, "setImage", "sl2").at(-1).payload.image, "data:image/png;base64,s1-l1-0");

    // Step to page 2: slot 1 shows s2, slot 2 is empty
    await plugin.handle({ event: "keyDown", action: PAGE, context: "pg", payload: { settings: { dir: "next", scope: "*" } } });
    assert.equal(of(sent, "setImage", "sl1").at(-1).payload.image, "data:image/png;base64,s2-l2-0");

    // Pressing slot 1 plays s2
    await plugin.handle({ event: "keyDown", action: SLOT, context: "sl1", payload: { settings: { slot: 1, scope: "*" } } });
    assert.deepEqual(app.playing, ["s2"]);

    // Changing active category resets page back to 1
    app.category = "";
    await plugin.tick();
    assert.equal(plugin.pages.get("*"), 0);
  } finally {
    conf.done();
  }
});

test("Stream Deck+ dials adjust volume, speed/pitch/FX, and browse voices/categories", async () => {
  const app = fakeApp();
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    // Volume dial
    await plugin.handle(appear(DIAL_VOLUME, "dv", { target: "sounds", step: 10 }));
    await plugin.tick();
    assert.equal(of(sent, "setFeedback", "dv").at(-1).payload.value, "100%");
    await plugin.handle({ event: "dialRotate", action: DIAL_VOLUME, context: "dv", payload: { settings: { target: "sounds", step: 10 }, ticks: 2 } });
    assert.equal(app.volume, 120);
    assert.equal(of(sent, "setFeedback", "dv").at(-1).payload.value, "120%");
    await plugin.handle({ event: "dialDown", action: DIAL_VOLUME, context: "dv", payload: { settings: { target: "sounds", step: 10 } } });
    assert.equal(app.live, false);
    await plugin.handle({ event: "touchTap", action: DIAL_VOLUME, context: "dv", payload: { settings: { target: "sounds", step: 10 } } });
    assert.equal(app.volume, 100);

    // FX dial (pitch)
    await plugin.handle(appear(DIAL_FX, "df", { param: "pitch" }));
    await plugin.tick();
    await plugin.handle({ event: "dialRotate", action: DIAL_FX, context: "df", payload: { settings: { param: "pitch" }, ticks: 3 } });
    assert.equal(app.pitch, 3);
    assert.equal(of(sent, "setFeedback", "df").at(-1).payload.value, "+3 st");
    await plugin.handle({ event: "dialDown", action: DIAL_FX, context: "df", payload: { settings: { param: "pitch" } } });
    assert.equal(app.pitch, 0);

    // Browse dial (voices)
    await plugin.handle(appear(DIAL_BROWSE, "db", { target: "voices" }));
    plugin.extrasAt = 0;
    await plugin.tick();
    await plugin.handle({ event: "dialRotate", action: DIAL_BROWSE, context: "db", payload: { settings: { target: "voices" }, ticks: 1 } });
    assert.equal(of(sent, "setFeedback", "db").at(-1).payload.value, "Helium");
    await plugin.handle({ event: "dialDown", action: DIAL_BROWSE, context: "db", payload: { settings: { target: "voices" } } });
    assert.equal(app.voice, true);
    assert.equal(app.voice_name, "Helium");

    // Adaptive polling intervals
    app.playing = ["s0"];
    await plugin.tick();
    assert.equal(plugin.nextPollMs(), FAST_POLL_MS);
    app.playing = [];
    plugin.fastUntil = 0;
    await plugin.tick();
    assert.equal(plugin.nextPollMs(), POLL_MS);
    app.down = true;
    await plugin.tick();
    assert.equal(plugin.nextPollMs(), IDLE_POLL_MS);
  } finally {
    conf.done();
  }
});

// Onion Board takes a moment to answer; events keep coming meanwhile
const slowApp = (state = {}) => fakeApp({ delay: 30, ...state });
const down = (action, context, settings = {}, more = {}) =>
  ({ event: "keyDown", action, context, payload: { settings, ...more } });
const up = (action, context, settings = {}, more = {}) =>
  ({ event: "keyUp", action, context, payload: { settings, ...more } });
const turn = (action, context, settings, ticks) =>
  ({ event: "dialRotate", action, context, payload: { settings, ticks } });
const ran = (app, action) => app.calls.filter(([a]) => a === action).map(([, p]) => p);

test("a Hold key let go before Onion Board has answered still stops its sound", async () => {
  const app = slowApp();
  const { plugin, conf } = setup(undefined, app);
  const settings = { sound: "s1", pressMode: "hold" };
  try {
    await plugin.handle(appear(PLAY, "k", settings));
    await Promise.all([plugin.handle(down(PLAY, "k", settings)), plugin.handle(up(PLAY, "k", settings))]);
    assert.deepEqual(ran(app, "stop"), [{ id: "s1" }]);
    assert.deepEqual(app.playing, []);

    // tapped twice quickly: the second one is stopped too
    await Promise.all([down, up, down, up].map((f) => plugin.handle(f(PLAY, "k", settings))));
    assert.deepEqual(app.playing, []);

    // held on: it plays until it's let go
    await plugin.handle(down(PLAY, "k", settings));
    assert.deepEqual(app.playing, ["s1"]);
    await plugin.handle(up(PLAY, "k", settings));
    assert.deepEqual(app.playing, []);

    // a Dynamic slot too
    const slot = { slot: 1, scope: "", pressMode: "hold" };
    await plugin.handle(appear(SLOT, "sl", slot));
    await plugin.tick();
    await Promise.all([plugin.handle(down(SLOT, "sl", slot)), plugin.handle(up(SLOT, "sl", slot))]);
    assert.equal(ran(app, "stop").at(-1).id, "s0");
    assert.deepEqual(app.playing, []);
  } finally {
    conf.done();
  }
});

test("Hold to play in a Multi Action plays the sound: nobody holds it there", async () => {
  const app = slowApp();
  const { plugin, conf } = setup(undefined, app);
  const settings = { sound: "s1", pressMode: "hold" };
  try {
    await plugin.handle(appear(PLAY, "m", settings));
    await Promise.all([down, up].map((f) => plugin.handle(f(PLAY, "m", settings, { isInMultiAction: true }))));
    assert.deepEqual(app.playing, ["s1"]);
  } finally {
    conf.done();
  }
});

test("fast turns of a dial all count", async () => {
  const app = slowApp();
  const { plugin, sent, conf } = setup(undefined, app);
  const spin = (action, context, settings, turns) =>
    Promise.all(turns.map((n) => plugin.handle(turn(action, context, settings, n))));
  const dials = [
    [DIAL_VOLUME, { target: "sounds", step: 5 }, () => app.volume, 120, "120%"],
    [DIAL_VOLUME, { target: "radio", step: 5 }, () => app.radio.volume, 120, "Muted (120%)"],
    [DIAL_VOLUME, { target: "app", app: "Spotify.exe", step: 5 }, () => app.apps[0].volume, 100, "Muted (100%)"],
    [DIAL_FX, { param: "speed" }, () => app.speed, 1.2, "1.20x"],
    [DIAL_FX, { param: "pitch" }, () => app.pitch, 4, "+4 st"],
    [DIAL_FX, { param: "bass" }, () => app.effects.bass, 4, "+4 dB"],
  ];
  try {
    for (const [i, [action, settings]] of dials.entries()) await plugin.handle(appear(action, `d${i}`, settings));
    await plugin.tick();
    for (const [i, [action, settings, now, want, shown]] of dials.entries()) {
      await spin(action, `d${i}`, settings, [1, 1, 1, 1]);
      assert.equal(now(), want, JSON.stringify(settings));
      assert.equal(of(sent, "setFeedback", `d${i}`).at(-1).payload.value, shown);
    }
    // the dial shows it at once, not when Onion Board answers
    const turning = plugin.handle(turn(DIAL_VOLUME, "d0", dials[0][1], 2));
    assert.equal(of(sent, "setFeedback", "d0").at(-1).payload.value, "130%");
    await turning;
    // one request at a time, with the newest level: not one per click
    app.calls.length = 0;
    await spin(DIAL_VOLUME, "d0", dials[0][1], Array(12).fill(-1));
    assert.equal(app.volume, 70);
    assert.ok(ran(app, "volume").length <= 3, `${ran(app, "volume").length} requests`);
    // changed in the app afterwards: the dial goes on from there
    app.volume = 40;
    await plugin.tick();
    await spin(DIAL_VOLUME, "d0", dials[0][1], [1]);
    assert.equal(app.volume, 45);
    // a turn, then a tap on the screen at once: the tap wins
    await Promise.all([
      plugin.handle(turn(DIAL_VOLUME, "d0", dials[0][1], 3)),
      plugin.handle({ event: "touchTap", action: DIAL_VOLUME, context: "d0", payload: { settings: dials[0][1] } }),
    ]);
    assert.equal(app.volume, 100);
    // it couldn't be sent: the dial doesn't go on from a level that was never set
    app.down = true;
    await spin(DIAL_VOLUME, "d0", dials[0][1], [1, 1]);
    app.down = false;
    await plugin.tick();
    assert.equal(of(sent, "setFeedback", "d0").at(-1).payload.value, "100%");
  } finally {
    conf.done();
  }
});

test("a dial never pulls a higher level down", async () => {
  const app = fakeApp({ volume: 300, speed: 3 });
  const { plugin, conf } = setup(undefined, app);
  const vol = { target: "sounds", step: 5 };
  try {
    await plugin.handle(appear(DIAL_VOLUME, "v", vol));
    await plugin.handle(appear(DIAL_FX, "s", { param: "speed" }));
    await plugin.tick();
    await plugin.handle(turn(DIAL_VOLUME, "v", vol, 1));
    assert.equal(app.volume, 300);
    await plugin.handle(turn(DIAL_VOLUME, "v", vol, -1));
    assert.equal(app.volume, 295);
    app.volume = 195;
    await plugin.tick();
    await plugin.handle(turn(DIAL_VOLUME, "v", vol, 4));
    assert.equal(app.volume, 200);   // turning up still ends at 200 %
    await plugin.handle(turn(DIAL_FX, "s", { param: "speed" }, 1));
    assert.equal(app.speed, 3);
  } finally {
    conf.done();
  }
});

test("Stop preview and Solo stop sounds, not the radio or a voice", async () => {
  const app = fakeApp({ voice: true, voice_name: "Robot" });
  app.radio.on = true;
  const { plugin, conf } = setup(undefined, app);
  const panel = (payload) => plugin.handle({ event: "sendToPlugin", action: PLAY, context: "k", payload });
  try {
    await panel({ preview: "s1" });
    app.playing = ["s0", "s1"];
    await panel({ stopPreview: true });
    assert.deepEqual(app.playing, ["s0"]);   // only the one previewed
    assert.ok(app.radio.on && app.voice);

    await plugin.handle(down(PLAY, "k", { sound: "s1", pressMode: "solo" }));
    assert.deepEqual(app.playing, ["s1"]);
    assert.equal(ran(app, "stop_sounds").length, 1);
    assert.ok(app.radio.on && app.voice);
  } finally {
    conf.done();
  }
});

test("On or Off picked for a Switch in a Multi Action is what it does", async () => {
  const app = fakeApp();
  const { plugin, sent, conf } = setup(undefined, app);
  const multi = (what, state) => plugin.handle(
    down(TOGGLE, "m", { what }, { isInMultiAction: true, userDesiredState: state }));
  const read = { live: () => app.live, voice: () => app.voice, mic: () => app.mic, hotkeys: () => app.hotkeys,
                 hear: () => app.hear, mic_gate: () => app.mic_gate, pause: () => app.paused,
                 radio: () => app.radio.on, radio_live: () => app.radio.live, radio_hear: () => app.radio.hear,
                 alerts: () => app.alerts_on, chat: () => app.chat_on };
  try {
    for (const [what, now] of Object.entries(read)) {
      for (const [state, want] of [[0, true], [0, true], [1, false], [1, false]]) {
        await multi(what, state);
        assert.equal(now(), want, `${what} ${want ? "on" : "off"}`);
      }
    }
    // on a key of its own it still flips
    await plugin.handle(down(TOGGLE, "t", { what: "live" }, { isInMultiAction: false }));
    assert.equal(app.live, true);
    assert.equal(of(sent, "showAlert", "m").length, 0);
  } finally {
    conf.done();
  }
});

test("a press or an opened panel during a poll shows what's true after it", async () => {
  const app = slowApp({ keys: "t1" });
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    // a panel opened while the first poll is on its way
    await plugin.handle(appear(STOP, "s"));
    const first = plugin.tick();
    await plugin.handle({ event: "propertyInspectorDidAppear", action: STOP, context: "s" });
    const pi = of(sent, "sendToPropertyInspector", "s")[0].payload;
    assert.equal(pi.connected, true);
    assert.equal(pi.voices.length, 2);
    await first;

    // a press while a poll is on its way: the key is right as soon as the press is done
    app.playing = ["s0"];
    await plugin.tick();
    assert.match(of(sent, "setImage", "s").at(-1).payload.image, /stop-t1-1$/);
    const poll = plugin.tick();
    await plugin.handle(down(STOP, "s"));
    assert.match(of(sent, "setImage", "s").at(-1).payload.image, /stop-t1-0$/);
    await poll;
  } finally {
    conf.done();
  }
});

test("a dial turned before its level is known asks for it first", async () => {
  const app = fakeApp({ delay: 5 });
  app.radio = { available: false };   // the Radio tab hasn't been opened yet
  const { fetch } = app;
  app.fetch = (url, opts) => {        // its station list opens it, at its saved 60 %
    if (url.includes("/api/stations") && !app.radio.available) app.radio = { available: true, on: false, volume: 60 };
    return fetch(url, opts);
  };
  const { plugin, sent, conf } = setup(undefined, app);
  const settings = { target: "radio", step: 5 };
  try {
    await plugin.handle(appear(DIAL_VOLUME, "r", settings));
    await plugin.tick();
    assert.equal(of(sent, "setFeedback", "r").at(-1).payload.value, "–");
    await Promise.all([1, 1].map((n) => plugin.handle(turn(DIAL_VOLUME, "r", settings, n))));
    assert.equal(app.radio.volume, 70);

    // a program that isn't there: nothing is sent
    const gone = { target: "app", app: "nope.exe" };
    await plugin.handle(appear(DIAL_VOLUME, "a", gone));
    await plugin.handle(turn(DIAL_VOLUME, "a", gone, 1));
    assert.equal(ran(app, "app").length, 0);
  } finally {
    conf.done();
  }
});

test("Solo still stops the others in an older Onion Board without stop_sounds", async () => {
  const app = fakeApp({ playing: ["s0"] });
  const { fetch } = app;
  app.fetch = async (url, opts) => (url.includes("/api/stop_sounds")
    ? { status: 404, ok: false, json: async () => ({ error: "unknown" }) } : fetch(url, opts));
  const { plugin, conf } = setup(undefined, app);
  try {
    await plugin.handle(down(PLAY, "k", { sound: "s1", pressMode: "solo" }));
    assert.deepEqual(ran(app, "stop"), [{}]);
    assert.deepEqual(app.playing, ["s1"]);
  } finally {
    conf.done();
  }
});

test("a volume, speed or pitch key goes up, down or to a level, and shows where it is", async () => {
  const app = fakeApp({ volume: 95, speed: 1, pitch: 11 });
  const { plugin, sent, conf } = setup(undefined, app);
  const press = (settings) => plugin.handle(down(LEVEL, "k", settings));
  try {
    const up = { what: "sounds", press: "up", step: 10 };
    await plugin.handle(appear(LEVEL, "k", up));
    await plugin.tick();
    assert.equal(of(sent, "setTitle", "k").at(-1).payload.title, "Sounds\n95%");
    await press(up);
    assert.equal(app.volume, 105);
    assert.equal(of(sent, "setTitle", "k").at(-1).payload.title, "Sounds\n105%");
    await press({ ...up, press: "down", step: 50 });
    assert.equal(app.volume, 55);
    await press({ ...up, press: "set", value: 30 });
    assert.equal(app.volume, 30);
    await press({ ...up, press: "set", value: 400 });   // as the app's own box takes
    assert.equal(app.volume, 400);
    await press(up);                                     // up never pulls it down
    assert.equal(app.volume, 400);
    await press({ ...up, press: "set", value: 0 });
    await press({ ...up, press: "down" });
    assert.equal(app.volume, 0);

    await press({ what: "radio", press: "down", step: 25 });
    assert.equal(app.radio.volume, 75);
    await press({ what: "app", app: "Spotify.exe", press: "up", step: 5 });
    assert.equal(app.apps[0].volume, 85);
    await press({ what: "speed", press: "up", step: 0.25 });
    assert.equal(app.speed, 1.25);
    await press({ what: "speed", press: "set", value: 0.5 });
    assert.equal(app.speed, 0.5);
    await press({ what: "pitch", press: "up", step: 5 });
    assert.equal(app.pitch, 12);
    await press({ what: "pitch", press: "set", value: -3 });
    assert.equal(app.pitch, -3);
    assert.equal(of(sent, "showAlert", "k").length, 0);

    // no program picked: a "!" and nothing sent
    const n = ran(app, "app").length;
    await press({ what: "app", press: "up" });
    assert.equal(ran(app, "app").length, n);
    assert.equal(of(sent, "showAlert", "k").length, 1);
  } finally {
    conf.done();
  }
});

test("quick presses of a level key all count, and a set key is lit while it's there", async () => {
  const app = slowApp({ keys: "t1", volume: 50 });
  const { plugin, sent, conf } = setup(undefined, app);
  try {
    const up = { what: "sounds", press: "up", step: 10 };
    const set = { what: "sounds", press: "set", value: 80 };
    await plugin.handle(appear(LEVEL, "u", up));
    await plugin.handle(appear(LEVEL, "s", set));
    await plugin.tick();
    assert.match(of(sent, "setImage", "s").at(-1).payload.image, /volume_set-t1-0$/);
    await Promise.all([1, 2, 3].map(() => plugin.handle(down(LEVEL, "u", up))));
    assert.equal(app.volume, 80);
    await plugin.tick();
    assert.match(of(sent, "setImage", "s").at(-1).payload.image, /volume_set-t1-1$/);
    assert.match(of(sent, "setImage", "u").at(-1).payload.image, /volume_up-t1-0$/);
    const asked = app.calls.filter((c) => c[1].control === "volume_set").at(-1)[1];
    assert.equal(asked.label, "Sounds 80%");
    assert.equal(asked.sub, "80%");
  } finally {
    conf.done();
  }
});

test("keys and dials speak Onion Board's language, English when it's unknown", async () => {
  const app = fakeApp({ keys: "t1" });
  const { plugin, sent, conf } = setup(undefined, app);
  const labels = () => app.calls.filter((c) => c[0] === "key_image").map((c) => c[1].label);
  const de = JSON.parse(readFileSync(new URL("bin/lang/de.json", ROOT), "utf8"));
  try {
    await plugin.handle(appear(LEVEL, "k", { what: "speed", press: "up" }));
    await plugin.handle(appear(DIAL_VOLUME, "d", { target: "sounds" }));
    await plugin.tick();                       // an older Onion Board doesn't say
    assert.equal(labels().at(-1), "Speed");
    app.language = "de";                       // changed while Stream Deck runs
    app.keys = "t2";
    await plugin.tick();
    assert.equal(labels().at(-1), de.Speed);
    assert.notEqual(de.Speed, "Speed");
    assert.equal(of(sent, "setFeedback", "d").at(-1).payload.title, de["Sounds volume"] ?? de.Sounds);
    app.language = "../../manifest";           // never a path
    app.keys = "t3";
    await plugin.tick();
    assert.equal(labels().at(-1), "Speed");
  } finally {
    conf.done();
  }
});

// ---- the translation files: nothing missing, nothing left over

const json = (path) => JSON.parse(readFileSync(new URL(path, ROOT), "utf8"));
const names = (path) => readdirSync(new URL(path, ROOT)).map((f) => f.split(".")[0]).sort();
const STREAM_DECK = ["de", "es", "fr", "ja", "ko", "zh_CN", "zh_TW"];   // its languages, besides English
const slots = (text) => (text.match(/\{\w+\}/g) || []).sort();

function sameTexts(got, want, where) {
  assert.deepEqual(Object.keys(got).sort(), [...want].sort(), where);
  for (const [en, said] of Object.entries(got)) {
    assert.ok(said.trim(), `${where}: ${en}`);
    assert.deepEqual(slots(said), slots(en), `${where}: ${en}`);
  }
}

test("the key words are there in every language Onion Board has", () => {
  const app = readdirSync(new URL("../../../assets/lang/", ROOT))
    .filter((f) => f.endsWith(".json")).map((f) => f.slice(0, -5)).sort();
  assert.deepEqual(names("bin/lang/"), app);
  const src = [...readdirSync(new URL("bin/features/", ROOT)).map((f) => `bin/features/${f}`), "bin/actions.js"]
    .map((f) => readFileSync(new URL(f, ROOT), "utf8")).join("\n");
  const de = json("bin/lang/de.json");
  for (const [, text] of src.matchAll(/\.t\("([^"]+)"/g)) assert.ok(Object.hasOwn(de, text), text);
  for (const code of app) sameTexts(json(`bin/lang/${code}.json`), Object.keys(de), code);
});

test("the settings panel's texts are there in every language Stream Deck has", () => {
  assert.deepEqual(names("ui/lang/"), STREAM_DECK);
  const words = (code) => new Function(
    `let WORDS; ${readFileSync(new URL(`ui/lang/${code}.js`, ROOT), "utf8")}; return WORDS;`)();
  const html = readFileSync(new URL("ui/inspector.html", ROOT), "utf8")
    .replace(/<!--[^]*?-->/g, "").replace(/<head>[^]*?<\/head>/, "").replace(/<script[^]*?<\/script>/g, "");
  const shown = [
    ...[...html.matchAll(/>([^<]+)</g)].map((m) => m[1].replace(/\s+/g, " ").trim().replaceAll("&amp;", "&")),
    ...[...html.matchAll(/(?:placeholder|title|aria-label)="([^"]+)"/g)].map((m) => m[1]),
    ...readdirSync(new URL("ui/panel/", ROOT)).flatMap((f) =>
      [...readFileSync(new URL(`ui/panel/${f}`, ROOT), "utf8").matchAll(/\bt\("([^"]+)"/g)].map((m) => m[1])),
    ...Object.values(PROBLEMS), ...Object.values(TOGGLES).map((x) => x.label),
    ...Object.values(FX_KNOBS).map((x) => x.label),
  ].filter((x) => /[A-Za-z]{2}/.test(x));
  const de = words("de");
  for (const text of shown) assert.ok(Object.hasOwn(de, text) || ["Onion Board", "MIDI"].includes(text), text);
  for (const code of STREAM_DECK) sameTexts(words(code), Object.keys(de), code);
});

test("every action's name and tooltip is there in every language Stream Deck has", () => {
  const m = json("manifest.json");
  for (const code of STREAM_DECK) {
    const l = json(`${code}.json`);
    assert.deepEqual(Object.keys(l), ["Name", "Description", ...m.Actions.map((a) => a.UUID)], code);
    for (const a of m.Actions) {
      const said = l[a.UUID];
      assert.ok(said.Name && said.Tooltip, `${code} ${a.Name}`);
      if (a.States.length > 1) assert.equal(said.States.filter((x) => x.Name).length, a.States.length);
      assert.deepEqual(Object.keys(said.Encoder?.TriggerDescription ?? {}),
                       Object.keys(a.Encoder?.TriggerDescription ?? {}), `${code} ${a.Name}`);
    }
  }
});
