// The plugin's keys & Stream Deck+ dials: what each does when pressed or turned, and
// keeping them up to date with Onion Board (pads glow with live progress while playing,
// switches show on/off, dials show live volume/FX/browse state).
// `send(message)` goes to Stream Deck; plugin.js connects it. Tests drive this directly.
import {
  FX_KNOBS,
  OnionBoard,
  PROBLEMS,
  SITE,
  TOGGLES,
  controlImage,
  keyTitle,
  soundImage,
} from "./onionboard.js";

export const UUID = "com.onionalien.onionboard";
export const PLAY = `${UUID}.play`;
export const STOP = `${UUID}.stop`;
export const RANDOM = `${UUID}.random`;
export const TOGGLE = `${UUID}.toggle`;
export const VOICE = `${UUID}.voice`;
export const SAY = `${UUID}.say`;
export const CONTROL = `${UUID}.control`;
export const FX = `${UUID}.fx`;
export const RADIO = `${UUID}.radio`;
export const APP = `${UUID}.app`;
export const SLOT = `${UUID}.slot`;
export const PAGE = `${UUID}.page`;
export const DIAL_VOLUME = `${UUID}.dial-volume`;
export const DIAL_FX = `${UUID}.dial-fx`;
export const DIAL_BROWSE = `${UUID}.dial-browse`;

export const FAST_POLL_MS = 250;    // while sounds play or right after interaction
export const POLL_MS = 1000;        // connected and idle
export const IDLE_POLL_MS = 3000;   // while Onion Board can't be reached
export const SOUNDS_MS = 10000;     // how often lists (sounds, voices, stations…) refresh
const CARD_CACHE_MAX = 400;

export class Plugin {
  constructor(send, { board = new OnionBoard(), timers = globalThis } = {}) {
    this.send = send;
    this.board = board;
    this.timers = timers;
    this.keys = new Map();        // context → { action, settings, userTitle, heldSound, browseIdx }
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
    this.timer = null;
    this.busy = false;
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
        await this.press(context, action, payload?.settings || {});
        break;
      case "keyUp":
        await this.release(context, action, payload?.settings || {});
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
          await this.board.call("play", { id: payload.preview });
          break;
        }
        if (event === "sendToPlugin" && payload?.stopPreview) {
          await this.board.call("stop");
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
    const key = this.keys.get(context);
    if (key && (key.action === SLOT || key.action === PAGE)) {
      for (const [ctx, k] of this.keys) {
        if (k.action === SLOT || k.action === PAGE) await this.draw(ctx);
      }
    } else {
      await this.draw(context);
    }
  }

  // ------------------------------------------------------------------ pressing a key

  async playSoundAction(context, soundId, fallbackName, pressMode = "default") {
    if (!soundId) return { ok: false, status: 400, body: null, problem: "error" };
    const isPlaying = Boolean(this.status?.playing?.includes(soundId));
    if (pressMode === "toggle" && isPlaying) {
      return this.board.call("stop", { id: soundId });
    }
    if (pressMode === "queue") {
      return this.board.call("queue", { id: soundId });
    }
    if (pressMode === "solo") {
      await this.board.call("stop");
    }
    let res = await this.board.call("play", { id: soundId });
    if (!res.ok && res.status === 404 && fallbackName) {
      res = await this.board.call("play", { name: fallbackName });
    }
    if (pressMode === "hold" && res.ok) {
      const key = this.keys.get(context);
      if (key) key.heldSound = soundId;
    }
    return res;
  }

  async release(context, action, settings) {
    const key = this.keys.get(context);
    if (!key?.heldSound) return;
    if ((action === PLAY || action === SLOT) && settings.pressMode === "hold") {
      const id = key.heldSound;
      key.heldSound = null;
      this.bumpFast();
      await this.board.call("stop", { id });
      await this.tick();
    } else {
      key.heldSound = null;
    }
  }

