// The plugin's action ids (as in manifest.json) and small helpers every feature uses.

export const UUID = "com.onionalien.onionboard";
export const PLAY = `${UUID}.play`;
export const STOP = `${UUID}.stop`;
export const RANDOM = `${UUID}.random`;
export const TOGGLE = `${UUID}.toggle`;
export const VOICE = `${UUID}.voice`;
export const SAY = `${UUID}.say`;
export const CONTROL = `${UUID}.control`;
export const FX = `${UUID}.fx`;
export const LEVEL = `${UUID}.level`;
export const RADIO = `${UUID}.radio`;
export const APP = `${UUID}.app`;
export const SLOT = `${UUID}.slot`;
export const PAGE = `${UUID}.page`;
export const DIAL_VOLUME = `${UUID}.dial-volume`;
export const DIAL_FX = `${UUID}.dial-fx`;
export const DIAL_BROWSE = `${UUID}.dial-browse`;

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
export const sameName = (a, b) => String(a || "").toLowerCase() === String(b || "").toLowerCase();

// a key press that sent nothing (a missing setting): not ok, but Onion Board is still there
export const NOTHING = { ok: false, status: 400, body: null, problem: "error" };
