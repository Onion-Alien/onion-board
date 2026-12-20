// Settings for the voice keys: Voice changer and Say (text to speech).
"use strict";

PANELS.push({
  fill() {
    const voices = state.voices.map((v) => ({ value: v.name, label: v.shown || v.name }));
    fillPick($("voice-name"), "— Pick a voice —", voices, settings.voice || "");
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

saves("voice-mode", (t) => ({ mode: t.value }));
saves("voice-name", (t) => ({ voice: t.value }));
saves("voice-toggle-off", (t) => ({ toggleOff: t.checked }));
saves("voice-seconds", (t) => ({ seconds: Number(t.value) || 0 }));
saves("say-mode", (t) => ({ mode: t.value }));
saves("say-text", (t) => ({ text: t.value }));
saves("say-label", (t) => ({ label: t.value }));
