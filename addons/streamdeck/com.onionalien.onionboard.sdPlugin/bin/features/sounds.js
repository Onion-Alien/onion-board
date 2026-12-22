// Sound keys: Play sound, Stop all sounds, Random sound.
// `p` is the Plugin (actions.js): its state, its connection to Onion Board, its drawing.
import { PLAY, RANDOM, STOP, NOTHING } from "../common.js";
import { soundImage, keyTitle } from "../onionboard.js";

// how a key plays its sound. In a Multi Action nobody holds the key (Stream Deck lets go of
// it at once), so Hold to play just plays there.
export function pressModeOf(settings, payload) {
  return settings.pressMode === "hold" && payload?.isInMultiAction ? "default" : settings.pressMode;
}

// play a sound the way the key is set to: default, toggle, queue, solo or hold
export async function playSound(p, context, soundId, fallbackName, pressMode = "default") {
  if (!soundId) return NOTHING;
  const isPlaying = Boolean(p.status?.playing?.includes(soundId));
  if (pressMode === "toggle" && isPlaying) return p.board.call("stop", { id: soundId });
  if (pressMode === "queue") return p.board.call("queue", { id: soundId });
  if (pressMode === "solo") {   // the sounds only: the radio, programs and voices carry on
    const stopped = await p.board.call("stop_sounds");
    if (stopped.status === 404) await p.board.call("stop");   // an older Onion Board
  }
  const key = pressMode === "hold" ? p.keys.get(context) : null;
  const hold = { id: null, released: false };   // id: once Onion Board has answered
  if (key) key.hold = hold;
  let res = await p.board.call("play", { id: soundId });
  if (!res.ok && res.status === 404 && fallbackName) {
    res = await p.board.call("play", { name: fallbackName });
  }
  hold.id = res.body?.playing || soundId;
  if (hold.released) await p.board.call("stop", { id: hold.id });   // let go before the answer
  return res;
}

// a "hold" key let go: stop the sound it started
export async function releaseHeld(p, context) {
  const key = p.keys.get(context);
  const hold = key?.hold;
  if (!hold) return;
  key.hold = null;
  hold.released = true;
  p.bumpFast();
  if (hold.id === null) return;   // still being started: playSound stops it
  await p.board.call("stop", { id: hold.id });
  await p.tick();
}

// a sound's card (lit with its progress while it plays), or a plain picture + its name
export async function soundLook(p, sound, fallbackName = "") {
  const id = sound?.id;
  const playing = Boolean(id && p.status?.playing?.includes(id));
  const raw = playing ? Number(p.status?.playing_progress?.[id] || 0) : 0;
  // short sounds don't show progress (it would only flicker); 5 % steps keep the cache small
  const progress = playing && (sound?.duration || 0) >= 3 ? Math.round(raw * 20) / 20 : 0;
  const card = sound?.look && p.problem === null ? await p.card(sound, playing, progress) : null;
  if (card) return { image: card, title: "" };
  return {
    image: soundImage({ color: sound?.color, playing, progress, problem: p.problem }),
    title: keyTitle(sound?.name || fallbackName),
  };
}

export default [
  {
    action: PLAY,
    async press(p, context, settings, payload) {
      if (!settings.sound) return p.alert(context);
      const res = await playSound(p, context, settings.sound, settings.name, pressModeOf(settings, payload));
      return { res, showOk: settings.pressMode === "queue" };
    },
    release: releaseHeld,
    look(p, settings) {
      const sound = p.sounds.get(settings.sound) || (settings.sound ? { id: settings.sound } : null);
      return soundLook(p, sound, settings.name);
    },
  },
  {
    action: STOP,
    async press(p, context, settings) {
      const res = await p.board.call("stop");
      if (res.ok && settings.clearQueue) await p.board.call("queue", { clear: 1 });
      return { res, showOk: true };
    },
    async look(p) {
      const n = p.status?.playing?.length || 0;
      const image = await p.controlCard("stop", n > 0, "", n > 0 ? p.t("{n} playing", { n }) : "");
      return image ? { image } : { image, title: n > 0 ? `${p.t("Stop")}\n(${n})` : "" };
    },
  },
  {
    action: RANDOM,
    async press(p, context, settings) {
      const all = settings.category === undefined || settings.category === "*";
      const res = await p.board.call("random", all ? {} : { category: settings.category });
      return { res, showOk: true };
    },
    async look(p, settings) {
      const sub = settings.category && settings.category !== "*" ? settings.category : "";
      return { image: await p.controlCard("random", false, "", sub) };
    },
  },
];