  async press(context, action, settings) {
    let res;
    let showOk = false;

    if (action === PLAY) {
      if (!settings.sound) return this.alert(context);
      res = await this.playSoundAction(context, settings.sound, settings.name, settings.pressMode || "default");
      showOk = settings.pressMode === "queue";
    } else if (action === SLOT) {
      const sound = this.slotSound(settings);
      if (!sound) return;   // empty slot: no-op, don't flash an angry alert
      res = await this.playSoundAction(context, sound.id, sound.name, settings.pressMode || "default");
      showOk = settings.pressMode === "queue";
    } else if (action === PAGE) {
      const scope = settings.scope ?? "*";
      const total = this.totalPages(scope, settings.pageSize);
      const cur = this.currentPage(scope, total);
      const dir = settings.dir || "next";
      let next = cur;
      if (dir === "next") next = (cur + 1) % total;
      else if (dir === "prev") next = (cur - 1 + total) % total;
      else if (dir === "set") next = Math.max(0, Math.min(total - 1, (Number(settings.page) || 1) - 1));
      this.pages.set(scope, next);
      for (const [ctx, k] of this.keys) {
        if (k.action === SLOT || k.action === PAGE) await this.draw(ctx);
      }
      return;
    } else if (action === STOP) {
      res = await this.board.call("stop");
      if (res.ok && settings.clearQueue) await this.board.call("queue", { clear: 1 });
      showOk = true;
    } else if (action === RANDOM) {
      const params = settings.category === undefined || settings.category === "*"
        ? {} : { category: settings.category };
      res = await this.board.call("random", params);
      showOk = true;
    } else if (action === TOGGLE) {
      const what = TOGGLES[settings.what] ? settings.what : "live";
      const spec = TOGGLES[what];
      if (what === "chat") {
        const cur = spec.read(this.status);
        res = await this.board.call("chat_rules", { on: cur ? 0 : 1 });
      } else {
        res = await this.board.call(spec.api, { on: "toggle" });
      }
      if (res.ok && res.body && typeof res.body[what] === "boolean") {
        this.status = { ...(this.status || {}), [what]: res.body[what] };
      }
    } else if (action === VOICE) {
      const mode = settings.mode || "pick";
      const seconds = Number(settings.seconds) > 0 ? Number(settings.seconds) : undefined;
      if (mode === "random") {
        res = await this.board.call("voice", { random: 1, seconds });
      } else {
        if (!settings.voice) return this.alert(context);
        const alreadyOn = Boolean(this.status?.voice)
          && String(this.status?.voice_name || "").toLowerCase() === String(settings.voice).toLowerCase();
        if (alreadyOn && settings.toggleOff !== false) {
          res = await this.board.call("voice", { on: 0 });
        } else {
          res = await this.board.call("voice", { name: settings.voice, seconds });
        }
      }
    } else if (action === SAY) {
      const mode = settings.mode || "text";
      if (mode === "clipboard") res = await this.board.call("say", { clipboard: 1 });
      else if (mode === "again") res = await this.board.call("say", { again: 1 });
      else if (mode === "stop") res = await this.board.call("say", { stop: 1 });
      else {
        const text = String(settings.text || "").trim();
        if (!text) return this.alert(context);
        res = await this.board.call("say", { text });
      }
      showOk = true;
    } else if (action === CONTROL) {
      const kind = settings.kind || "last";
      if (kind === "last") {
        res = await this.board.call("last");
        showOk = true;
      } else if (kind === "replay") {
        res = await this.board.call("replay");
        showOk = true;
      } else if (kind === "category") {
        const target = settings.category ?? "next";
        if (target === "next" || target === "prev") res = await this.board.call("category", { step: target });
        else res = await this.board.call("category", { name: target });
      } else if (kind === "mode") {
        const m = settings.mode || "game";
        if (["game", "voice", "clean", "advanced"].includes(m)) res = await this.board.call("mode", { simple: m });
        else res = await this.board.call("mode", { set: m });
      } else if (kind === "queue_cat") {
        const cat = settings.category || this.status?.category || "";
        if (!cat) return this.alert(context);
        res = await this.board.call("queue", { category: cat, shuffle: settings.shuffle ? 1 : 0 });
        showOk = true;
      } else if (kind === "queue_clear") {
        res = await this.board.call("queue", { clear: 1 });
        showOk = true;
      } else {
        return;
      }
    } else if (action === FX) {
      const mode = settings.mode || "preset";
      if (mode === "reset") {
        res = await this.board.call("reset");
        showOk = true;
      } else if (mode === "setup") {
        const tab = settings.tab || "sounds";
        const cur = this.setupsOn?.[tab] || "";
        const name = cur && cur === settings.setup && settings.toggleOff !== false ? "" : (settings.setup || "");
        res = await this.board.call("setup", { name, tab });
        if (res.ok && res.body?.on) this.setupsOn = res.body.on;
      } else {
        const name = settings.preset || "";
        if (!name) return this.alert(context);
        const cur = this.status?.preset || "";
        if (cur && cur.toLowerCase() === name.toLowerCase() && settings.toggleOff !== false) {
          res = await this.board.call("effects", { reset: 1 });
        } else {
          res = await this.board.call("effects", { preset: name });
        }
      }
    } else if (action === RADIO) {
      const mode = settings.mode || "station";
      if (mode === "random") {
        const params = settings.list ? { list: settings.list } : {};
        res = await this.board.call("radio_random", params);
      } else if (mode === "star") {
        res = await this.board.call("radio_star", { on: "toggle" });
        showOk = true;
      } else {
        if (!settings.station) return this.alert(context);
        const playingThis = this.status?.radio?.on && this.status?.radio?.station?.id === settings.station;
        if (playingThis && settings.toggleOff !== false) {
          res = await this.board.call("radio", { on: 0 });
        } else {
          res = await this.board.call("radio", { id: settings.station });
        }
      }
    } else if (action === APP) {
      if (!settings.app) return this.alert(context);
      res = await this.board.call("app", { name: settings.app, send: "toggle" });
      if (res.ok && res.body?.exe) this.updateAppCache(res.body);
    } else {
      return;
    }

    this.problem = res.ok || res.problem === "error" ? null : res.problem;
    if (!res.ok) this.alert(context);
    else if (showOk) this.send({ event: "showOk", context });
    await this.tick();
  }

