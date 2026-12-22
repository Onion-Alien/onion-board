// Settings for a Volume, speed & pitch key: what it turns, which way, and how far.
"use strict";

const PERCENT = { steps: [2, 5, 10, 15, 25, 50], step: 10, lo: 0, hi: 1000, by: 1, def: 100, unit: "%" };
const LEVELS = {
  sounds: PERCENT,
  radio: PERCENT,
  app: PERCENT,
  speed: { steps: [0.05, 0.1, 0.25, 0.5], step: 0.1, lo: 0.25, hi: 2, by: 0.05, def: 1, unit: "x" },
  pitch: { steps: [1, 2, 3, 5, 12], step: 1, lo: -12, hi: 12, by: 1, def: 0, unit: "st" },
};
const levelWhat = () => (Object.hasOwn(LEVELS, settings.what ?? "") ? settings.what : "sounds");

PANELS.push({
  fill() {
    fillApps($("level-app"), settings.app || "");
  },
  values() {
    const spec = LEVELS[levelWhat()];
    $("level-what").value = levelWhat();
    $("level-press").value = settings.press || "up";
    const step = Number(settings.step) || spec.step;
    const unit = spec.unit === "st" ? " st" : spec.unit;
    $("level-step").replaceChildren(...spec.steps.map((n) => option(n, `${n}${unit}`, n === step)));
    Object.assign($("level-value"), { min: spec.lo, max: spec.hi, step: spec.by });
    $("level-value").value = String(settings.value ?? spec.def);
    $("level-unit").textContent = spec.unit;
  },
  visibility() {
    const set = settings.press === "set";
    $("level-app-row").hidden = levelWhat() !== "app";
    $("level-step-row").hidden = set;
    $("level-value-row").hidden = !set;
    $("level-up-help").hidden = LEVELS[levelWhat()] !== PERCENT || settings.press === "down";
  },
});

$("level-what").addEventListener("change", (e) => {
  // another scale: 50 % isn't a speed
  if (LEVELS[e.target.value] !== LEVELS[levelWhat()]) settings = { ...settings, step: undefined, value: undefined };
  save({ what: e.target.value });
  syncFormValues();
});
saves("level-app", (el) => ({ app: el.value }));
saves("level-press", (el) => ({ press: el.value }));
saves("level-step", (el) => ({ step: Number(el.value) }));
$("level-value").addEventListener("change", (e) => {
  const spec = LEVELS[levelWhat()];
  const typed = e.target.value === "" ? spec.def : Number(e.target.value);
  save({ value: Math.max(spec.lo, Math.min(spec.hi, typed)) });
  e.target.value = String(settings.value);
});
