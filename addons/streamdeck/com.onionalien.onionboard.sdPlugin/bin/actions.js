// The plugin's core: Stream Deck's events in, Onion Board polled for what's going on, and
// each key or Stream Deck+ dial redrawn when it changes. What each key does when pressed
// and how it looks lives with its feature in features/ (sounds, pages, switches, voice,
// board control, FX, radio, apps, dials).
// `send(message)` goes to Stream Deck; plugin.js connects it. Tests drive this directly.
import { FX_KNOBS, OnionBoard, PROBLEMS, SITE, TOGGLES, controlImage, keyTitle } from "./onionboard.js";
import apps from "./features/apps.js";
import control from "./features/control.js";
import dials from "./features/dials.js";
import levelkeys from "./features/levelkeys.js";
import fx from "./features/fx.js";
import pages from "./features/pages.js";
import radio from "./features/radio.js";
import sounds from "./features/sounds.js";
import switches from "./features/switches.js";
import voice from "./features/voice.js";
import { say, wordsFor } from "./words.js";

export * from "./common.js";

export const FAST_POLL_MS = 250;    // while sounds play or right after interaction
export const POLL_MS = 1000;        // connected and idle
export const IDLE_POLL_MS = 3000;   // while Onion Board can't be reached
export const SOUNDS_MS = 10000;     // how often lists (sounds, voices, stations…) refresh
const CARD_CACHE_MAX = 400;

// action id → its feature: { press, release, look } for a key, { rotate, push, feedback }
// for a dial; `extras: true` (or a test of its settings) if it needs the voices, presets,
// apps, stations and modes; `dynamic` if it redraws when the page changes
const FEATURES = new Map(
  [sounds, pages, switches, voice, control, fx, levelkeys, radio, apps, dials].flat().map((f) => [f.action, f]),
);

export class Plugin {
  constructor(send, { board = new OnionBoard(), timers = globalThis } = {}) {
    this.send = send;
    this.board = board;
    this.timers = timers;
    this.keys = new Map();        // context → { action, settings, userTitle, hold, browseIdx }
    this.shown = new Map();       // context → last drawn state (so nothing is sent twice)
    this.sounds = new Map();      // id → { id, name, color, categories, look, duration }
    this.soundList = [];          // sounds in Onion Board's order (for Dynamic slots)
    this.cards = new Map();       // cacheKey → PNG data URL from /api/key_image
    this.keysLook = undefined;    // status's `keys` the control cards were drawn for
    this.categories = [];
    this.voices = [];             // [{ name, shown, saved }]
    this.presets = [];            // ["Canyon", ...]
    this.setups = [];             // ["My combo", ...]
    this.setupsOn = {};           // { sounds, radio, apps }
    this.apps = [];               // [{ name, exe, running, sending, volume }]
    this.stations = [];           // [{ id, name, fav, playing }]
    this.simples = [];            // [{ key, label }]
    this.modes = [];              // [{ key, label }]
    this.pages = new Map();       // scope → 0-based page index for Dynamic slots
    this.lastCategory = undefined;
    this.soundsAt = 0;
    this.extrasAt = 0;
    this.fastUntil = 0;
    this.status = null;
    this.problem = null;
    this.words = {};              // the keys' words in Onion Board's language (words.js)
    this.timer = null;
    this.polling = null;          // the poll on its way, and the one right after it
    this.pollNext = null;
    this.pollExtras = false;      // …and whether a settings panel waits for it
    this.turning = new Map();     // level → where it's being changed to (levels.js)
    this.previewed = new Set();   // sounds the settings panel's ▶ started
  }

  // ------------------------------------------------------------------ Stream Deck's events