  // ------------------------------------------------------------------ Stream Deck+ dials

  async rotate(context, action, settings, ticks) {
    if (!ticks) return;
    let res = { ok: true, problem: null };
    if (action === DIAL_VOLUME) {
      const target = settings.target || "sounds";
      const step = Math.max(1, Math.min(25, Number(settings.step) || 5));
      if (target === "radio") {
        const cur = Number(this.status?.radio?.volume ?? 100);
        const next = Math.max(0, Math.min(200, cur + ticks * step));
        res = await this.board.call("radio_volume", { set: next });
      } else if (target === "app" && settings.app) {
        const app = this.findApp(settings.app);
        const cur = Number(app?.volume ?? 100);
        const next = Math.max(0, Math.min(200, cur + ticks * step));
        res = await this.board.call("app", { name: settings.app, volume: next });
        if (res.ok && res.body?.exe) this.updateAppCache(res.body);
      } else {
        const cur = Number(this.status?.volume ?? 100);
        const next = Math.max(0, Math.min(200, cur + ticks * step));
        res = await this.board.call("volume", { set: next });
      }
    } else if (action === DIAL_FX) {
      const param = FX_KNOBS[settings.param] ? settings.param : "speed";
      const spec = FX_KNOBS[param];
      const cur = this.readFxValue(param);
      const raw = cur + ticks * spec.step;
      const next = Math.round(Math.max(spec.lo, Math.min(spec.hi, raw)) * 100) / 100;
      if (param === "speed") res = await this.board.call("speed", { set: next });
      else if (param === "pitch") res = await this.board.call("pitch", { set: Math.round(next) });
      else res = await this.board.call("effects", { [param]: next });
    } else if (action === DIAL_BROWSE) {
      const key = this.keys.get(context);
      const items = this.browseItems(settings);
      if (key && items.length) {
        key.browseIdx = ((key.browseIdx || 0) + ticks % items.length + items.length) % items.length;
        await this.draw(context);
      }
      return;
    } else {
      return;
    }
    this.problem = res.ok || res.problem === "error" ? null : res.problem;
    await this.tick();
  }

