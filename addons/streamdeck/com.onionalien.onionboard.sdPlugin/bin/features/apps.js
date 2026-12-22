// App audio keys: send a program's sound (a game, Spotify, ...) into the mic, or stop it.
import { APP } from "../common.js";

// an app by its exe ("spotify" or "spotify.exe") or its shown name
export function findApp(p, name) {
  const q = String(name || "").toLowerCase();
  return p.apps.find((a) => a.exe?.toLowerCase() === q
    || a.exe?.toLowerCase().replace(/\.exe$/, "") === q
    || a.name?.toLowerCase() === q);
}

// Onion Board answered with an app's new state: keep it until the next list comes in
export function rememberApp(p, updated) {
  if (!updated?.exe) return;
  const i = p.apps.findIndex((a) => a.exe === updated.exe);
  if (i >= 0) p.apps[i] = updated;
  else p.apps.push(updated);
}

export default [
  {
    action: APP,
    extras: true,
    async press(p, context, settings) {
      if (!settings.app) return p.alert(context);
      const res = await p.board.call("app", { name: settings.app, send: "toggle" });
      if (res.ok) rememberApp(p, res.body);
      return { res };
    },
    look(p, settings) {
      const app = findApp(p, settings.app);
      const active = Boolean(app?.sending);
      const sub = app ? (app.running ? (active ? `${app.volume}%` : p.t("Off")) : p.t("Closed")) : "";
      return p.controlLook("app", active, app?.name || settings.app || p.t("App audio"), sub);
    },
  },
];
