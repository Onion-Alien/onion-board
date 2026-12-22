// Settings for an App audio key: which program's sound it sends into the mic.
"use strict";

// a program list (the Volume dial and keys use it too)
function fillApps(sel, cur) {
  sel.replaceChildren(option("", t("— Pick a program —"), !cur));
  for (const a of state.apps) {
    sel.append(option(a.exe, a.running ? `${a.name} (${t("running")})` : a.name, a.exe === cur || a.name === cur));
  }
  if (cur && !state.apps.some((a) => a.exe === cur || a.name === cur)) sel.append(option(cur, cur, true));
}

PANELS.push({
  fill() {
    fillApps($("app-name"), settings.app || "");
  },
});

saves("app-name", (el) => ({ app: el.value }));
