// Switch keys: turn one of Onion Board's on/off settings (live, mic, hotkeys, ...) on or off.
import { TOGGLE } from "../common.js";
import { TOGGLES } from "../onionboard.js";

// On or Off, as picked for a Switch in a Multi Action (manifest.json's States: 0 On, 1 Off).
// null: a key of its own, which flips.
function wanted(payload) {
  const state = payload?.isInMultiAction ? payload.userDesiredState : undefined;
  return state === 0 || state === 1 ? state === 0 : null;
}

const which = (settings) => (TOGGLES[settings.what] ? settings.what : "live");

export default [
  {
    action: TOGGLE,
    async press(p, context, settings, payload) {
      const what = which(settings);
      const spec = TOGGLES[what];
      let on = wanted(payload);
      if (on === null && what === "chat") on = !spec.read(p.status);   // chat_rules can't toggle
      const res = await p.board.call(spec.api, { on: on === null ? "toggle" : Number(on) });
      // show the new state at once, before the next status comes in
      if (res.ok && res.body && typeof res.body[what] === "boolean") {
        p.status = { ...(p.status || {}), [what]: res.body[what] };
      }
      return { res };
    },
    async look(p, settings) {
      const what = which(settings);
      const spec = TOGGLES[what];
      const on = spec.read(p.status);
      const image = await p.controlCard(what, on, spec.cardLabel ? p.t(spec.cardLabel) : "");
      // without a card: "Muted", or the switch's name with On / Off under it
      const word = p.t(spec[on ? "on" : "off"] || (on ? "On" : "Off"));
      return { state: on ? 0 : 1, image, title: image ? "" : (spec.name ? `${p.t(spec.name)}\n${word}` : word) };
    },
  },
];
