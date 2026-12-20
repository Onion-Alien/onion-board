// Settings for a dynamic board: Dynamic sound slot and Dynamic page keys.
"use strict";

function fillScopeSelect(sel, current) {
  const now = current ?? "*";
  sel.replaceChildren(
    option("*", "Active category", now === "*"),
    option("", "All sounds", now === ""),
  );
  for (const c of state.categories) sel.append(option(c, c, c === now));
}

PANELS.push({
  fill() {
    fillScopeSelect($("slot-scope"), settings.scope);
    fillScopeSelect($("page-scope"), settings.scope);
  },
  values() {
    $("slot-num").value = String(settings.slot || 1);
    $("slot-mode").value = settings.pressMode || "default";
    $("slot-pagesize").value = settings.pageSize ? String(settings.pageSize) : "";
    $("page-dir").value = settings.dir || "next";
    $("page-num").value = String(settings.page || 1);
    $("page-pagesize").value = settings.pageSize ? String(settings.pageSize) : "";
  },
  visibility() {
    $("page-num-row").hidden = ($("page-dir").value || "next") !== "set";
  },
});

saves("slot-num", (t) => ({ slot: Math.max(1, Math.min(32, Number(t.value) || 1)) }));
saves("slot-scope", (t) => ({ scope: t.value }));
saves("slot-mode", (t) => ({ pressMode: t.value }));
saves("slot-pagesize", (t) => ({ pageSize: Number(t.value) || 0 }));
saves("page-dir", (t) => ({ dir: t.value }));
saves("page-num", (t) => ({ page: Math.max(1, Number(t.value) || 1) }));
saves("page-scope", (t) => ({ scope: t.value }));
saves("page-pagesize", (t) => ({ pageSize: Number(t.value) || 0 }));