  async dialPress(context, action, settings, isTouch) {
    let res = { ok: true, problem: null };
    if (action === DIAL_VOLUME) {
      const target = settings.target || "sounds";
      if (isTouch) {
        if (target === "radio") res = await this.board.call("radio_volume", { set: 100 });
        else if (target === "app" && settings.app) res = await this.board.call("app", { name: settings.app, volume: 100 });
        else res = await this.board.call("volume", { set: 100 });
      } else {
        if (target === "radio") res = await this.board.call("radio", { on: "toggle" });
        else if (target === "app" && settings.app) res = await this.board.call("app", { name: settings.app, send: "toggle" });
        else res = await this.board.call("live", { on: "toggle" });
      }
    } else if (action === DIAL_FX) {
      const param = FX_KNOBS[settings.param] ? settings.param : "speed";
      const spec = FX_KNOBS[param];
      if (param === "speed" && !isTouch && settings.pressKeepPitch) {
        res = await this.board.call("speed", { keep: "toggle" });
      } else if (param === "speed") {
        res = await this.board.call("speed", { set: spec.def });
      } else if (param === "pitch") {
        res = await this.board.call("pitch", { set: spec.def });
      } else {
        res = await this.board.call("effects", { [param]: spec.def });
      }
    } else if (action === DIAL_BROWSE) {
      const key = this.keys.get(context);
      const items = this.browseItems(settings);
      const item = items[(key?.browseIdx || 0) % Math.max(1, items.length)];
      if (!item) return;
      const target = settings.target || "voices";
      if (target === "categories") {
        res = await this.board.call("category", { name: item.id });
      } else if (target === "stations") {
        res = await this.board.call("radio", { id: item.id });
      } else {
        const alreadyOn = Boolean(this.status?.voice)
          && String(this.status?.voice_name || "").toLowerCase() === item.id.toLowerCase();
        res = alreadyOn
          ? await this.board.call("voice", { on: 0 })
          : await this.board.call("voice", { name: item.id });
      }
    } else {
      return;
    }
    this.problem = res.ok || res.problem === "error" ? null : res.problem;
    await this.tick();
  }

