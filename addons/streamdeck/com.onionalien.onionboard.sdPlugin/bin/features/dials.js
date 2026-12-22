// Stream Deck+ dials: Volume (sounds, radio or an app), Speed / Pitch / FX, and Browse
// (voices, categories or favourite stations). Turn = change, press = on/off, touch = reset.
import { DIAL_BROWSE, DIAL_FX, DIAL_VOLUME, clamp } from "../common.js";
import { FX_KNOBS } from "../onionboard.js";
import { fxLevel, levelNow, setLevel, turnLevel, volumeLevel } from "../levels.js";
import { findApp } from "./apps.js";
import { onAir } from "./radio.js";
import { voiceOn } from "./voice.js";

// ------------------------------------------------------------------ Volume

// what a volume dial controls: its name, and whether it's muted
function volumeOf(p, settings) {
  const target = settings.target || "sounds";
  if (target === "radio") return { title: p.t("Radio"), muted: !p.status?.radio?.on };
  if (target === "app") {
    const app = findApp(p, settings.app);
    return { title: app?.name || settings.app || p.t("App"), muted: !app?.sending };
  }
  return { title: p.t("Sounds"), muted: p.status?.live === false };
}

const volume = {
  action: DIAL_VOLUME,
  extras: (settings) => settings.target === "app",   // the app list comes with the extras
  async rotate(p, context, settings, ticks) {
    const step = clamp(Number(settings.step) || 5, 1, 25);
    await turnLevel(p, volumeLevel(settings), ticks * step);
  },
  async push(p, context, settings, isTouch) {
    if (isTouch) {
      await setLevel(p, volumeLevel(settings), 100);
      return undefined;   // levels.js has polled already
    }
    const target = settings.target || "sounds";
    if (target === "radio") return p.board.call("radio", { on: "toggle" });
    if (target === "app" && settings.app) return p.board.call("app", { name: settings.app, send: "toggle" });
    return p.board.call("live", { on: "toggle" });
  },
  feedback(p, key) {
    const { title, muted } = volumeOf(p, key.settings);
    const value = levelNow(p, volumeLevel(key.settings));
    const shown = value === null ? "–" : `${value}%`;   // – : not known yet
    return {
      title,
      value: muted && value !== null ? `${p.t("Muted")} (${shown})` : shown,
      indicator: { value: clamp(Math.round(((value ?? 0) / 200) * 100), 0, 100), bar_fill_c: muted ? "#ff5c5c" : "#7c5cff" },
    };
  },
};

// ------------------------------------------------------------------ Speed / Pitch / FX

const knobOf = (settings) => (FX_KNOBS[settings.param] ? settings.param : "speed");

const fx = {
  action: DIAL_FX,
  async rotate(p, context, settings, ticks) {
    const param = knobOf(settings);
    await turnLevel(p, fxLevel(param), ticks * FX_KNOBS[param].step);
  },
  async push(p, context, settings, isTouch) {
    const param = knobOf(settings);
    if (param === "speed" && !isTouch && settings.pressKeepPitch) {
      return p.board.call("speed", { keep: "toggle" });
    }
    await setLevel(p, fxLevel(param), FX_KNOBS[param].def);
    return undefined;
  },
  feedback(p, key) {
    const param = knobOf(key.settings);
    const spec = FX_KNOBS[param];
    const val = levelNow(p, fxLevel(param)) ?? spec.def;
    const changed = Math.abs(val - spec.def) > 0.001;
    return {
      title: p.t(spec.label),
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
    items: (p) => [{ id: "", label: p.t("All sounds") }, ...p.categories.map((c) => ({ id: c, label: c }))],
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
      title: `${p.t(kind.title)} ${items.length ? `${idx + 1}/${items.length}` : ""}`.trim(),
      value: item ? `${active ? "● " : ""}${item.label}` : "–",
    };
  },
};

export default [volume, fx, browse];
