// Switch keys: turn one of Onion Board's on/off settings (live, mic, hotkeys, ...) on or off.
import { TOGGLE } from "../common.js";
import { TOGGLES } from "../onionboard.js";

const which = (settings) => (TOGGLES[settings.what] ? settings.what : "live");

export default [
  {
    action: TOGGLE,
    async press(p, context, settings) {
      const what = which(settings);
      const spec = TOGGLES[what];
      const res = what === "chat"
        ? await p.board.call("chat_rules", { on: spec.read(p.status) ? 0 : 1 })
        : await p.board.call(spec.api, { on: "toggle" });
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
      const image = await p.controlCard(what, on, spec.cardLabel || "");
      return { state: on ? 0 : 1, image, title: image ? "" : spec[on ? "on" : "off"] };
    },
  },
];
