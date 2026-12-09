// Settings for a Switch key: which of Onion Board's on/off settings it flips.
"use strict";

PANELS.push({
  fill() {
    const sel = $("what");
    const now = settings.what || "live";
    sel.replaceChildren();
    for (const [k, label] of Object.entries(state.toggles)) sel.append(option(k, label, k === now));
  },
});

saves("what", (t) => ({ what: t.value }));
