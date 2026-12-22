// Settings for a dynamic board: Dynamic sound slot and Dynamic page keys.
"use strict";

function fillScopeSelect(sel, current) {
  const now = current ?? "*";
  sel.replaceChildren(
    option("*", t("Active category"), now === "*"),
    option("", t("All sounds"), now === ""),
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

saves("slot-num", (el) => ({ slot: Math.max(1, Math.min(32, Number(el.value) || 1)) }));
saves("slot-scope", (el) => ({ scope: el.value }));
saves("slot-mode", (el) => ({ pressMode: el.value }));
saves("slot-pagesize", (el) => ({ pageSize: Number(el.value) || 0 }));
saves("page-dir", (el) => ({ dir: el.value }));
saves("page-num", (el) => ({ page: Math.max(1, Number(el.value) || 1) }));
saves("page-scope", (el) => ({ scope: el.value }));
saves("page-pagesize", (el) => ({ pageSize: Number(el.value) || 0 }));
