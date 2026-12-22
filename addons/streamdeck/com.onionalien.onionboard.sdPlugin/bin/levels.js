// The levels a dial or a key turns: the volumes, the live speed, pitch and effects. Turns come
// faster than Onion Board answers, so they add up here, and one request at a time sends
// the newest level.
import { NOTHING, clamp } from "./common.js";
import { FX_KNOBS } from "./onionboard.js";
import { findApp, rememberApp } from "./features/apps.js";

// a dial's turn says so: the app counts it for its Dial It In achievement (nothing else).
// A key passes null.
const DIAL = "dial";
const num = (v) => (v === undefined || v === null ? null : Number(v));

// A level: `get` reads it (null: not known yet), `set` sends it. Turning up ends at `hi`,
// but a level that's higher already stays; `max` is the most Onion Board takes.
export function volumeLevel(settings, from = DIAL) {
  const target = settings.target || "sounds";
  const range = { lo: 0, hi: 200, max: 1000 };
  if (target === "radio") {
    return { ...range, id: "radio", get: (p) => num(p.status?.radio?.volume),
             set: (p, value) => p.board.call("radio_volume", { set: value, from }) };
  }
  if (target === "app") {
    return { ...range, id: `app|${settings.app || ""}`,
             get: (p) => num(findApp(p, settings.app)?.volume),
             set: async (p, value) => {
               const res = await p.board.call("app", { name: settings.app, volume: value, from });
               if (res.ok) rememberApp(p, res.body);
               return res;
             } };
  }
  return { ...range, id: "sounds", get: (p) => num(p.status?.volume),
           set: (p, value) => p.board.call("volume", { set: value, from }) };
}

export function fxLevel(param, from = DIAL) {
  const { lo, hi, def } = FX_KNOBS[param];
  const range = { lo, hi, max: hi, id: `fx|${param}` };
  if (param === "speed" || param === "pitch") {
    return { ...range, get: (p) => num(p.status?.[param]),
             set: (p, value) => p.board.call(param, { set: value, from }) };
  }
  return { ...range, get: (p) => (p.status ? Number(p.status.effects?.[param] ?? def) : null),
           set: (p, value) => p.board.call("effects", { [param]: value, from }) };
}

// the level now: where it's being turned to, or what Onion Board last said (null: unknown)
export function levelNow(p, level) {
  return p.turning.get(level.id)?.value ?? level.get(p);
}

export function turned(level, now, by) {
  const next = by > 0 ? Math.min(now + by, Math.max(level.hi, now)) : Math.min(now + by, level.max);
  return Math.round(Math.max(level.lo, next) * 100) / 100;
}

// Change a level by an amount.
export async function turnLevel(p, level, by) {
  if (levelNow(p, level) === null) {   // not known yet: ask, or it would start from a guess
    p.extrasAt = 0;
    await p.tick(true);
    if (level.get(p) === null) await p.tick();   // the Radio tab opens for its station list
  }
  const now = levelNow(p, level);
  if (now === null) return NOTHING;
  const next = turned(level, now, by);
  return next === now ? undefined : setLevel(p, level, next);
}

// Set a level. While one is on its way, the newest value goes next (the rest are skipped).
export async function setLevel(p, level, to) {
  const value = clamp(to, level.lo, level.max);
  const going = p.turning.get(level.id);
  if (going) {
    going.value = value;
    p.drawLevels();
    return going.sent;
  }
  const turn = { value };
  p.turning.set(level.id, turn);
  p.drawLevels();
  turn.sent = send(p, level, turn);
  return turn.sent;
}

async function send(p, level, turn) {
  let res;
  let last;
  try {
    do {
      do {
        last = turn.value;
        res = await level.set(p, last);
      } while (res.ok && turn.value !== last);
      p.noteResult(res);
      // until a status from after the change is in, `turning` is where the level is
      if (res.ok) await p.tick();
    } while (res.ok && turn.value !== last);
  } finally {
    p.turning.delete(level.id);
  }
  if (!res.ok) await p.tick();
  else p.drawLevels();
  return res;
}
