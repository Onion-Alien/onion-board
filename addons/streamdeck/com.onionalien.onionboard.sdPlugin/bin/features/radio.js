// Radio keys: a favourite station, a random station, or star the one playing.
import { RADIO } from "../common.js";

const LISTS = { favorites: "Favorites", popular: "Popular", recent: "Recent" };

// this station is on air
export function onAir(p, id) {
  const radio = p.status?.radio;
  return Boolean(radio?.on && radio?.station?.id === id);
}

export default [
  {
    action: RADIO,
    extras: true,
    async press(p, context, settings) {
      const mode = settings.mode || "station";
      if (mode === "random") {
        return { res: await p.board.call("radio_random", settings.list ? { list: settings.list } : {}) };
      }
      if (mode === "star") return { res: await p.board.call("radio_star", { on: "toggle" }), showOk: true };
      if (!settings.station) return p.alert(context);
      const off = onAir(p, settings.station) && settings.toggleOff !== false;
      return { res: await p.board.call("radio", off ? { on: 0 } : { id: settings.station }) };
    },
    look(p, settings) {
      const mode = settings.mode || "station";
      if (mode === "random") return p.controlLook("radio", false, p.t("Random station"), LISTS[settings.list] ? p.t(LISTS[settings.list]) : "");
      if (mode === "star") {
        const starred = Boolean(p.status?.radio?.station?.fav);
        return p.controlLook("radio", starred, p.t("Star station"), starred ? p.t("Starred") : "");
      }
      const active = onAir(p, settings.station);
      return p.controlLook("radio", active, settings.stationName || p.t("Radio station"), active ? p.t("Playing") : "");
    },
  },
];
