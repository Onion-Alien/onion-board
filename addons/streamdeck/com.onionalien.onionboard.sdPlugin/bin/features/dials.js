// Stream Deck+ dials: Volume (sounds, radio or an app), Speed / Pitch / FX, and Browse
// (voices, categories or favourite stations). Turn = change, press = on/off, touch = reset.
import { DIAL_BROWSE, DIAL_FX, DIAL_VOLUME, clamp } from "../common.js";
import { FX_KNOBS } from "../onionboard.js";
import { findApp, rememberApp } from "./apps.js";
import { onAir } from "./radio.js";
import { voiceOn } from "./voice.js";

// ------------------------------------------------------------------ Volume

// what a volume dial controls: its name, level (0-200 %) and whether it's muted
function volumeOf(p, settings) {
  const target = settings.target || "sounds";
  if (target === "radio") {
    const r = p.status?.radio;
    return { title: "Radio", value: Number(r?.volume ?? 100), muted: !r?.on };
  }
  if (target === "app") {
    const app = findApp(p, settings.app);
    return { title: app?.name || settings.app || "App", value: Number(app?.volume ?? 100), muted: !app?.sending };
  }
  return { title: "Sounds", value: Number(p.status?.volume ?? 100), muted: p.status?.live === false };
}

// a dial's turn says so: the app counts it for its Dial It In achievement (nothing else)
const DIAL = "dial";

async function setVolume(p, settings, value) {
  const target = settings.target || "sounds";
  if (target === "radio") return p.board.call("radio_volume", { set: value, from: DIAL });
  if (target === "app" && settings.app) {
    const res = await p.board.call("app", { name: settings.app, volume: value, from: DIAL });
    if (res.ok) rememberApp(p, res.body);
    return res;
  }
  return p.board.call("volume", { set: value, from: DIAL });
}

const volume = {
  action: DIAL_VOLUME,
  extras: (settings) => settings.target === "app",   // the app list comes with the extras
  rotate(p, context, settings, ticks) {
    const step = clamp(Number(settings.step) || 5, 1, 25);
    return setVolume(p, settings, clamp(volumeOf(p, settings).value + ticks * step, 0, 200));
  },
  push(p, context, settings, isTouch) {
    if (isTouch) return setVolume(p, settings, 100);
    const target = settings.target || "sounds";
    if (target === "radio") return p.board.call("radio", { on: "toggle" });
    if (target === "app" && settings.app) return p.board.call("app", { name: settings.app, send: "toggle" });
    return p.board.call("live", { on: "toggle" });
  },
  feedback(p, key) {
    const { title, value, muted } = volumeOf(p, key.settings);
    return {
      title,
      value: muted ? `Muted (${value}%)` : `${value}%`,
      indicator: { value: clamp(Math.round((value / 200) * 100), 0, 100), bar_fill_c: muted ? "#ff5c5c" : "#7c5cff" },
    };
  },
};

// ------------------------------------------------------------------ Speed / Pitch / FX

const knobOf = (settings) => (FX_KNOBS[settings.param] ? settings.param : "speed");

function fxValue(p, param) {
  if (param === "speed") return Number(p.status?.speed ?? 1.0);
  if (param === "pitch") return Number(p.status?.pitch ?? 0);
  return Number(p.status?.effects?.[param] ?? FX_KNOBS[param]?.def ?? 0);
}

function setFx(p, param, value) {
  if (param === "speed") return p.board.call("speed", { set: value, from: DIAL });
  if (param === "pitch") return p.board.call("pitch", { set: Math.round(value), from: DIAL });
  return p.board.call("effects", { [param]: value, from: DIAL });
}

const fx = {
  action: DIAL_FX,
  rotate(p, context, settings, ticks) {
    const param = knobOf(settings);
    const spec = FX_KNOBS[param];
    const next = clamp(fxValue(p, param) + ticks * spec.step, spec.lo, spec.hi);
    return setFx(p, param, Math.round(next * 100) / 100);
  },
  push(p, context, settings, isTouch) {
    const param = knobOf(settings);
    if (param === "speed" && !isTouch && settings.pressKeepPitch) {
      return p.board.call("speed", { keep: "toggle" });
    }
    return setFx(p, param, FX_KNOBS[param].def);
  },
  feedback(p, key) {
    const param = knobOf(key.settings);
    const spec = FX_KNOBS[param];
    const val = fxValue(p, param);
    const changed = Math.abs(val - spec.def) > 0.001;
    return {
      title: spec.label,
      value: spec.fmt(val),
      indicator: {
        value: clamp(Math.round(((val - spec.lo) / (spec.hi - spec.lo)) * 100), 0, 100),
        bar_fill_c: changed ? "#7c5cff" : "#6c6c7a",
      },
    };
  },
};

// ------------------------------------------------------------------ Browse

const BROWSE = {
  voices: {
    title: "Voice",
    items: (p) => p.voices.map((v) => ({ id: v.name, label: v.shown || v.name })),
    on: (p, id) => voiceOn(p, id),
    pick: (p, id) => p.board.call("voice", voiceOn(p, id) ? { on: 0 } : { name: id }),
  },
  categories: {
    title: "Category",
    items: (p) => [{ id: "", label: "All sounds" }, ...p.categories.map((c) => ({ id: c, label: c }))],
    on: (p, id) => (p.status?.category || "") === id,
    pick: (p, id) => p.board.call("category", { name: id }),
  },
  stations: {
    title: "Radio",
    items: (p) => p.stations.map((s) => ({ id: s.id, label: s.name })),
    on: (p, id) => onAir(p, id),
    pick: (p, id) => p.board.call("radio", { id }),
  },
};

const browseOf = (settings) => (Object.hasOwn(BROWSE, settings.target ?? "") ? BROWSE[settings.target] : BROWSE.voices);

const browse = {
  action: DIAL_BROWSE,
  extras: true,
  async rotate(p, context, settings, ticks) {
    const key = p.keys.get(context);
    const items = browseOf(settings).items(p);
    if (key && items.length) {
      key.browseIdx = ((key.browseIdx || 0) + ticks % items.length + items.length) % items.length;
      await p.draw(context);
    }
    return undefined;   // only moved through the list: nothing sent
  },
  push(p, context, settings) {
    const kind = browseOf(settings);
    const items = kind.items(p);
    const item = items[(p.keys.get(context)?.browseIdx || 0) % Math.max(1, items.length)];
    return item ? kind.pick(p, item.id) : undefined;
  },
  feedback(p, key) {
    const kind = browseOf(key.settings);
    const items = kind.items(p);
    const idx = (key.browseIdx || 0) % Math.max(1, items.length);
    const item = items[idx];
    const active = Boolean(item && kind.on(p, item.id));
    return {
      title: `${kind.title} ${items.length ? `${idx + 1}/${items.length}` : ""}`.trim(),
      value: item ? `${active ? "● " : ""}${item.label}` : "None",
    };
  },
};

export default [volume, fx, browse];