  alert(context) {
    this.send({ event: "showAlert", context });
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
      if (action === VOICE || action === FX || action === RADIO || action === APP
          || action === DIAL_BROWSE
          || (action === DIAL_VOLUME && settings.target === "app")
          || (action === CONTROL && settings.kind === "mode")) {
        return true;
      }
    }
    return false;
  }

  // Ask Onion Board what's going on, then redraw the keys that changed.
  async tick(forInspector = false) {
    if (this.busy) return;
    this.busy = true;
    try {
      const res = await this.board.call("status");
      this.problem = res.ok ? null : res.problem || "error";
      this.status = res.ok ? res.body : null;
      if (res.ok) {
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
    } finally {
      this.busy = false;
    }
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

  updateAppCache(updated) {
    const i = this.apps.findIndex((a) => a.exe === updated.exe);
    if (i >= 0) this.apps[i] = updated;
    else this.apps.push(updated);
  }

  findApp(name) {
    const q = String(name || "").toLowerCase();
    return this.apps.find((a) => a.exe?.toLowerCase() === q
      || a.exe?.toLowerCase().replace(/\.exe$/, "") === q
      || a.name?.toLowerCase() === q);
  }

  // ------------------------------------------------------------------ dynamic board helpers

  scopedSounds(scope = "*") {
    if (scope === "") return this.soundList;
    const cat = scope === "*" ? (this.status?.category || "") : scope;
    if (!cat) return this.soundList;
    return this.soundList.filter((s) => Array.isArray(s.categories) && s.categories.includes(cat));
  }

  pageSizeFor(scope = "*", explicit) {
    const n = Number(explicit);
    if (n > 0) return n;
    let maxSlot = 0;
    for (const k of this.keys.values()) {
      if (k.action === SLOT && (k.settings.scope ?? "*") === scope) {
        maxSlot = Math.max(maxSlot, Number(k.settings.slot) || 1);
      }
    }
    return Math.max(1, maxSlot || 8);
  }

  totalPages(scope = "*", explicitPageSize) {
    const size = this.pageSizeFor(scope, explicitPageSize);
    return Math.max(1, Math.ceil(this.scopedSounds(scope).length / size));
  }

  currentPage(scope = "*", total) {
    const cur = this.pages.get(scope) || 0;
    return Math.max(0, Math.min(total - 1, cur));
  }

  slotSound(settings) {
    const scope = settings.scope ?? "*";
    const slot = Math.max(1, Number(settings.slot) || 1);
    const list = this.scopedSounds(scope);
    const size = this.pageSizeFor(scope, settings.pageSize);
    const total = Math.max(1, Math.ceil(list.length / size));
    const page = this.currentPage(scope, total);
    return list[page * size + (slot - 1)] || null;
  }

  readFxValue(param) {
    if (param === "speed") return Number(this.status?.speed ?? 1.0);
    if (param === "pitch") return Number(this.status?.pitch ?? 0);
    return Number(this.status?.effects?.[param] ?? FX_KNOBS[param]?.def ?? 0);
  }

  browseItems(settings) {
    const target = settings.target || "voices";
    if (target === "categories") {
      return [{ id: "", label: "All sounds" }, ...this.categories.map((c) => ({ id: c, label: c }))];
    }
    if (target === "stations") {
      return this.stations.map((s) => ({ id: s.id, label: s.name }));
    }
    return this.voices.map((v) => ({ id: v.name, label: v.shown || v.name }));
  }

  // ------------------------------------------------------------------ drawing keys & dials

  async draw(context) {
    const key = this.keys.get(context);
    if (!key) return;
    const { action, settings } = key;

    if (action === DIAL_VOLUME || action === DIAL_FX || action === DIAL_BROWSE) {
      this.drawDial(context, key);
      return;
    }

    const look = {};
    if (action === PLAY || action === SLOT) {
      const sound = action === SLOT ? this.slotSound(settings) : this.sounds.get(settings.sound);
      if (action === SLOT && !sound) {
        const card = await this.controlCard("empty", false, "", "");
        look.image = card || controlImage({ empty: true, problem: this.problem });
        look.title = "";
      } else {
        const id = sound?.id || settings.sound;
        const playing = Boolean(id && this.status?.playing?.includes(id));
        const rawProg = playing ? Number(this.status?.playing_progress?.[id] || 0) : 0;
        const prog = playing && (sound?.duration || 0) >= 3 ? Math.round(rawProg * 20) / 20 : 0;
        const card = sound?.look && this.problem === null ? await this.card(sound, playing, prog) : null;
        if (card) {
          look.image = card;
          look.title = "";
        } else {
          look.image = soundImage({ color: sound?.color, playing, progress: prog, problem: this.problem });
          look.title = keyTitle(sound?.name || settings.name || "");
        }
      }
    } else if (action === TOGGLE) {
      const what = TOGGLES[settings.what] ? settings.what : "live";
      const spec = TOGGLES[what];
      const on = spec.read(this.status);
      look.state = on ? 0 : 1;
      const card = await this.controlCard(what, on, spec.cardLabel || "");
      look.image = card;
      look.title = card ? "" : spec[on ? "on" : "off"];
    } else if (action === STOP) {
      const n = this.status?.playing?.length || 0;
      const sub = n > 0 ? `${n} playing` : "";
      look.image = await this.controlCard("stop", n > 0, "", sub);
      if (!look.image) look.title = n > 0 ? `Stop\n(${n})` : "";
    } else if (action === RANDOM) {
      const sub = settings.category && settings.category !== "*" ? settings.category : "";
      look.image = await this.controlCard("random", false, "", sub);
    } else if (action === VOICE) {
      const isRandom = settings.mode === "random";
      const label = isRandom ? "Random voice" : (settings.voice || "Voice");
      const active = !isRandom && Boolean(this.status?.voice)
        && String(this.status?.voice_name || "").toLowerCase() === String(settings.voice || "").toLowerCase();
      const sub = Number(settings.seconds) > 0 ? `${settings.seconds}s` : (active ? "Active" : "");
      const card = await this.controlCard("voice_pick", active, label, sub);
      look.image = card || controlImage({ active, problem: this.problem });
      look.title = card ? "" : keyTitle(label);
    } else if (action === SAY) {
      const mode = settings.mode || "text";
      const label = mode === "clipboard" ? "Say clipboard"
        : mode === "again" ? "Say again"
        : mode === "stop" ? "Stop TTS"
        : (settings.label || settings.text || "Say");
      const card = await this.controlCard("say", false, label, mode === "text" ? "TTS" : "");
      look.image = card || controlImage({ problem: this.problem });
      look.title = card ? "" : keyTitle(label);
    } else if (action === CONTROL) {
      const kind = settings.kind || "last";
      let ctrl = "last";
      let label = "Play last";
      let sub = "";
      let active = false;
      if (kind === "replay") {
        ctrl = "replay";
        label = "Instant replay";
      } else if (kind === "category") {
        ctrl = "category";
        const target = settings.category ?? "next";
        if (target === "next") label = "Next category";
        else if (target === "prev") label = "Prev category";
        else {
          label = target || "All sounds";
          active = this.problem === null && (this.status?.category || "") === target;
        }
      } else if (kind === "mode") {
        ctrl = "mode";
        const m = settings.mode || "game";
        const found = this.simples.find((s) => s.key === m) || this.modes.find((s) => s.key === m);
        label = found?.label || m;
        active = this.problem === null && (this.status?.simple === m || this.status?.mode === m);
      } else if (kind === "queue_cat") {
        ctrl = "queue";
        label = settings.category ? `Queue ${settings.category}` : "Queue category";
        sub = settings.shuffle ? "Shuffle" : "";
      } else if (kind === "queue_clear") {
        ctrl = "queue";
        const qn = this.status?.queue?.length || 0;
        label = "Clear queue";
        sub = qn > 0 ? `${qn} queued` : "";
        active = qn > 0;
      }
      const card = await this.controlCard(ctrl, active, label, sub);
      look.image = card || controlImage({ active, problem: this.problem });
      look.title = card ? "" : keyTitle(label);
    } else if (action === FX) {
      const mode = settings.mode || "preset";
      let ctrl = "fx";
      let label = "FX";
      let sub = "";
      let active = false;
      if (mode === "reset") {
        ctrl = "reset";
        label = "Reset FX";
      } else if (mode === "setup") {
        const tab = settings.tab || "sounds";
        label = settings.setup || "Voice combo";
        sub = tab !== "sounds" ? tab : "";
        active = Boolean(settings.setup && this.setupsOn?.[tab] === settings.setup);
      } else {
        label = settings.preset || "FX preset";
        active = Boolean(settings.preset
          && String(this.status?.preset || "").toLowerCase() === String(settings.preset).toLowerCase());
      }
      const card = await this.controlCard(ctrl, active, label, sub);
      look.image = card || controlImage({ active, problem: this.problem });
      look.title = card ? "" : keyTitle(label);
    } else if (action === RADIO) {
      const mode = settings.mode || "station";
      let label = "Radio";
      let sub = "";
      let active = false;
      if (mode === "random") {
        label = "Random radio";
        sub = settings.list || "";
      } else if (mode === "star") {
        label = "Star station";
        active = Boolean(this.status?.radio?.station?.fav);
        sub = active ? "Starred" : "";
      } else {
        label = settings.stationName || "Radio station";
        active = Boolean(this.status?.radio?.on && this.status?.radio?.station?.id === settings.station);
        sub = active ? "Playing" : "";
      }
      const card = await this.controlCard("radio", active, label, sub);
      look.image = card || controlImage({ active, problem: this.problem });
      look.title = card ? "" : keyTitle(label);
    } else if (action === APP) {
      const app = this.findApp(settings.app);
      const label = app?.name || settings.app || "App audio";
      const active = Boolean(app?.sending);
      const sub = app ? (app.running ? (active ? `${app.volume}%` : "Off") : "Closed") : "";
      const card = await this.controlCard("app", active, label, sub);
      look.image = card || controlImage({ active, problem: this.problem });
      look.title = card ? "" : keyTitle(label);
    } else if (action === PAGE) {
      const scope = settings.scope ?? "*";
      const total = this.totalPages(scope, settings.pageSize);
      const cur = this.currentPage(scope, total);
      const dir = settings.dir || "next";
      const label = dir === "prev" ? "Prev page" : dir === "set" ? `Page ${settings.page || 1}` : "Next page";
      const sub = `${cur + 1} / ${total}`;
      const card = await this.controlCard("page", false, label, sub);
      look.image = card || controlImage({ problem: this.problem });
      look.title = card ? "" : `${label}\n${sub}`;
    }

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

  drawDial(context, key) {
    const { action, settings } = key;
    let feedback;
    if (this.problem) {
      feedback = { title: "Onion Board", value: "Offline", indicator: { value: 0, bar_fill_c: "#5a5a66" } };
    } else if (action === DIAL_VOLUME) {
      const target = settings.target || "sounds";
      let title = "Sounds";
      let val = Number(this.status?.volume ?? 100);
      let muted = this.status?.live === false;
      if (target === "radio") {
        title = "Radio";
        val = Number(this.status?.radio?.volume ?? 100);
        muted = !this.status?.radio?.on;
      } else if (target === "app") {
        const app = this.findApp(settings.app);
        title = app?.name || settings.app || "App";
        val = Number(app?.volume ?? 100);
        muted = !app?.sending;
      }
      const pct = Math.max(0, Math.min(100, Math.round((val / 200) * 100)));
      feedback = {
        title,
        value: muted ? `Muted (${val}%)` : `${val}%`,
        indicator: { value: pct, bar_fill_c: muted ? "#ff5c5c" : "#7c5cff" },
      };
    } else if (action === DIAL_FX) {
      const param = FX_KNOBS[settings.param] ? settings.param : "speed";
      const spec = FX_KNOBS[param];
      const val = this.readFxValue(param);
      const pct = Math.max(0, Math.min(100, Math.round(((val - spec.lo) / (spec.hi - spec.lo)) * 100)));
      const changed = Math.abs(val - spec.def) > 0.001;
      feedback = {
        title: spec.label,
        value: spec.fmt(val),
        indicator: { value: pct, bar_fill_c: changed ? "#7c5cff" : "#6c6c7a" },
      };
    } else if (action === DIAL_BROWSE) {
      const target = settings.target || "voices";
      const items = this.browseItems(settings);
      const idx = (key.browseIdx || 0) % Math.max(1, items.length);
      const item = items[idx];
      const title = target === "categories" ? "Category" : target === "stations" ? "Radio" : "Voice";
      let active = false;
      if (item) {
        if (target === "categories") active = (this.status?.category || "") === item.id;
        else if (target === "stations") active = this.status?.radio?.on && this.status?.radio?.station?.id === item.id;
        else active = Boolean(this.status?.voice)
          && String(this.status?.voice_name || "").toLowerCase() === item.id.toLowerCase();
      }
      feedback = {
        title: `${title} ${items.length ? `${idx + 1}/${items.length}` : ""}`.trim(),
        value: item ? `${active ? "● " : ""}${item.label}` : "None",
      };
    }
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
