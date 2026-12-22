// Settings for the voice keys: Voice changer and Say (text to speech).
"use strict";

PANELS.push({
  fill() {
    const voices = state.voices.map((v) => ({ value: v.name, label: v.shown || v.name }));
    fillPick($("voice-name"), t("— Pick a voice —"), voices, settings.voice || "");
  },
  values() {
    $("voice-mode").value = settings.mode || "pick";
    $("voice-toggle-off").checked = settings.toggleOff !== false;
    $("voice-seconds").value = settings.seconds ? String(settings.seconds) : "";
    $("say-mode").value = settings.mode || "text";
    $("say-text").value = settings.text || "";
    $("say-label").value = settings.label || "";
  },
  visibility() {
    $("voice-pick-row").hidden = ($("voice-mode").value || "pick") !== "pick";
    $("say-text-rows").hidden = ($("say-mode").value || "text") !== "text";
  },
});

saves("voice-mode", (el) => ({ mode: el.value }));
saves("voice-name", (el) => ({ voice: el.value }));
saves("voice-toggle-off", (el) => ({ toggleOff: el.checked }));
saves("voice-seconds", (el) => ({ seconds: Number(el.value) || 0 }));
saves("say-mode", (el) => ({ mode: el.value }));
saves("say-text", (el) => ({ text: el.value }));
saves("say-label", (el) => ({ label: el.value }));
