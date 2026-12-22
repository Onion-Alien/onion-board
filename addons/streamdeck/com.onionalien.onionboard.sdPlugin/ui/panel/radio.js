// Settings for a Radio key: a favourite station, a random one, or star the one playing.
"use strict";

PANELS.push({
  fill() {
    const stations = state.stations.map((st) => ({ value: st.id, label: st.name }));
    const cur = settings.station || "";
    fillPick($("radio-station"), t("— Pick a favorite station —"), stations, cur, settings.stationName || cur);
  },
  values() {
    $("radio-mode").value = settings.mode || "station";
    $("radio-list").value = settings.list || "";
    $("radio-toggle-off").checked = settings.toggleOff !== false;
  },
  visibility() {
    const mode = $("radio-mode").value || "station";
    $("radio-station-row").hidden = mode !== "station";
    $("radio-list-row").hidden = mode !== "random";
  },
});

saves("radio-mode", (el) => ({ mode: el.value }));
saves("radio-station", (el) => {
  const st = state.stations.find((x) => x.id === el.value);
  return { station: t.value, stationName: st?.name || "" };
});
saves("radio-list", (el) => ({ list: el.value }));
saves("radio-toggle-off", (el) => ({ toggleOff: el.checked }));
