// Volume, speed & pitch keys, for a Stream Deck without dials: one press turns a level up,
// down or sets it, and the key shows where it is.
import { LEVEL } from "../common.js";
import { FX_KNOBS } from "../onionboard.js";
import { fxLevel, levelNow, setLevel, turnLevel, volumeLevel } from "../levels.js";
import { findApp } from "./apps.js";

const NAMES = { sounds: "Sounds", radio: "Radio", app: "App", speed: "Speed", pitch: "Pitch" };
const RTL = /[\u0590-\u08ff]/;   // after Arabic "+3" reads "3+" without a left-to-right mark
const isFx = (what) => what === "speed" || what === "pitch";

function read(settings) {
  const what = Object.hasOwn(NAMES, settings.what ?? "") ? settings.what : "sounds";
  const press = ["up", "down", "set"].includes(settings.press) ? settings.press : "up";
  const step = Number(settings.step) > 0 ? Number(settings.step) : { speed: 0.1, pitch: 1 }[what] ?? 10;
  const level = isFx(what) ? fxLevel(what, null) : volumeLevel({ target: what, app: settings.app }, null);
  const asked = Number(settings.value ?? (isFx(what) ? FX_KNOBS[what].def : 100));
  const target = Number.isFinite(asked) ? Math.max(level.lo, Math.min(level.max, asked)) : level.lo;
  return { what, press, step, level, target };
}

export default [
  {
    action: LEVEL,
    extras: (settings) => settings.what === "app",   // the app list comes with the extras
    async press(p, context, settings) {
      const { what, press, step, level, target } = read(settings);
      if (what === "app" && !settings.app) return p.alert(context);
      if (press === "set") return { res: await setLevel(p, level, target) };
      return { res: await turnLevel(p, level, press === "up" ? step : -step) };
    },
    async look(p, settings) {
      const { what, press, level, target } = read(settings);
      const now = levelNow(p, level);
      const shown = (v) => (isFx(what) ? FX_KNOBS[what].fmt(v) : `${v}%`);
      const name = (what === "app" && (findApp(p, settings.app)?.name || settings.app)) || p.t(NAMES[what]);
      // a key that sets a level says which one ("Pitch +3": the unit is with the level below)
      const to = { speed: `${target}x`, pitch: `${target > 0 ? "+" : ""}${target}` }[what] ?? `${target}%`;
      const label = press === "set" ? `${name} ${RTL.test(name) ? "\u200e" : ""}${to}` : name;
      const there = press === "set" && now !== null && Math.abs(now - target) < 0.005;
      const sub = now === null ? "–" : shown(now);   // – : not known yet
      const out = await p.controlLook(`${isFx(what) ? what : "volume"}_${press}`, there, label, sub);
      if (out.title) out.title += `\n${sub}`;
      return out;
    },
  },
];
