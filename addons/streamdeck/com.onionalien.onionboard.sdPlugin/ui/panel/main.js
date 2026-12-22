// The settings panel's connection: Stream Deck opens it, the plugin sends what to pick
// from, and the connection status and "Connect by hand" box at the top.
"use strict";

function showStatus(p) {
  const box = $("status");
  box.classList.toggle("ok", Boolean(p.connected));
  box.classList.toggle("bad", !p.connected);
  $("status-text").textContent = p.connected
    ? `${t("Connected")} • Onion Board${p.version ? ` ${p.version}` : ""}`
    : t("Not connected");
  $("problem").hidden = !p.message;
  $("problem").textContent = p.message ? t(p.message) : "";
  $("get").hidden = p.problem !== "no_app";
}

let listsSig = "";

function fromPlugin(p) {
  state = p;
  showStatus(p);
  // the lists are filled again only when they changed (it asks every 3 seconds)
  const now = JSON.stringify([
    p.sounds, p.categories, p.toggles, p.voices, p.presets,
    p.setups, p.apps, p.stations, p.simples, p.modes, p.fxKnobs, p.connected,
  ]);
  if (now === listsSig) return;
  listsSig = now;
  fillAll();
  syncFormValues();
}

$("retry").addEventListener("click", () => send("sendToPlugin", { refresh: true }));
$("get-link").addEventListener("click", (e) => {
  e.preventDefault();
  send("sendToPlugin", { open: "site" });
});
for (const id of ["port", "token"]) {
  $(id).addEventListener("change", () => {
    globals = { port: $("port").value.trim(), token: $("token").value.trim() };
    send("setGlobalSettings", globals);
    send("sendToPlugin", { refresh: true });
  });
}

// Stream Deck calls this when the panel opens
// eslint-disable-next-line no-unused-vars
function connectElgatoStreamDeckSocket(port, inUUID, registerEvent, info, actionInfo) {
  uuid = inUUID;
  const a = JSON.parse(actionInfo);
  actionUUID = a.action;
  settings = a.payload?.settings || {};
  document.body.dataset.action = actionUUID.split(".").pop();   // shows that key's rows
  let language = "en";
  try {
    language = JSON.parse(info).application.language;
  } catch {
    // no info: English
  }
  useLanguage(language, () => connect(port, registerEvent));
}

function connect(port, registerEvent) {
  syncFormValues();

  ws = new WebSocket(`ws://127.0.0.1:${port}`);
  ws.onopen = () => {
    ws.send(JSON.stringify({ event: registerEvent, uuid }));
    send("getGlobalSettings");
    send("sendToPlugin", { refresh: true });
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.event === "sendToPropertyInspector") fromPlugin(msg.payload);
    else if (msg.event === "didReceiveSettings") {
      settings = msg.payload?.settings || {};
      syncFormValues();
    } else if (msg.event === "didReceiveGlobalSettings") {
      globals = msg.payload?.settings || {};
      $("port").value = globals.port || "";
      $("token").value = globals.token || "";
      $("manual").open = Boolean(globals.token);
    }
  };
  // while the panel is open: pick up sounds added in Onion Board, and it starting up
  setInterval(() => send("sendToPlugin", { refresh: true }), 3000);
}
