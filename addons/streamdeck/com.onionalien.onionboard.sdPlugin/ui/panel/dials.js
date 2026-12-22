// Settings for the Stream Deck+ dials: Volume, Speed / Pitch / FX, Browse.
"use strict";

PANELS.push({
  fill() {
    fillApps($("dial-vol-app"), settings.app || "");
    const sel = $("dial-fx-param");
    const cur = settings.param || "speed";
    sel.replaceChildren();
    for (const [k, label] of Object.entries(state.fxKnobs || {})) sel.append(option(k, t(label), k === cur));
  },
  values() {
    $("dial-vol-target").value = settings.target || "sounds";
    $("dial-vol-step").value = String(settings.step || 5);
    $("dial-fx-keep").checked = Boolean(settings.pressKeepPitch);
    $("dial-browse-target").value = settings.target || "voices";
  },
  visibility() {
    $("dial-vol-app-row").hidden = ($("dial-vol-target").value || "sounds") !== "app";
    $("dial-fx-keep-row").hidden = ($("dial-fx-param").value || "speed") !== "speed";
  },
});

saves("dial-vol-target", (el) => ({ target: el.value }));
saves("dial-vol-app", (el) => ({ app: el.value }));
saves("dial-vol-step", (el) => ({ step: Number(el.value) || 5 }));
saves("dial-fx-param", (el) => ({ param: el.value }));
saves("dial-fx-keep", (el) => ({ pressKeepPitch: el.checked }));
saves("dial-browse-target", (el) => ({ target: el.value }));