  async handle(msg) {
    const { event, context, action, payload } = msg;
    switch (event) {
      case "willAppear":
        this.keys.set(context, { action, settings: payload?.settings || {}, browseIdx: 0 });
        this.shown.delete(context);
        this.start();
        if (this.status !== null || this.problem !== null) await this.draw(context);
        break;
      case "willDisappear":
        this.keys.delete(context);
        this.shown.delete(context);
        if (!this.keys.size) this.stop();
        break;
      case "didReceiveSettings":
        if (this.keys.has(context)) {
          this.keys.get(context).settings = payload?.settings || {};
          this.shown.delete(context);
          await this.drawAllSlotsOrOne(context);
        }
        break;
      case "titleParametersDidChange": {
        const key = this.keys.get(context);
        if (key) {
          const ours = this.shown.get(context)?.title;
          const title = payload?.title ?? "";
          key.userTitle = title !== "" && title !== ours;
          if (!title) {
            this.shown.delete(context);
            await this.draw(context);
          }
        }
        break;
      }
      case "didReceiveGlobalSettings":
        this.board.setManual(payload?.settings || {});
        this.soundsAt = 0;
        this.extrasAt = 0;
        await this.tick();
        break;
      case "keyDown":
        this.bumpFast();
        await this.press(context, action, payload?.settings || {}, payload);
        break;
      case "keyUp":
        await this.release(context, action);
        break;
      case "dialRotate":
        this.bumpFast();
        await this.rotate(context, action, payload?.settings || {}, payload?.ticks || 0);
        break;
      case "dialDown":
        this.bumpFast();
        await this.dialPress(context, action, payload?.settings || {}, false);
        break;
      case "touchTap":
        this.bumpFast();
        await this.dialPress(context, action, payload?.settings || {}, true);
        break;
      case "propertyInspectorDidAppear":
      case "sendToPlugin":
        if (event === "sendToPlugin" && payload?.open === "site") {
          this.send({ event: "openUrl", payload: { url: SITE } });
          break;
        }
        if (event === "sendToPlugin" && payload?.preview) {
          this.bumpFast();
          this.previewed.add(payload.preview);
          await this.board.call("play", { id: payload.preview });
          break;
        }
        if (event === "sendToPlugin" && payload?.stopPreview) {
          const ids = [...this.previewed];
          this.previewed.clear();
          await Promise.all(ids.map((id) => this.board.call("stop", { id })));
          break;
        }
        this.soundsAt = 0;
        this.extrasAt = 0;
        await this.tick(true);
        this.toInspector(context, action);
        break;
      default:
        break;
    }
  }

  bumpFast(ms = 2500) {
    this.fastUntil = Math.max(this.fastUntil, Date.now() + ms);
  }

  async drawAllSlotsOrOne(context) {
    if (FEATURES.get(this.keys.get(context)?.action)?.dynamic) await this.redrawDynamic();
    else await this.draw(context);
  }

  async redrawDynamic() {
    for (const [ctx, k] of this.keys) {
      if (FEATURES.get(k.action)?.dynamic) await this.draw(ctx);
    }
  }

  // a text for a key or a dial, in Onion Board's language
  t(text, values) {
    return say(this.words, text, values);
  }

  // remember whether Onion Board answered (an "error" answer still means it's there)
  noteResult(res) {
    this.problem = res.ok || res.problem === "error" ? null : res.problem;
  }

  alert(context) {
    this.send({ event: "showAlert", context });
  }

  // ------------------------------------------------------------------ keys and dials used

  async press(context, action, settings, payload) {
    const out = await FEATURES.get(action)?.press?.(this, context, settings, payload);
    if (!out?.res) return;   // nothing sent: a no-op, or it showed its own alert
    this.noteResult(out.res);
    if (!out.res.ok) this.alert(context);
    else if (out.showOk) this.send({ event: "showOk", context });
    await this.tick();
  }

  async release(context, action) {
    await FEATURES.get(action)?.release?.(this, context);
  }

  async rotate(context, action, settings, ticks) {
    if (!ticks) return;
    await this.dialSent(await FEATURES.get(action)?.rotate?.(this, context, settings, ticks));
  }

  async dialPress(context, action, settings, isTouch) {
    await this.dialSent(await FEATURES.get(action)?.push?.(this, context, settings, isTouch));
  }

  async dialSent(res) {
    if (!res) return;
    this.noteResult(res);
    await this.tick();
  }

  // ------------------------------------------------------------------ keeping keys current

  start() {
    if (this.timer === null) this.schedule(0);
  }

  stop() {
    if (this.timer !== null) this.timers.clearTimeout(this.timer);
    this.timer = null;
  }

  nextPollMs() {
    if (this.problem) return IDLE_POLL_MS;
    if (this.status?.playing?.length || Date.now() < this.fastUntil) return FAST_POLL_MS;
    return POLL_MS;
  }

