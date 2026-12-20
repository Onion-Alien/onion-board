// Board control keys: play last, instant replay, category, sound mode, queue.
import { CONTROL } from "../common.js";

const SIMPLE_MODES = ["game", "voice", "clean", "advanced"];

async function press(p, context, settings) {
  const kind = settings.kind || "last";
  if (kind === "last") return { res: await p.board.call("last"), showOk: true };
  if (kind === "replay") return { res: await p.board.call("replay"), showOk: true };
  if (kind === "category") {
    const target = settings.category ?? "next";
    const step = target === "next" || target === "prev";
    return { res: await p.board.call("category", step ? { step: target } : { name: target }) };
  }
  if (kind === "mode") {
    const m = settings.mode || "game";
    return { res: await p.board.call("mode", SIMPLE_MODES.includes(m) ? { simple: m } : { set: m }) };
  }
  if (kind === "queue_cat") {
    const cat = settings.category || p.status?.category || "";
    if (!cat) return p.alert(context);
    const res = await p.board.call("queue", { category: cat, shuffle: settings.shuffle ? 1 : 0 });
    return { res, showOk: true };
  }
  if (kind === "queue_clear") return { res: await p.board.call("queue", { clear: 1 }), showOk: true };
  return undefined;
}

function look(p, settings) {
  const kind = settings.kind || "last";
  const ok = p.problem === null;
  if (kind === "replay") return p.controlLook("replay", false, "Instant replay");
  if (kind === "category") {
    const target = settings.category ?? "next";
    if (target === "next") return p.controlLook("category", false, "Next category");
    if (target === "prev") return p.controlLook("category", false, "Prev category");
    const active = ok && (p.status?.category || "") === target;
    return p.controlLook("category", active, target || "All sounds");
  }
  if (kind === "mode") {
    const m = settings.mode || "game";
    const found = p.simples.find((s) => s.key === m) || p.modes.find((s) => s.key === m);
    const active = ok && (p.status?.simple === m || p.status?.mode === m);
    return p.controlLook("mode", active, found?.label || m);
  }
  if (kind === "queue_cat") {
    const label = settings.category ? `Queue ${settings.category}` : "Queue category";
    return p.controlLook("queue", false, label, settings.shuffle ? "Shuffle" : "");
  }
  if (kind === "queue_clear") {
    const n = p.status?.queue?.length || 0;
    return p.controlLook("queue", n > 0, "Clear queue", n > 0 ? `${n} queued` : "");
  }
  return p.controlLook("last", false, "Play last");
}

export default [
  {
    action: CONTROL,
    extras: (settings) => settings.kind === "mode",   // the mode names come with the extras
    press,
    look,
  },
];
