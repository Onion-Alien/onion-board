// Settings for a Board control key: play last, instant replay, category, sound mode, queue.
"use strict";

// the sound modes Onion Board always has, for before it has answered
const SIMPLE_MODES = [
  { key: "game", label: "Game" },
  { key: "voice", label: "Voice chat" },
  { key: "clean", label: "Clean" },
  { key: "advanced", label: "Advanced" },
];

function fillControlLists() {
  const catSel = $("ctrl-cat");
  const kind = settings.kind || "last";
  const curCat = settings.category ?? (kind === "category" ? "next" : "");
  catSel.replaceChildren();
  if (kind === "category") {
    catSel.append(
      option("next", t("Next category"), curCat === "next"),
      option("prev", t("Previous category"), curCat === "prev"),
      option("", t("All sounds"), curCat === ""),
    );
  } else {
    catSel.append(option("", t("Active category"), curCat === ""));
  }
  for (const c of state.categories) catSel.append(option(c, c, c === curCat));

  const modeSel = $("ctrl-mode");
  const curMode = settings.mode || "game";
  const simples = state.simples.length ? state.simples : SIMPLE_MODES;
  modeSel.replaceChildren();
  for (const s of simples) modeSel.append(option(s.key, state.simples.length ? s.label : t(s.label), s.key === curMode));
  for (const m of state.modes) {
    if (!simples.some((s) => s.key === m.key)) modeSel.append(option(m.key, m.label, m.key === curMode));
  }
}

PANELS.push({
  fill: fillControlLists,
  values() {
    $("ctrl-kind").value = settings.kind || "last";
    $("ctrl-shuffle").checked = Boolean(settings.shuffle);
  },
  visibility() {
    const kind = $("ctrl-kind").value || "last";
    $("ctrl-cat-row").hidden = kind !== "category" && kind !== "queue_cat";
    $("ctrl-mode-row").hidden = kind !== "mode";
    $("ctrl-shuffle-row").hidden = kind !== "queue_cat";
  },
});

$("ctrl-kind").addEventListener("change", (e) => {
  save({ kind: e.target.value });
  fillControlLists();
});
saves("ctrl-cat", (el) => ({ category: el.value }));
saves("ctrl-mode", (el) => ({ mode: el.value }));
saves("ctrl-shuffle", (el) => ({ shuffle: el.checked }));
