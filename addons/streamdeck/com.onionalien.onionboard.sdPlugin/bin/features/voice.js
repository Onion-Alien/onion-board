// Voice keys: Voice changer (pick a voice, or a random one) and Say (text to speech).
import { SAY, VOICE, sameName } from "../common.js";

// the voice changer is on with this voice
export function voiceOn(p, name) {
  return Boolean(p.status?.voice) && sameName(p.status?.voice_name, name);
}

const SAY_LABELS = { clipboard: "Say clipboard", again: "Say again", stop: "Stop speaking" };

export default [
  {
    action: VOICE,
    extras: true,
    async press(p, context, settings) {
      const seconds = Number(settings.seconds) > 0 ? Number(settings.seconds) : undefined;
      if (settings.mode === "random") return { res: await p.board.call("voice", { random: 1, seconds }) };
      if (!settings.voice) return p.alert(context);
      const off = voiceOn(p, settings.voice) && settings.toggleOff !== false;
      return { res: await p.board.call("voice", off ? { on: 0 } : { name: settings.voice, seconds }) };
    },
    look(p, settings) {
      const isRandom = settings.mode === "random";
      const label = isRandom ? p.t("Random voice") : (settings.voice || p.t("Voice"));
      const active = !isRandom && voiceOn(p, settings.voice);
      const sub = Number(settings.seconds) > 0 ? `${settings.seconds}s` : (active ? p.t("On") : "");
      return p.controlLook("voice_pick", active, label, sub);
    },
  },
  {
    action: SAY,
    async press(p, context, settings) {
      const mode = settings.mode || "text";
      if (Object.hasOwn(SAY_LABELS, mode)) return { res: await p.board.call("say", { [mode]: 1 }), showOk: true };
      const text = String(settings.text || "").trim();
      if (!text) return p.alert(context);
      return { res: await p.board.call("say", { text }), showOk: true };
    },
    look(p, settings) {
      const mode = settings.mode || "text";
      const label = (Object.hasOwn(SAY_LABELS, mode) && p.t(SAY_LABELS[mode])) || settings.label || settings.text || p.t("Say");
      return p.controlLook("say", false, label, mode === "text" ? "TTS" : "");
    },
  },
];
