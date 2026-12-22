// A dynamic board: Dynamic sound slot keys show the sounds of a category, a page at a
// time, and Dynamic page keys flip through the pages.
import { PAGE, SLOT, clamp } from "../common.js";
import { playSound, pressModeOf, releaseHeld, soundLook } from "./sounds.js";

// the sounds a scope shows: "" every sound, "*" the active category's, else that category's
function scopedSounds(p, scope = "*") {
  if (scope === "") return p.soundList;
  const cat = scope === "*" ? (p.status?.category || "") : scope;
  if (!cat) return p.soundList;
  return p.soundList.filter((s) => Array.isArray(s.categories) && s.categories.includes(cat));
}

// sounds per page: as set, or as many as the scope's highest slot number
function pageSize(p, scope = "*", explicit) {
  const n = Number(explicit);
  if (n > 0) return n;
  let maxSlot = 0;
  for (const k of p.keys.values()) {
    if (k.action === SLOT && (k.settings.scope ?? "*") === scope) {
      maxSlot = Math.max(maxSlot, Number(k.settings.slot) || 1);
    }
  }
  return Math.max(1, maxSlot || 8);
}

function totalPages(p, scope = "*", explicitPageSize) {
  const size = pageSize(p, scope, explicitPageSize);
  return Math.max(1, Math.ceil(scopedSounds(p, scope).length / size));
}

function currentPage(p, scope = "*", total) {
  return clamp(p.pages.get(scope) || 0, 0, total - 1);
}

function slotSound(p, settings) {
  const scope = settings.scope ?? "*";
  const slot = Math.max(1, Number(settings.slot) || 1);
  const size = pageSize(p, scope, settings.pageSize);
  const page = currentPage(p, scope, totalPages(p, scope, settings.pageSize));
  return scopedSounds(p, scope)[page * size + (slot - 1)] || null;
}

export default [
  {
    action: SLOT,
    dynamic: true,
    async press(p, context, settings, payload) {
      const sound = slotSound(p, settings);
      if (!sound) return;   // an empty slot does nothing (no angry alert)
      const res = await playSound(p, context, sound.id, sound.name, pressModeOf(settings, payload));
      return { res, showOk: settings.pressMode === "queue" };
    },
    release: releaseHeld,
    async look(p, settings) {
      const sound = slotSound(p, settings);
      if (sound) return soundLook(p, sound);
      const card = await p.controlCard("empty", false, "", "");
      return { image: card || p.plainImage({ empty: true }), title: "" };
    },
  },
  {
    action: PAGE,
    dynamic: true,
    async press(p, context, settings) {
      const scope = settings.scope ?? "*";
      const total = totalPages(p, scope, settings.pageSize);
      const cur = currentPage(p, scope, total);
      const dir = settings.dir || "next";
      let next = cur;
      if (dir === "next") next = (cur + 1) % total;
      else if (dir === "prev") next = (cur - 1 + total) % total;
      else if (dir === "set") next = clamp((Number(settings.page) || 1) - 1, 0, total - 1);
      p.pages.set(scope, next);
      await p.redrawDynamic();
    },
    async look(p, settings) {
      const scope = settings.scope ?? "*";
      const total = totalPages(p, scope, settings.pageSize);
      const cur = currentPage(p, scope, total);
      const dir = settings.dir || "next";
      const label = dir === "prev" ? p.t("Previous page")
        : dir === "set" ? p.t("Page {n}", { n: settings.page || 1 }) : p.t("Next page");
      const sub = `${cur + 1} / ${total}`;
      const out = await p.controlLook("page", false, label, sub);
      if (out.title) out.title = `${label}\n${sub}`;
      return out;
    },
  },
];
