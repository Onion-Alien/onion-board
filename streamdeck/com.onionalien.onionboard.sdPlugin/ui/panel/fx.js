// Settings for a Live FX & combos key: an FX preset, a voice combo, or reset.
"use strict";

PANELS.push({
  fill() {
    const plain = (names) => names.map((n) => ({ value: n, label: n }));
    fillPick($("fx-preset"), "— Pick an FX preset —", plain(state.presets), settings.preset || "");
    fillPick($("fx-setup"), "— Pick a voice combo —", plain(state.setups), settings.setup || "");
  },
  values() {
    $("fx-mode").value = settings.mode || "preset";
    $("fx-tab").value = settings.tab || "sounds";
    $("fx-toggle-off").checked = settings.toggleOff !== false;
  },
  visibility() {
    const mode = $("fx-mode").value || "preset";
    $("fx-preset-row").hidden = mode !== "preset";
    $("fx-setup-row").hidden = mode !== "setup";
    $("fx-toggle-row").hidden = mode === "reset";
  },
});

saves("fx-mode", (t) => ({ mode: t.value }));
saves("fx-preset", (t) => ({ preset: t.value }));
saves("fx-setup", (t) => ({ setup: t.value }));
saves("fx-tab", (t) => ({ tab: t.value }));
saves("fx-toggle-off", (t) => ({ toggleOff: t.checked }));
