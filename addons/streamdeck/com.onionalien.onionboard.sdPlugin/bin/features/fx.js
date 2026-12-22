// Live FX & combos keys: an FX preset, a voice combo (setup), or reset the FX.
import { FX, sameName } from "../common.js";

const TABS = { radio: "Radio", apps: "Apps" };   // where a combo goes, when it isn't the sounds

export default [
  {
    action: FX,
    extras: true,
    async press(p, context, settings) {
      const mode = settings.mode || "preset";
      if (mode === "reset") return { res: await p.board.call("reset"), showOk: true };
      if (mode === "setup") {
        const tab = settings.tab || "sounds";
        const cur = p.setupsOn?.[tab] || "";
        const off = cur && cur === settings.setup && settings.toggleOff !== false;
        const res = await p.board.call("setup", { name: off ? "" : (settings.setup || ""), tab });
        if (res.ok && res.body?.on) p.setupsOn = res.body.on;
        return { res };
      }
      const name = settings.preset || "";
      if (!name) return p.alert(context);
      const off = sameName(p.status?.preset, name) && settings.toggleOff !== false;
      return { res: await p.board.call("effects", off ? { reset: 1 } : { preset: name }) };
    },
    look(p, settings) {
      const mode = settings.mode || "preset";
      if (mode === "reset") return p.controlLook("reset", false, p.t("Reset FX"));
      if (mode === "setup") {
        const tab = settings.tab || "sounds";
        const active = Boolean(settings.setup && p.setupsOn?.[tab] === settings.setup);
        return p.controlLook("fx", active, settings.setup || p.t("Voice combo"), TABS[tab] ? p.t(TABS[tab]) : "");
      }
      const active = Boolean(settings.preset) && sameName(p.status?.preset, settings.preset);
      return p.controlLook("fx", active, settings.preset || p.t("FX preset"));
    },
  },
];