  schedule(ms) {
    this.timer = this.timers.setTimeout(async () => {
      this.timer = null;
      await this.tick();
      if (this.keys.size && this.timer === null) {
        this.schedule(this.nextPollMs());
      }
    }, ms);
  }

  needsExtras() {
    for (const { action, settings } of this.keys.values()) {
      const extras = FEATURES.get(action)?.extras;
      if (extras === true || (typeof extras === "function" && extras(settings))) return true;
    }
    return false;
  }

  // Ask Onion Board what's going on, then redraw the keys that changed. Asked during a poll
  // (a key was pressed, a panel opened): that one may be from before it, so another follows.
  tick(forInspector = false) {
    if (this.polling) {
      const again = () => {
        this.pollNext = null;
        return this.tick(this.pollExtras);
      };
      this.pollExtras ||= forInspector;
      this.pollNext ??= this.polling.then(again, again);
      return this.pollNext;
    }
    this.pollExtras = false;
    this.polling = this.poll(forInspector).finally(() => { this.polling = null; });
    return this.polling;
  }

  async poll(forInspector) {
    const res = await this.board.call("status");
    this.problem = res.ok ? null : res.problem || "error";
    this.status = res.ok ? res.body : null;
    if (res.ok) {
      this.words = wordsFor(this.status?.language);
      if (this.lastCategory !== undefined && this.status?.category !== this.lastCategory) {
        this.pages.set("*", 0);   // active category changed: snap auto-board back to page 1
      }
      this.lastCategory = this.status?.category;
    }
    if (res.ok && Date.now() - this.soundsAt > SOUNDS_MS) {
      const list = await this.board.call("sounds");
      const cats = await this.board.call("categories");
      if (list.ok && Array.isArray(list.body)) {
        this.soundList = list.body;
        this.sounds = new Map(list.body.map((s) => [s.id, s]));
        this.soundsAt = Date.now();
        const current = new Set(list.body.map((s) => `${s.id}|${s.look}|`));
        for (const k of [...this.cards.keys()]) {
          if (k.startsWith("control|")) continue;
          const parts = k.split("|");
          if (!current.has(`${parts[0]}|${parts[1]}|`)) this.cards.delete(k);
        }
      }
      if (cats.ok && Array.isArray(cats.body)) this.categories = cats.body;
    }
    if (res.ok && (forInspector || this.needsExtras()) && Date.now() - this.extrasAt > SOUNDS_MS) {
      await this.refreshExtras();
    }
    for (const context of this.keys.keys()) await this.draw(context);
  }

  async refreshExtras() {
    this.extrasAt = Date.now();
    const [voices, fx, setups, apps, favs, mode] = await Promise.all([
      this.board.call("voices"),
      this.board.call("effects"),
      this.board.call("setups"),
      this.board.call("apps"),
      this.board.call("stations", { list: "favorites" }),
      this.board.call("mode"),
    ]);
    if (voices.ok && Array.isArray(voices.body?.voices)) this.voices = voices.body.voices;
    if (fx.ok && Array.isArray(fx.body?.presets)) this.presets = fx.body.presets;
    if (setups.ok && Array.isArray(setups.body?.setups)) {
      this.setups = setups.body.setups;
      this.setupsOn = setups.body.on || {};
    }
    if (apps.ok && Array.isArray(apps.body)) this.apps = apps.body;
    if (favs.ok && Array.isArray(favs.body?.stations)) this.stations = favs.body.stations;
    if (mode.ok) {
      if (Array.isArray(mode.body?.simples)) this.simples = mode.body.simples;
      if (Array.isArray(mode.body?.modes)) this.modes = mode.body.modes;
    }
  }

  // ------------------------------------------------------------------ drawing keys & dials

  async draw(context) {
    const key = this.keys.get(context);
    const feature = key && FEATURES.get(key.action);
    if (!feature) return;
    if (feature.feedback) this.drawDial(context, key, feature);
    else if (feature.look) this.show(context, key, await feature.look(this, key.settings));
  }

  // a plain picture for when Onion Board can't draw the card (not running, too old)
  plainImage(opts = {}) {
    return controlImage({ ...opts, problem: this.problem });
  }

