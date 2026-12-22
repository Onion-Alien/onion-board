// Settings for the sound keys: Play sound (a searchable list with previews), Stop all
// sounds, Random sound.
"use strict";

function fmtDur(s) {
  const sec = Math.round(Number(s) || 0);
  if (!sec) return "";
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}

function fillSoundCatFilter() {
  const sel = $("sound-cat");
  const prev = sel.value;
  sel.replaceChildren(option("", t("All categories"), prev === ""));
  for (const c of state.categories) sel.append(option(c, c, c === prev));
}

function fillSounds() {
  const q = $("search").value.trim().toLowerCase();
  const cat = $("sound-cat").value;
  const list = $("sound-list");
  list.replaceChildren();

  const shown = state.sounds.filter((s) => {
    if (cat && !(s.categories || []).includes(cat)) return false;
    if (q && !s.name.toLowerCase().includes(q)) return false;
    return true;
  });

  if (settings.sound && !state.sounds.some((s) => s.id === settings.sound) && !q && !cat) {
    const gone = { id: settings.sound, name: `${settings.name || "?"} (${t("not found")})`, color: "#666", duration: 0 };
    list.append(makeSoundRow(gone, true, true));
  }
  for (const s of shown) list.append(makeSoundRow(s, s.id === settings.sound, false));
  $("none").hidden = state.sounds.length > 0 || !state.connected;
}

function makeSoundRow(s, selected, missing) {
  const row = document.createElement("div");
  row.className = `sound-item${selected ? " selected" : ""}`;
  row.setAttribute("role", "option");
  row.setAttribute("aria-selected", String(selected));

  const sw = document.createElement("span");
  sw.className = "swatch";
  sw.style.background = s.color || "#7c5cff";

  const name = document.createElement("span");
  name.className = "sound-name";
  name.textContent = s.name;

  const dur = document.createElement("span");
  dur.className = "sound-dur";
  dur.textContent = fmtDur(s.duration);

  row.append(sw, name, dur);

  if (!missing) {
    const play = document.createElement("button");
    play.type = "button";
    play.className = "play-btn";
    play.textContent = "▶";
    play.title = t("Preview sound");
    play.addEventListener("click", (e) => {
      e.stopPropagation();
      send("sendToPlugin", { preview: s.id });
    });
    row.append(play);
  }

  row.addEventListener("click", () => {
    if (missing) return;
    save({ sound: s.id, name: s.name });
    fillSounds();
  });
  return row;
}

// Random sound: which category it picks from
function fillRandomCategories() {
  const sel = $("category");
  const now = settings.category ?? "*";
  sel.replaceChildren(
    option("*", t("The category showing"), now === "*"),
    option("", t("Any sound"), now === ""),
  );
  for (const c of state.categories) sel.append(option(c, c, c === now));
}

PANELS.push({
  fill() {
    fillSoundCatFilter();
    fillSounds();
    fillRandomCategories();
  },
  values() {
    $("play-mode").value = settings.pressMode || "default";
    $("stop-clear-queue").checked = Boolean(settings.clearQueue);
  },
});

$("search").addEventListener("input", fillSounds);
$("sound-cat").addEventListener("change", fillSounds);
$("stop-preview").addEventListener("click", () => send("sendToPlugin", { stopPreview: true }));
saves("play-mode", (el) => ({ pressMode: el.value }));
saves("stop-clear-queue", (el) => ({ clearQueue: el.checked }));
saves("category", (el) => ({ category: el.value }));