  // an action key's card from Onion Board, or a plain picture + title when it can't draw one
  async controlLook(ctrl, active, label, sub = "") {
    const card = await this.controlCard(ctrl, active, label, sub);
    return card
      ? { image: card, title: "" }
      : { image: this.plainImage({ active }), title: keyTitle(label) };
  }

  // send Stream Deck only what changed since the key was last drawn
  show(context, key, look) {
    const before = this.shown.get(context) || {};
    if (look.image !== undefined && look.image !== before.image) {
      const payload = look.image === null ? { target: 0 } : { image: look.image, target: 0 };
      this.send({ event: "setImage", context, payload });
    }
    if (look.state !== undefined && look.state !== before.state) {
      this.send({ event: "setState", context, payload: { state: look.state } });
    }
    if (key.userTitle) delete look.title;
    else if (look.title !== undefined && look.title !== before.title) {
      this.send({ event: "setTitle", context, payload: { title: look.title, target: 0 } });
    }
    this.shown.set(context, look);
  }

  // the dials, as soon as one is turned (nothing to ask Onion Board for)
  drawLevels() {
    for (const [context, key] of this.keys) {
      const feature = FEATURES.get(key.action);
      if (feature?.feedback) this.drawDial(context, key, feature);
    }
  }

  drawDial(context, key, feature) {
    const feedback = this.problem
      ? { title: "Onion Board", value: this.t("Offline"), indicator: { value: 0, bar_fill_c: "#5a5a66" } }
      : feature.feedback(this, key);
    const sig = JSON.stringify(feedback);
    if (this.shown.get(context)?.feedback !== sig) {
      this.send({ event: "setFeedback", context, payload: feedback });
      this.shown.set(context, { feedback: sig });
    }
  }

  // ------------------------------------------------------------------ card image cache

  cacheSet(k, v) {
    if (this.cards.size >= CARD_CACHE_MAX) {
      const oldest = this.cards.keys().next().value;
      if (oldest !== undefined) this.cards.delete(oldest);
    }
    this.cards.set(k, v);
  }

  async card(sound, playing, progress = 0) {
    const k = `${sound.id}|${sound.look}|${playing ? 1 : 0}|${progress}`;
    if (!this.cards.has(k)) {
      const params = { id: sound.id, playing: playing ? 1 : 0 };
      if (playing && progress > 0) params.progress = progress;
      const res = await this.board.call("key_image", params);
      if (!res.ok || typeof res.body?.image !== "string") return null;
      this.cacheSet(k, res.body.image);
    }
    return this.cards.get(k);
  }

  async controlCard(kind, on, label = "", sub = undefined) {
    const tag = this.problem === null ? this.status?.keys : undefined;
    if (!tag) return null;
    if (tag !== this.keysLook) {
      this.keysLook = tag;
      for (const k of [...this.cards.keys()]) if (k.startsWith("control|")) this.cards.delete(k);
    }
    const k = `control|${kind}|${on ? 1 : 0}|${label}|${sub ?? ""}`;
    if (!this.cards.has(k)) {
      const params = { control: kind, on: on ? 1 : 0 };
      if (label) params.label = label;
      if (sub !== undefined && sub !== "") params.sub = sub;
      const res = await this.board.call("key_image", params);
      if (!res.ok || typeof res.body?.image !== "string") return null;
      this.cacheSet(k, res.body.image);
    }
    return this.cards.get(k);
  }

  // ------------------------------------------------------------------ Property Inspector sync

  toInspector(context, action) {
    this.send({
      event: "sendToPropertyInspector", context, action,
      payload: {
        connected: this.problem === null && this.status !== null,
        version: this.status?.version || "",
        problem: this.problem,
        message: this.problem ? PROBLEMS[this.problem] || PROBLEMS.error : "",
        sounds: this.soundList.map((s) => ({
          id: s.id, name: s.name, color: s.color || "#7c5cff",
          duration: s.duration || 0, categories: s.categories || [],
        })),
        categories: this.categories,
        toggles: Object.fromEntries(Object.entries(TOGGLES).map(([k, v]) => [k, v.label])),
        voices: this.voices,
        presets: this.presets,
        setups: this.setups,
        apps: this.apps,
        stations: this.stations,
        simples: this.simples,
        modes: this.modes,
        fxKnobs: Object.fromEntries(Object.entries(FX_KNOBS).map(([k, v]) => [k, v.label])),
      },
    });
  }
}
