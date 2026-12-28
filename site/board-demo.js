// The clickable Onion Board on the home page: the app's own layout, icons, themes and
// Settings texts (board-demo-data.js), styled by board-demo.css. Pads, tabs, search,
// hotkeys, sorting, pad size, the player and the themes all work. Whatever needs Windows
// (your mic, links, radio, the voice changer...) says so and points to the download.
(function () {
  "use strict";
  var D = window.ONION_BOARD_DATA, site = window.onionSite || {};
  if (!D) return;
  // a few line icons the app paints that the data has no copy of yet
  var EXTRA = {
    globe: '<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z"/></g>',
    chev: '<path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    chevd: '<path d="M7 10l5 5 5-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    grid: '<g fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><rect x="4" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.5"/></g>'
  };
  Object.keys(EXTRA).forEach(function (k) { if (!D.icons[k]) D.icons[k] = EXTRA[k]; });
  var DL = "https://github.com/Onion-Alien/onion-board/releases/latest/download/OnionBoardSetup.exe";

  // ------------------------------------------------------------------ helpers
  function h(tag, attrs, kids) {
    var el = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "html") el.innerHTML = v;
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    });
    (kids || []).forEach(function (c) { if (c) el.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    if (tag === "img") el.addEventListener("error", function retry() {   // a dropped picture (a phone on a bad network): ask once more
      el.removeEventListener("error", retry);
      var src = el.getAttribute("src");
      if (src) setTimeout(function () { el.setAttribute("src", src + (src.indexOf("?") < 0 ? "?" : "&") + "again=1"); }, 400);
    });
    return el;
  }
  function icon(name, cls) {
    var s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("class", "i" + (cls ? " " + cls : ""));
    s.setAttribute("aria-hidden", "true");
    s.innerHTML = D.icons[name] || "";
    return s;
  }
  function btn(cls, label, iconName, onclick, attrs) {
    var b = h("button", Object.assign({ type: "button", class: "btn " + (cls || ""), onclick: onclick }, attrs || {}));
    if (iconName) b.appendChild(icon(iconName, "s"));
    if (label) b.appendChild(h("span", { class: "t", text: label }));
    return b;
  }
  function recBtn(cls, onclick) {
    var b = btn("rec " + (cls || ""), "Record", null, onclick);
    b.insertBefore(h("span", { class: "dotr" }), b.firstChild);
    return b;
  }
  function dd(b) { b.appendChild(icon("chevd", "dd")); return b; }
  // the app's mark (ui/kit/logo.py paint_logo): a gradient squircle, a soft highlight on
  // top, the white onion with its sprout, one layer in the gradient, and roots
  function logoMark() {
    var s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 100 100"); s.setAttribute("class", "i"); s.setAttribute("aria-hidden", "true");
    s.innerHTML = '<defs><linearGradient id="ob-lg1" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="100" y2="100">' +
      '<stop offset="0" style="stop-color:var(--accent)"/><stop offset="1" style="stop-color:var(--accent2)"/></linearGradient>' +
      '<linearGradient id="ob-lg2" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="60"><stop offset="0" stop-color="#fff" stop-opacity=".235"/>' +
      '<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>' +
      '<rect x="4" y="4" width="92" height="92" rx="26" fill="url(#ob-lg1)"/><rect x="4" y="4" width="92" height="92" rx="26" fill="url(#ob-lg2)"/>' +
      '<g style="color:var(--logo_fg)"><path d="M50,29 C50,20 46,15 38,12 M50,27 C51,19 55,14 60,10" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round"/>' +
      '<path d="M50,27 C57.25,36 79,42 79,59 C79,74 65.95,81 50,81 C34.05,81 21,74 21,59 C21,42 42.75,36 50,27 Z" fill="currentColor"/>' +
      '<path d="M50,27 C53.25,36 63,42 63,59 C63,74 57.15,81 50,81 C42.85,81 37,74 37,59 C37,42 46.75,36 50,27 Z" fill="none" stroke="url(#ob-lg1)" stroke-width="3.2" stroke-linecap="round"/>' +
      '<path d="M46.4,81 L44,87 M50,81 L50,87 M53.6,81 L56,87" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></g>';
    return h("span", { class: "logo mark" }, [s]);
  }
  function fmt(s) { return s.toFixed(1) + "s"; }
  function did(what) { if (site.did) site.did("demo-" + what); }
  function setRange(r) { r.style.setProperty("--p", ((r.value - r.min) / (r.max - r.min) * 100) + "%"); }

  // ------------------------------------------------------------------ the sounds
  // Real CC0 recordings from sounds/ (the try-it pads' own), or the page's made-up
  // stand-ins for the few that have no recording.
  var PADS = [
    { sfx: "horn", name: "Air Horn", art: "📯", c: "#d9771e", key: "1", tabs: ["Memes"] },
    { sfx: "boom", name: "Vine Boom", art: "💥", c: "#6a3d34", key: "2", tabs: ["Memes", "Reactions"] },
    { sfx: "trombone", name: "Sad Trombone", art: "🎺", c: "#2b5cc4", key: "3", tabs: ["Memes", "Music"] },
    { sfx: "buzzer", name: "Wrong Buzzer", art: "❌", c: "#8a2c4c", key: "4", tabs: ["Reactions"] },
    { sfx: "rimshot", name: "Ba Dum Tss", art: "🥁", c: "#1f6b5f", key: "5", tabs: ["Memes", "Reactions"] },
    { sfx: "clap", name: "Applause", art: "👏", c: "#b98a1c", key: "6", tabs: ["Reactions"] },
    { sfx: "laser", name: "Laser", art: "⚡", c: "#6b3fd1", key: "7", tabs: [] },
    { sfx: "coin", name: "Coin", art: "🪙", c: "#a37b12", key: "8", tabs: ["Reactions"] },
    { sfx: "drop", name: "Bass Drop", art: "🔊", c: "#23395b", key: "9", tabs: ["Music"] },
    { sfx: "ring", name: "Ding", art: "🔔", c: "#2d6a4f", key: "", tabs: ["Reactions"] },
    { sfx: "hoot", name: "Owl", art: "🦉", c: "#4a5a2a", key: "", tabs: [] },
    { sfx: "squeak", name: "Squeak", art: "🐭", c: "#7a3b6b", key: "", tabs: ["Memes"] }
  ];
  var LENS = { horn: 1.2, boom: 2.1, trombone: 2.6, buzzer: 0.9, rimshot: 1.6, clap: 2.6, laser: 0.6, coin: 0.6, drop: 2.4, ring: 0.8, hoot: 1.4, squeak: 0.1 };
  var COLOURS = ["#d9771e", "#c2334d", "#8a2c4c", "#6b3fd1", "#2b5cc4", "#1f6b5f", "#2d6a4f", "#b98a1c", "#6a3d34", "#3a3f4b"];
  var EMOJI = ["🎵", "📯", "💥", "🎺", "🥁", "👏", "⚡", "🪙", "🔊", "🔔", "🦉", "😂", "💀", "🐐", "🔥", "🤡", "👻", "🚨"];

  PADS.forEach(function (p, i) { p.id = i + 1; p.len = LENS[p.sfx]; p.plays = 0; });
  var nextId = PADS.length + 1;

  var S = {                       // everything the demo remembers (only for this visit)
    page: "sounds", tab: "All", tabs: ["All", "Memes", "Reactions", "Music"], q: "",
    sort: "mine", view: "pads", pad: 135, speed: 1, vol: 1, phones: 0.7, hear: true, repeat: false, overlap: false,
    live: true, mic: 1, theme: "Dark", textured: true, rail: false, src: "youtube", removed: [], last: null,
    setPage: "audio", advanced: false, toldSettings: false
  };

  // ------------------------------------------------------------------ playing
  var playing = [];               // { pad, src, t0, dur, buf, off }
  function gainNow() { return S.vol * S.phones * (S.hear ? 1 : 0) / 0.7; }
  function start(p, offset) {
    var a = site.audio && site.audio();
    if (!a) return;
    if (!auto.own) { did("pad"); apHeard(); }
    if (!S.overlap && playing.length) stopAll();   // Overlap off (the app's default): the new one takes over
    if (S.repeat && S.last && S.last !== p) setRepeat(false);   // Repeat goes off once another song takes over
    var buf = p.buf || (site.clip && site.clip(p.sfx)), item = { pad: p, t0: performance.now() };
    if (buf) {
      var src = a.ac.createBufferSource(), g = a.ac.createGain();
      src.buffer = buf; src.playbackRate.value = S.speed;
      g.gain.value = gainNow() * 0.7 * (p.vol === undefined ? 1 : p.vol);
      src.connect(g); g.connect(a.out);
      offset = offset || 0;
      src.start(a.ac.currentTime + 0.01, offset);
      item.src = src; item.g = g; item.buf = buf; item.off = offset;
      item.dur = (buf.duration - offset) / S.speed;
      p.len = buf.duration;
      src.onended = function () { end(item); if (S.repeat && S.last === p) start(p); };
      if (site.talk) site.talk(item.dur);
    } else {
      item.dur = (site.play ? site.play(p.sfx) : 0) || p.len || 1;
      item.timer = setTimeout(function () { end(item); }, item.dur * 1000);
    }
    p.plays++;
    S.last = p;
    playing.push(item);
    tick();
  }
  function end(item) {
    var i = playing.indexOf(item);
    if (i >= 0) playing.splice(i, 1);
    clearTimeout(item.timer);
    var el = padEl(item.pad);
    if (el && !playing.some(function (x) { return x.pad === item.pad; })) {
      el.classList.remove("on");
      el.querySelector(".prog").style.transform = "scaleX(0)";
    }
    showNow();
  }
  function setRepeat(on) {
    S.repeat = on;
    if (R.repeat) R.repeat.setAttribute("aria-pressed", String(on));
  }
  function stopAll() {
    playing.slice().forEach(function (it) {
      if (it.src) { it.src.onended = null; try { it.src.stop(); } catch (e) { /* already done */ } }
      end(it);
    });
    if (site.stop) site.stop();
  }
  var ticking = false;
  function tick() {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(function loop() {
      var now = performance.now();
      playing.forEach(function (it) {
        var el = padEl(it.pad);
        if (!el) return;
        el.classList.add("on");
        el.querySelector(".prog").style.transform = "scaleX(" + Math.min(1, (now - it.t0) / (it.dur * 1000)).toFixed(3) + ")";
      });
      showNow();
      var lvl = S.live && site.level ? site.level() : 0;
      if (R.meter) R.meter.style.transform = "scaleX(" + Math.min(1, lvl * 1.2).toFixed(3) + ")";
      if (playing.length || lvl > 0.01) requestAnimationFrame(loop);
      else { ticking = false; if (R.meter) R.meter.style.transform = "scaleX(0)"; }
    });
  }
  function showNow() {
    if (!R.now) return;
    var it = playing[playing.length - 1];
    R.nowName.textContent = it ? it.pad.name : (S.last ? S.last.name : "Pick a sound");
    R.playBtn.replaceChildren(icon(it ? "pause" : "play"));
    R.playBtn.setAttribute("aria-label", it ? "Pause" : "Play");
    var f = it ? Math.min(1, (performance.now() - it.t0) / (it.dur * 1000)) : 0;
    if (it && it.buf) f = (it.off + (performance.now() - it.t0) / 1000 * S.speed) / it.buf.duration;
    if (!R.seek._drag) { R.seek.value = Math.round(Math.min(1, f) * 1000); setRange(R.seek); }
    R.seek.classList.toggle("idle", !it);
  }

  // ------------------------------------------------------------------ the root
  var R = {}, root;
  function theme(name) {
    var t = D.themes[name] || D.themes.Dark;
    S.theme = D.themes[name] ? name : "Dark";
    Object.keys(t).forEach(function (k) { root.style.setProperty("--" + k, t[k]); });
    // Textured, as in the app: the theme's own pattern on the bars and cards (tiles from
    // tools/pictures/demo_textures.py) and a soft glow of its accents behind them
    root.style.setProperty("--tex", t.tex || "none");
    var k = light(t.bg) ? 0.55 : 1;
    root.style.setProperty("--glow1", rgba(t.accent, 0.22 * 0.4 * k));
    root.style.setProperty("--glow2", rgba(t.accent2, 0.14 * 0.4 * k));
    root.style.setProperty("--glow3", rgba(t.accent, 0.07 * 0.4 * k));
    var lum = (luma(t.accent) + luma(t.accent2)) / 2;
    root.style.setProperty("--logo_fg", lum > 165 ? "#0b1a10" : "#fff");
    root.classList.toggle("tex", S.textured);
    if (S.page === "sounds" && R.grid) drawGrid();   // (the pads' text follows the theme)
    root.classList.toggle("lantern", t.logo === "lantern");   // Halloween carves the logo into a jack-o'-lantern
    Array.prototype.forEach.call(root.querySelectorAll(".ob-theme"), function (b) { b.setAttribute("aria-pressed", b.dataset.name === S.theme ? "true" : "false"); });
    if (R.repaint) R.repaint();
  }

  function rgb(c) { c = c.replace("#", ""); return [0, 2, 4].map(function (i) { return parseInt(c.substr(i, 2), 16); }); }
  function rgba(c, a) { return "rgba(" + rgb(c).join(",") + "," + a.toFixed(3) + ")"; }
  function luma(c) { var v = rgb(c); return 0.299 * v[0] + 0.587 * v[1] + 0.114 * v[2]; }
  function light(c) { var v = rgb(c); return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2] > 128; }

  // One way of saying "the real app does this": the same toast everywhere.
  var toastT = 0;
  function toast(title, text, withDl) {
    var t = R.toast;
    t.replaceChildren(h("div", { class: "tx" }, [h("b", { text: title }), h("span", { text: text })]));
    if (withDl) t.appendChild(h("a", { class: "btn small acc", href: DL, "data-goatcounter-click": "download-demo" }, [icon("download", "s"), "Download free"]));
    t.classList.toggle("withdl", !!withDl);
    // over the Voice tab's bars, not on their buttons
    var bars = root.querySelector(".ob-bars:not([hidden])");
    t.style.bottom = bars ? root.getBoundingClientRect().bottom - bars.getBoundingClientRect().top + 8 + "px" : "";
    t.classList.add("on");
    clearTimeout(toastT);
    toastT = setTimeout(function () { t.classList.remove("on"); }, withDl ? 6000 : 3800);
  }
  // Something the browser can't do (your mic, other apps, the internet's sounds...):
  // the same short note every time, with the download right there.
  function tryIt(what) {
    did("app-only");
    toast("Download it to try this", what + " works in the free app.", true);
  }

  // ------------------------------------------------------------------ menus and dialogs
  function closeMenu() { if (R.menu) { R.menu.remove(); R.menu = null; } }
  function menu(x, y, items) {
    closeMenu();
    var m = h("div", { class: "ob-menu", role: "menu" });
    items.forEach(function (it) {
      if (it === "-") return m.appendChild(h("hr"));
      if (it.el) return m.appendChild(it.el);
      if (it.note) return m.appendChild(h("div", { class: "note", text: it.note }));
      // like the app's QMenu: an item with its own icon shows that, the picked one in the
      // accent colour; a plain pick list keeps a tick column
      var b = h("button", { type: "button", role: it.tick !== undefined ? "menuitemradio" : "menuitem", disabled: it.off,
        class: (it.tick ? "on" : "") + (it.danger ? " danger" : "") || null,
        onclick: function () {
          // a submenu (an item with `items`) opens beside its row, as the app's does
          if (it.items) { var r = b.getBoundingClientRect(); closeMenu(); return menu(r.right - 4, r.top - 6, it.items); }
          closeMenu(); it.fn();
        } });
      if (it.items) b.setAttribute("aria-haspopup", "menu");
      if (it.tick !== undefined) b.setAttribute("aria-checked", it.tick ? "true" : "false");
      b.appendChild(it.icon ? icon(it.icon, "mi") : it.tick !== undefined ? (it.tick ? icon("check", "tick") : h("span", { class: "tick" })) : it.plain ? document.createTextNode("") : icon("more", "tick"));
      b.appendChild(h("span", { text: it.t }));
      if (it.sub || it.items) b.appendChild(icon("chev", "ob-msub"));
      m.appendChild(b);
    });
    root.appendChild(m);
    var box = root.getBoundingClientRect(), mw = m.offsetWidth, mh = m.offsetHeight;
    m.style.left = Math.max(4, Math.min(x - box.left, box.width - mw - 4)) + "px";
    m.style.top = Math.max(4, Math.min(y - box.top, box.height - mh - 4)) + "px";
    R.menu = m;
    var first = m.querySelector("button:not(:disabled)");
    if (first) first.focus({ preventScroll: true });
  }
  function menuAt(el, items) { var r = el.getBoundingClientRect(); menu(r.left, r.bottom + 4, items); }
  function dialog(title, body, actions) {
    var veil = h("div", { class: "ob-veil", onclick: function (e) { if (e.target === veil) close(); } });
    var foot = h("div", { class: "foot" });
    var dlg = h("div", { class: "ob-dlg", role: "dialog", "aria-label": title }, [h("h3", { text: title }), h("div", { class: "body" }, body), foot]);
    function close() { veil.remove(); document.removeEventListener("keydown", esc, true); }
    function esc(e) { if (e.key === "Escape") { e.stopPropagation(); close(); } }
    actions.forEach(function (a) { foot.appendChild(btn(a.acc ? "acc" : "", a.t, null, function () { if (a.fn() !== false) close(); })); });
    document.addEventListener("keydown", esc, true);
    veil.appendChild(dlg);
    root.appendChild(veil);
    return { close: close, el: dlg };
  }

  // ------------------------------------------------------------------ Live controls
  // The app's Live controls pop-up (ui/speedpitch.py) from the 1x button on the player and
  // Effects on Radio and Apps: a click outside, Escape or its button closes it. The speed
  // works here; the rest shows what's there and points to the download.
  var FX_PARAMS = [["bass", "Bass", -12, 18, 1, " dB"], ["treble", "Treble", -12, 12, 1, " dB"], ["muffle", "Muffle", 0, 1, 0.01, "%"],
    ["reverb", "Reverb", 0, 1, 0.01, "%"], ["echo", "Echo", 0, 1, 0.01, "%"], ["crunch", "Distortion", 0, 1, 0.01, "%"]];
  var FX_PRESETS = [["Nightcore", { bass: 3 }, { speed: 1.3, keep: false }], ["Slowed + reverb", { reverb: 0.45, bass: 3 }, { speed: 0.8, keep: false }], ["Bass boosted", { bass: 12 }],
    ["Chipmunk", {}, { pitch: 7 }], ["Deep voice", { bass: 4 }, { pitch: -5 }], ["Underwater", { muffle: 0.8, reverb: 0.3, bass: 4 }]];
  var SETUPS = [{ name: "Deep demon", voice: "Demon" }, { name: "Tiny robot", voice: "Robot" }];   // the Voice tab's My voice combos
  function liveState() { return { pitch: 0, keep: true, red: false, fx: {}, preset: "", setup: "" }; }
  var LIVE = { sounds: liveState(), radio: liveState(), apps: liveState() };
  function xs(v) { return (+v.toFixed(2)) + "x"; }
  function shortName(n) { return n.length <= 14 ? n : n.slice(0, 13).trim() + "…"; }
  function liveLabel(what) {
    var L = LIVE[what], parts = [];
    if (what === "sounds") parts.push(xs(S.speed) + (L.pitch ? " " + (L.pitch > 0 ? "+" : "") + L.pitch : ""));
    else if (L.pitch) parts.push((L.pitch > 0 ? "+" : "") + L.pitch + " st");
    if (L.preset || Object.keys(L.fx).length) parts.push("FX");
    if (L.setup) parts.push(shortName(L.setup));
    return parts.join(" · ") || "Effects";
  }
  function paintLive(what) {
    var b = R.lc && R.lc[what], L = LIVE[what];
    if (!b) return;
    b.replaceChildren();
    if (what !== "sounds") b.appendChild(icon("wave", "s"));
    b.appendChild(h("span", { class: "t", text: liveLabel(what) }));
    var hot = S.speed >= 8 && what === "sounds" || Math.abs(L.pitch) > 12;
    b.classList.toggle("set", hot || (what === "sounds" && S.speed !== 1) || !!L.pitch || !!L.setup || !!L.preset || Object.keys(L.fx).length > 0);
    b.classList.toggle("hot", hot);
  }
  function liveBtn(what) {
    var b = h("button", { type: "button", class: "btn small ob-lc", "aria-haspopup": "dialog", "aria-expanded": "false",
      title: { radio: "Pitch and effects of the radio", apps: "Pitch and effects of the programs you send" }[what] || "Speed, pitch and effects of the sounds playing now" });
    b.addEventListener("click", function () { openLive(what, b); });
    R.lc[what] = b;
    paintLive(what);
    return b;
  }
  function setSpeed(v) {
    S.speed = Math.round(v * 100) / 100;
    playing.forEach(function (it) { if (it.src) it.src.playbackRate.value = S.speed; });
    paintLive("sounds");
  }
  function closeLive() {
    if (!R.pop) return;
    (R.pop.anchors || [R.pop.anchor]).forEach(function (a) { a.setAttribute("aria-expanded", "false"); });
    if (R.pop.off) R.pop.off();
    R.pop.el.remove();
    R.pop = null;
  }
  function bunPic() {
    if (document.getElementById("bun-icon")) {
      var s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      s.setAttribute("viewBox", "-6 -10 112 140"); s.setAttribute("class", "bun"); s.setAttribute("aria-hidden", "true");
      s.innerHTML = '<use href="#bun-icon"/>';
      return s;
    }
    return h("img", { class: "bun", src: "demo/ai/bun-robot.webp", alt: "" });
  }
  // A setting's value as the app's value box shows it (features/effects/soundpanel.py ValueBox):
  // 1.00x, +3 st, -2 dB, 40%, 100%
  function liveVal(q, v) {
    if (q.pct) return Math.round(v * 100) + "%";
    var t = q.unit === "x" ? v.toFixed(2) : String(Math.round(v));
    return (v > 0 && q.lo < 0 ? "+" : "") + t + q.unit;
  }
  // Where a value sits along its slider or knob, 0..1: "no change" (1x, 0 st, 100 %) in the
  // middle even when the range is lopsided, each half spreading its own side
  // (fxcontrols.ParamSlider centred); a range that starts at "no change" runs straight
  function liveFrac(q, v) {
    if (q.def <= q.lo) return (v - q.lo) / (q.hi - q.lo);
    return v <= q.def ? 0.5 * (v - q.lo) / (q.def - q.lo) : 0.5 + 0.5 * (v - q.def) / (q.hi - q.def);
  }
  function liveFromFrac(q, f) {
    f = Math.max(0, Math.min(1, f));
    var v = q.def <= q.lo ? q.lo + f * (q.hi - q.lo) : f <= 0.5 ? q.lo + f * 2 * (q.def - q.lo) : q.def + (f - 0.5) * 2 * (q.hi - q.def);
    return Math.max(q.lo, Math.min(q.hi, Math.round(v / q.step) * q.step));
  }
  // The app's ranges: liveknobs.PARAMS and speedpitch.SPEED / PITCH / VOLUME (Redline: 0.1-10x, ±36 st)
  var FX_Q = FX_PARAMS.map(function (p) { return { key: p[0], name: p[1], lo: p[2], hi: p[3], step: p[4], def: 0, unit: p[5] === "%" ? "" : p[5], pct: p[5] === "%" }; });
  function speedQ(red) { return { name: "Speed", lo: red ? 0.1 : 0.25, hi: red ? 10 : 2, def: 1, step: 0.05, unit: "x" }; }
  function pitchQ(red) { return { name: "Pitch", lo: red ? -36 : -12, hi: red ? 36 : 12, def: 0, step: 1, unit: " st" }; }
  var VOL_Q = { name: "Volume", lo: 0, hi: 400, def: 100, step: 5, unit: "%" };
  // A slider row (soundpanel.popup_slider): name | track | the value in its box
  function liveSlider(q, val, oninput, onset, tip) {
    var r = h("input", { type: "range", min: "0", max: "1000", step: "1", "aria-label": q.name, title: tip || null });
    var v = h("span", { class: "v" });
    function show(x) { r.value = String(Math.round(liveFrac(q, x) * 1000)); v.textContent = liveVal(q, x); r.setAttribute("aria-valuetext", v.textContent); setRange(r); }
    r.addEventListener("input", function () { var x = liveFromFrac(q, r.value / 1000); oninput(x); v.textContent = liveVal(q, x); r.setAttribute("aria-valuetext", v.textContent); setRange(r); });
    r.addEventListener("change", function () { show(liveFromFrac(q, r.value / 1000)); if (onset) onset(); });
    show(val);
    return h("div", { class: "ob-lrow" }, [h("span", { class: "n", text: q.name }), r, v]);
  }
  // A round knob (ui/kit/knob.py): drag up or right to turn it up (the whole range in
  // 160 px), the wheel a step a notch, a double-click back to "no change", the arrow keys.
  // The arc lights from "no change" to the value.
  var KNOB_SVG = "http://www.w3.org/2000/svg";
  function liveKnob(q, val, onchange, onset) {
    var x = val, sz = 52, w = 4, r = sz / 2 - w / 2 - 1, c = sz / 2, cap = r - w - 3, sweep = 270, top = 90 + sweep / 2;
    var svg = document.createElementNS(KNOB_SVG, "svg");
    svg.setAttribute("viewBox", "0 0 " + sz + " " + sz); svg.setAttribute("class", "knob"); svg.setAttribute("aria-hidden", "true");
    function pt(deg, rad) { var a = deg * Math.PI / 180; return [(c + rad * Math.cos(a)).toFixed(2), (c - rad * Math.sin(a)).toFixed(2)]; }
    function arc(f0, f1, cls) {
      var a0 = top - sweep * f0, a1 = top - sweep * f1, p0 = pt(a0, r), p1 = pt(a1, r);
      return '<path class="' + cls + '" d="M' + p0[0] + " " + p0[1] + " A" + r + " " + r + " 0 " + (a0 - a1 > 180 ? 1 : 0) + " 1 " + p1[0] + " " + p1[1] + '"/>';
    }
    var box = h("span", { class: "v" });
    var k = h("span", { class: "ob-knobw", tabindex: "0", role: "slider", "aria-label": q.name, "aria-valuemin": String(q.lo), "aria-valuemax": String(q.hi),
      title: "Drag up or down. Double-click: back to no change" }, [svg]);
    function paint() {
      var f = liveFrac(q, x), fr = liveFrac(q, q.def), lo = Math.min(f, fr), hi = Math.max(f, fr);
      var a = (top - sweep * f) * Math.PI / 180;
      var s = arc(0, 1, "g") + (hi - lo > 1e-6 ? arc(lo, hi, "on") : "") + '<circle class="cap" cx="' + c + '" cy="' + c + '" r="' + cap + '"/>';
      s += '<line class="ptr" x1="' + (c + cap * 0.3 * Math.cos(a)).toFixed(2) + '" y1="' + (c - cap * 0.3 * Math.sin(a)).toFixed(2) +
        '" x2="' + (c + (cap - 4) * Math.cos(a)).toFixed(2) + '" y2="' + (c - (cap - 4) * Math.sin(a)).toFixed(2) + '"/>';
      svg.innerHTML = s;
      box.textContent = liveVal(q, x);
      k.setAttribute("aria-valuenow", String(x)); k.setAttribute("aria-valuetext", box.textContent);
    }
    function set(v, done) {
      v = Math.max(q.lo, Math.min(q.hi, Math.round(v / q.step) * q.step));
      if (Math.abs(v - x) > 1e-9) { x = v; paint(); onchange(x); }
      if (done && onset) onset();
    }
    var press = null;
    k.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      press = { x: e.clientX, y: e.clientY, f: liveFrac(q, x) };
      k.setPointerCapture(e.pointerId); k.classList.add("down"); e.preventDefault(); k.focus({ preventScroll: true });
    });
    k.addEventListener("pointermove", function (e) {
      if (!press) return;
      set(liveFromFrac(q, press.f + ((e.clientX - press.x) - (e.clientY - press.y)) / 160));
    });
    function up() { if (press) { press = null; k.classList.remove("down"); if (onset) onset(); } }
    k.addEventListener("pointerup", up); k.addEventListener("pointercancel", up);
    k.addEventListener("dblclick", function () { set(q.def, true); });
    k.addEventListener("wheel", function (e) { e.preventDefault(); set(x + (e.deltaY < 0 ? 1 : -1) * (q.pct ? 0.01 : q.step), true); }, { passive: false });
    k.addEventListener("keydown", function (e) {
      var d = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1, PageUp: 10, PageDown: -10 }[e.key];
      if (d) { e.preventDefault(); set(x + d * (q.pct ? 0.01 : q.step), true); }
      else if (e.key === "Home") { e.preventDefault(); set(q.lo, true); }
      else if (e.key === "End") { e.preventDefault(); set(q.hi, true); }
    });
    paint();
    return h("div", { class: "ob-knob" }, [h("span", { class: "n", text: q.name }), k, box]);
  }
  // A preset's picture tile (features/effects/presettile.py): its picture over its name; picked,
  // the accent tint, ring and a tick
  function liveTile(name, on, fn) {
    var slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    return h("button", { type: "button", class: "ob-ltile", "aria-pressed": on ? "true" : "false", onclick: fn }, [
      h("span", { class: "pic" }, [h("img", { src: "demo/live/" + slug + ".webp", alt: "", loading: "lazy", draggable: "false" }), on ? h("i", { class: "tick" }, [icon("check", "s")]) : null]),
      h("span", { class: "nm", text: name })]);
  }
  // Live controls. Sounds: the panel over the pads that the player card's pill and its 1x
  // button open (features/sounds/livedock.py, SpeedPitchButton inline): My presets and My voice
  // combos with Save preset / Save as new pad / Reset on their row, the two cards, the
  // presets' picture tiles. Radio and Apps: the Effects pop-up beside its button
  // (SpeedPitchButton, not inline). A click outside, Escape or its button closes either.
  // The speed works here; the rest shows what's there and points to the download.
  function openLive(what, anchor) {
    var dock = what === "sounds";
    if (R.pop && (R.pop.anchor === anchor || dock && R.pop.dock)) return closeLive();
    closeLive(); closeMenu();
    var L = LIVE[what], hasSpeed = dock;
    var el = h("div", { class: "ob-lpop" + (dock ? " ob-ldock" : ""), role: "dialog", "aria-label": "Live controls" });
    var scroller = dock ? h("div", { class: "lbody" }) : el;
    if (dock) el.appendChild(scroller);
    function app(what2) { tryIt(what2); }
    function who() { return hasSpeed ? "your sounds" : what === "radio" ? "the radio" : "your programs"; }
    function quick(vals, fmt, fn) {
      return h("div", { class: "ob-lquick" }, vals.map(function (x) { return btn("", fmt(x), null, function () { fn(x); }); }));
    }
    function rule() { return h("hr"); }
    function draw() {
      var keepScroll = scroller.scrollTop;
      scroller.replaceChildren();
      var reset = btn("ob-lbig", "Reset", "reload", function () {
        if (hasSpeed) setSpeed(1);
        L.pitch = 0; L.fx = {}; L.preset = ""; L.setup = ""; L.vol = 100; L.keep = true;
        draw(); paintLive(what);
      }, { title: hasSpeed ? "Back to 1x, no pitch change, no effects and 100 % volume" : "Back to no pitch change, no effects and 100 % volume" });
      var btns = h("span", { class: "lbtns" }, [btn("ob-lbig", "Save preset", "plus", function () { app("Keeping your speed, pitch, effects and volume as a preset"); }, { title: "Keep the speed, pitch, effects and volume you have now as a preset of your own" }),
        hasSpeed ? btn("ob-lbig", "Save as new pad", "copy", function () { app("A copy of the sound playing now, with these changes, as its own pad"); }, { title: "A copy of the sound playing now with this speed, pitch and these effects on it, as a pad of its own" }) : null, reset]);
      if (!dock) {
        scroller.appendChild(h("div", { class: "lhead" }, [bunPic(), h("b", { text: "Live controls" }),
          h("span", { class: "lsub", text: { radio: "The radio", apps: "All programs" }[what] }), btns]));
        scroller.appendChild(rule());
      }
      // My presets (its row shares the buttons when there's room), then My voice combos:
      // the Voice tab's saved voices, on everything here
      var chips = h("div", { class: "lchips" });
      [{ name: "" }].concat(SETUPS).forEach(function (s) {
        chips.appendChild(h("button", { type: "button", class: "chip", "aria-pressed": L.setup === s.name ? "true" : "false", text: s.name || "No voice",
          title: s.voice ? "Voice changer: " + s.voice : null, onclick: function () {
            L.setup = s.name; draw(); paintLive(what);
            if (s.name) app((hasSpeed ? "Your sounds" : what === "radio" ? "The radio" : "Your programs") + " in your “" + s.name + "” voice");
          } }));
      });
      var mine = h("div", { class: "lsetups" }, [h("b", { text: "My presets" }), h("span", { class: "hint", text: "None saved yet" })]);
      if (dock) { mine.appendChild(btns); scroller.appendChild(h("div", { class: "ltop" }, [mine])); }
      else scroller.appendChild(mine);
      if (!dock) scroller.appendChild(rule());
      scroller.appendChild(h("div", { class: "lsetups" }, [h("b", { text: "My voice combos" }), chips]));
      if (!dock) scroller.appendChild(rule());
      // left: speed & pitch, the volume, Redline; right: the effects (cards on Sounds)
      var left = h("div", { class: "lcol" }), right = h("div", { class: "lcol fx" });
      if (hasSpeed) {
        left.appendChild(h("b", { class: "lhd", text: "Speed & pitch" }));
        left.appendChild(liveSlider(speedQ(L.red), S.speed, function (v) { setSpeed(v); }));
        left.appendChild(quick([0.5, 0.75, 1, 1.25, 1.5, 2], xs, function (x) { setSpeed(x); draw(); }));
      }
      left.appendChild(liveSlider(pitchQ(L.red), L.pitch, function (v) { L.pitch = v; paintLive(what); },
        function () { app("Changing the pitch" + (hasSpeed ? " without the speed" : "")); }));
      if (hasSpeed) {
        // with Keep pitch off the speed moves the pitch too: said under the slider, its line kept
        var st = !L.keep && Math.abs(Math.log2(S.speed)) > 1e-3 ? Math.round(120 * Math.log2(S.speed)) / 10 : 0;
        left.appendChild(h("span", { class: "hint lnote", style: st ? null : "visibility:hidden",
          text: st ? (L.pitch ? (st > 0 ? "+" : "") + st + " st from the speed, " + ((st + L.pitch) > 0 ? "+" : "") + (Math.round((st + L.pitch) * 10) / 10) + " st in all" : (st > 0 ? "+" : "") + st + " st from the speed") : "." }));
        var keep = h("input", { type: "checkbox", checked: L.keep });
        keep.addEventListener("change", function () { L.keep = keep.checked; draw(); app("Keeping the pitch while the speed changes"); });
        left.appendChild(h("label", { class: "chk", title: "Off: slower is also deeper and faster is higher, like a tape" }, [keep, h("span", { text: "Keep pitch when changing speed" })]));
      }
      left.appendChild(rule());
      left.appendChild(liveSlider(VOL_Q, L.vol === undefined ? 100 : L.vol, function (v) { L.vol = v; },
        function () { app("Turning " + who() + " up or down, live"); }, "How loud they are, up to 4 times as loud. Over 100 % the loudest bits are rounded off so it doesn't crackle"));
      left.appendChild(quick([50, 100, 150, 200, 300, 400], function (x) { return x + "%"; }, function (x) { L.vol = x; draw(); }));
      left.appendChild(rule());
      var red = h("input", { type: "checkbox", checked: L.red });
      red.addEventListener("change", function () {
        L.red = red.checked;
        if (!L.red) { if (hasSpeed) setSpeed(Math.max(0.25, Math.min(2, S.speed))); L.pitch = Math.max(-12, Math.min(12, L.pitch)); paintLive(what); }
        draw();
      });
      left.appendChild(h("label", { class: "chk lred", title: hasSpeed ? "Unlock silly speeds (up to 10x) and pitch (±36 st)" : "Unlock silly pitch (±36 st)" }, [red, h("span", { text: "Redline" })]));
      left.appendChild(h("span", { class: "hint lredsub", text: hasSpeed ? "Up to 10x speed and 36 st higher or lower" : "Up to 36 st higher or lower" }));
      right.appendChild(h("b", { class: "lhd", text: "Effects" }));
      right.appendChild(h("div", { class: "lknobs" }, FX_Q.map(function (q) {
        return liveKnob(q, L.fx[q.key] || 0, function (v) {
          if (v) L.fx[q.key] = v; else delete L.fx[q.key];
          L.preset = ""; paintLive(what); lightPresets();
        }, function () { app(q.name + " on " + (hasSpeed ? "your sounds" : what === "radio" ? "the radio" : "other apps' sound") + ", live"); });
      })));
      function pickPreset(p) {
        var on = L.preset !== p[0];
        L.preset = on ? p[0] : ""; L.fx = on ? Object.assign({}, p[1]) : {};
        var tune = (on && p[2]) || {};
        if (hasSpeed) { setSpeed(tune.speed || 1); L.keep = tune.keep !== false; }
        L.pitch = tune.pitch || (!hasSpeed && tune.speed ? Math.round(12 * Math.log2(tune.speed)) : 0);
        draw(); paintLive(what);
        if (on) app("“" + p[0] + "” on " + (hasSpeed ? "your sounds" : what === "radio" ? "the radio" : "other apps' sound"));
      }
      var presets = h("div", { class: dock ? "ob-ltiles" : "ob-lpresets" }, FX_PRESETS.map(function (p) {
        return dock ? liveTile(p[0], L.preset === p[0], function () { pickPreset(p); })
          : h("button", { type: "button", class: "btn small", "aria-pressed": L.preset === p[0] ? "true" : "false", text: p[0], onclick: function () { pickPreset(p); } });
      }));
      function lightPresets() { presets.querySelectorAll("[aria-pressed=true]").forEach(function (b) { b.setAttribute("aria-pressed", "false"); var t = b.querySelector(".tick"); if (t) t.remove(); }); }
      if (!dock) right.appendChild(presets);
      right.appendChild(h("div", { class: "hint", text: "A voice chat's noise suppression can wipe these out, deep bass too. Discord: Input Profile → Studio." }));
      scroller.appendChild(h("div", { class: "lcols" }, dock ? [left, right] : [left, h("i"), right]));
      if (dock) scroller.appendChild(presets);   // (the Radio and Apps pop-ups end at the columns)
      place();
      scroller.scrollTop = keepScroll;
    }
    function place() {
      var box = root.getBoundingClientRect(), main = R.main.getBoundingClientRect();
      if (dock) {
        // along the page's bottom, right above the player card, from the pads' left edge,
        // 800 px at most (two cards side by side) or one card's width when they don't fit;
        // as tall as it needs, over the categories up to the toolbar before it scrolls
        var card = R.player.getBoundingClientRect(), pillTop = R.lcpill.getBoundingClientRect().top, bar = R.main.querySelector(".ob-bar");
        var x = card.left - box.left, room = main.right - card.left - 8;
        var w = Math.min(800, room);
        el.classList.toggle("stacked", w < 750);
        if (w < 750) w = Math.min(w, 470);
        el.style.width = w + "px"; el.style.left = x + "px";
        var bottom = pillTop - box.top - 12, topY = (bar ? bar.getBoundingClientRect().bottom : main.top) - box.top + 8;
        el.style.maxHeight = Math.max(120, bottom - topY) + "px";
        el.style.top = Math.max(topY, bottom - el.offsetHeight) + "px";
        return;
      }
      var a = anchor.getBoundingClientRect();   // above its button, its right edge on the button's
      var pw = el.offsetWidth, ht = el.offsetHeight;
      var px = a.right - box.left - pw;
      if (px < main.left - box.left) px = a.left - box.left;
      px = Math.max(8, Math.min(px, box.width - pw - 8));
      var y = a.top - box.top - ht - 6;
      if (y < 8) y = a.bottom - box.top + 6;
      y = Math.max(8, Math.min(y, box.height - ht - 8));
      el.style.left = px + "px"; el.style.top = y + "px";
    }
    root.appendChild(el);
    var anchors = dock ? [R.lcpill, R.lc.sounds].filter(Boolean) : [anchor];
    var onResize = function () { if (R.pop && R.pop.el === el) place(); };
    window.addEventListener("resize", onResize);
    R.pop = { el: el, anchor: anchor, anchors: anchors, dock: dock, off: function () { window.removeEventListener("resize", onResize); } };
    anchors.forEach(function (a) { a.setAttribute("aria-expanded", "true"); });
    draw();
    did("live-" + what);
    var first = el.querySelector("input, button, [tabindex]");
    if (first) first.focus({ preventScroll: true });
  }

  // ------------------------------------------------------------------ Sounds page
  function shown() {
    var q = S.q.trim().toLowerCase();
    var list = PADS.filter(function (p) {
      return (S.tab === "All" || p.tabs.indexOf(S.tab) >= 0) && (!q || p.name.toLowerCase().indexOf(q) >= 0);
    });
    if (S.sort === "az") list.sort(function (a, b) { return a.name.localeCompare(b.name); });
    if (S.sort === "newest") list.sort(function (a, b) { return b.id - a.id; });
    if (S.sort === "most") list.sort(function (a, b) { return b.plays - a.plays; });
    return list;
  }
  function padEl(p) { return R.grid && R.grid.querySelector('[data-id="' + p.id + '"]'); }
  var dragging = null;
  // a pad fades from its colour to the theme's tile colour: its name (at the top) and
  // its key and length (at the foot) each take white or near-black, whichever reads
  // better there, so they pass 4.5:1 on every colour in every theme
  function mixHex(a, b, t) { var x = rgb(a), y = rgb(b); return "#" + x.map(function (v, i) { return ("0" + Math.round(v + (y[i] - v) * t).toString(16)).slice(-2); }).join(""); }
  function relLum(c) { return rgb(c).map(function (v) { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }).reduce(function (s, v, i) { return s + v * [0.2126, 0.7152, 0.0722][i]; }, 0); }
  function contrast(a, b) { var x = relLum(a), y = relLum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); }
  function inkOn(bg) { return contrast("#ffffff", bg) >= contrast("#000000", bg) ? "#ffffff" : "#000000"; }
  function padInk(c) {
    var t = (D.themes[S.theme] || D.themes.Dark).tile || "#1e1e24";
    var foot = mixHex(t, c, 0.28), top = mixHex(c, foot, 0.15);
    var nm = inkOn(top), sub = inkOn(foot);
    var badge = sub === "#ffffff" ? mixHex(foot, "#000000", 0.45) : mixHex(foot, "#ffffff", 0.6);
    return "--nm:" + nm + ";--sub:" + sub + ";--badge:" + badge + ";--sh:" + (nm === "#ffffff" ? "rgba(0,0,0,.55)" : "rgba(255,255,255,.35)") +
      ";--subsh:" + (sub === "#ffffff" ? "rgba(0,0,0,.7)" : "rgba(255,255,255,.4)");
  }
  function drawGrid() {
    var g = R.grid;
    g.replaceChildren();
    g.classList.toggle("list", S.view === "list");
    g.style.setProperty("--pad", S.pad + "px");
    var list = shown();
    list.forEach(function (p) {
      var el = h("button", {
        type: "button", class: "ob-pad", "data-id": p.id, style: "--c:" + p.c + ";" + padInk(p.c), draggable: S.sort === "mine" && !S.q ? "true" : null,
        title: p.name + (p.key ? " (hotkey " + p.key + ")" : "") + "\nRight-click for more",
        onclick: function () { start(p); },
        oncontextmenu: function (e) { e.preventDefault(); padMenu(p, e.clientX, e.clientY); },
        onkeydown: function (e) { if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) { e.preventDefault(); var r = el.getBoundingClientRect(); padMenu(p, r.left + 20, r.top + 20); } },
        ondragstart: function (e) { dragging = p; el.classList.add("drag"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", p.name); },
        ondragend: function () { dragging = null; el.classList.remove("drag"); },
        ondragover: function (e) { if (dragging && dragging !== p) { e.preventDefault(); el.classList.add("over"); } },
        ondragleave: function () { el.classList.remove("over"); },
        ondrop: function (e) {
          el.classList.remove("over");
          if (!dragging || dragging === p) return;
          e.preventDefault(); e.stopPropagation();
          PADS.splice(PADS.indexOf(dragging), 1);
          PADS.splice(PADS.indexOf(p), 0, dragging);
          did("reorder");
          drawGrid();
        }
      }, [
        h("span", { class: "nm", text: p.name }),
        h("span", { class: "art", text: p.art, "aria-hidden": "true" }),
        p.key ? h("span", { class: "key", text: p.key }) : null,
        h("span", { class: "len" }, [p.linked ? icon("link") : null, fmt(p.len || 1)]),
        h("i", { class: "prog" })
      ]);
      g.appendChild(el);
    });
    if (!list.length) g.appendChild(h("div", { class: "ob-none", text: S.q ? "No sounds called “" + S.q + "”. Press Enter to search the web for it." : "Nothing in " + S.tab + " yet. Right-click a sound and add it here." }));
    g.appendChild(R.drop);
    playing.forEach(function (it) { var el = padEl(it.pad); if (el) el.classList.add("on"); });
  }
  function drawTabs() {
    var t = R.tabs;
    t.replaceChildren();
    S.tabs.forEach(function (name) {
      t.appendChild(h("button", {
        type: "button", class: "tab", role: "tab", "aria-selected": S.tab === name ? "true" : "false", text: name,
        onclick: function () { S.tab = name; drawTabs(); drawGrid(); },
        oncontextmenu: function (e) {
          e.preventDefault();
          if (name === "All") return menu(e.clientX, e.clientY, [{ t: "Delete all sounds", icon: "trash", fn: function () { tryIt("Deleting all your sounds at once: it asks twice, and they wait in Recently deleted"); } }]);
          menu(e.clientX, e.clientY, [
            { t: "Rename", icon: "rename", fn: function () { renameTab(name); } },
            { t: "Remove tab (keeps its sounds)", icon: "trash", fn: function () {
              S.tabs.splice(S.tabs.indexOf(name), 1);
              PADS.forEach(function (p) { var i = p.tabs.indexOf(name); if (i >= 0) p.tabs.splice(i, 1); });
              if (S.tab === name) S.tab = "All";
              drawTabs(); drawGrid();
            } }
          ]);
        }
      }));
    });
    var plus = h("button", { type: "button", class: "plus", "aria-label": "Add a tab", title: "Add a tab", onclick: function () {
      var input = h("input", { class: "tabedit", "aria-label": "New tab's name", placeholder: "New tab", maxlength: "24" });
      function done(keep) {
        var v = input.value.trim();
        if (keep && v && S.tabs.indexOf(v) < 0) { S.tabs.push(v); S.tab = v; did("tab"); }
        drawTabs(); drawGrid();
      }
      input.addEventListener("keydown", function (e) { if (e.key === "Enter") done(true); if (e.key === "Escape") { e.stopPropagation(); done(false); } });
      input.addEventListener("blur", function () { done(true); });
      t.replaceChild(input, plus);
      input.focus();
    } }, [icon("plus", "s")]);
    t.appendChild(plus);
  }
  function renameTab(name) {
    var input = h("input", { class: "ob-field", value: name, maxlength: "24", style: "width:100%" });
    var f = h("div", { class: "field" }, [input]);
    dialog("Rename tab", [f], [{ t: "Cancel", fn: function () {} }, { t: "Rename", acc: true, fn: function () {
      var v = input.value.trim();
      if (!v || (v !== name && S.tabs.indexOf(v) >= 0)) return false;
      S.tabs[S.tabs.indexOf(name)] = v;
      PADS.forEach(function (p) { var i = p.tabs.indexOf(name); if (i >= 0) p.tabs[i] = v; });
      if (S.tab === name) S.tab = v;
      drawTabs(); drawGrid();
    } }]);
    setTimeout(function () { input.focus(); input.select(); }, 0);
  }
  function padMenu(p, x, y) {
    var items = [];
    if (playing.some(function (it) { return it.pad === p; })) items.push({ t: "Stop", icon: "stop", fn: stopAll });
    var pv = h("input", { type: "range", min: "0", max: "200", value: String(Math.round((p.vol === undefined ? 1 : p.vol) * 100)), "aria-label": "Volume", title: "This sound's volume (Ctrl+wheel on the pad too)" });
    var pct = h("span", { class: "pct", text: pv.value + "%" });
    setRange(pv);
    pv.addEventListener("input", function () { p.vol = pv.value / 100; pct.textContent = pv.value + "%"; setRange(pv); regain(); });
    items.push({ t: "Play next", icon: "play", fn: function () { start(p); } }, { el: h("div", { class: "vol" }, [icon("volume", "s"), pv, pct]) }, "-",
      { t: "Edit", icon: "edit", fn: function () { editPad(p); } },
      { t: "Rename", icon: "rename", fn: function () { renamePad(p); } },
      p.key ? { t: "Hotkey: " + p.key, icon: "keyboard", items: [
        { t: "Change", icon: "keyboard", fn: function () { hotkey(p); } },
        { t: "Remove hotkey", icon: "trash", fn: function () { p.key = ""; drawGrid(); } }] }
        : { t: "Set hotkey", icon: "keyboard", fn: function () { hotkey(p); } });
    var cats = S.tabs.slice(1).map(function (t) {
      return { t: t, icon: "tag", tick: p.tabs.indexOf(t) >= 0, fn: function () {
        var i = p.tabs.indexOf(t);
        if (i >= 0) p.tabs.splice(i, 1); else p.tabs.push(t);
        drawGrid();
      } };
    });
    cats.push("-", { t: "New category", icon: "plus", fn: function () { tryIt("Making a new category"); } });
    items.push({ t: "Categories", icon: "tag", items: cats });
    items.push("-",
      { t: "Duplicate", icon: "copy", fn: function () { tryIt("A second pad with the same sound, to give it other settings"); } },
      { t: "Export", icon: "download", fn: function () { tryIt("Saving a sound as a file to share with friends"); } },
      { t: "Open file location", icon: "folder", fn: function () { tryIt("Your sounds folder"); } },
      { t: "Remove", icon: "trash", danger: true, fn: function () { removePad(p); } });
    menu(x, y, items);
  }
  // Edit (its own window in the app, features/sounds/dialogs.py EditDialog, Simple view): one page
  // that scrolls, cards top to bottom: how the pad looks, Trim, Playback, Speed & loudness,
  // Effects. The name, colour, picture, speed and volume work here; the rest is the app's.
  function clock(x, d) { var s = Math.max(0, x), m = Math.floor(s / 60); s -= m * 60; return m + ":" + (s < 10 ? "0" : "") + s.toFixed(d); }
  function editPad(p) {
    var len = p.len || 1;
    var input = h("input", { value: p.name, maxlength: "40", "aria-label": "Name" });
    var tile = h("span", { class: "ob-etile", style: "--c:" + p.c, "aria-label": "Picture", role: "img" }, [h("span", { text: p.art })]);
    var sw = h("div", { class: "ob-swatches" }, COLOURS.map(function (c) {
      return h("button", { type: "button", style: "--c:" + c, "aria-label": "Colour " + c, "aria-pressed": p.c === c ? "true" : "false",
        onclick: function () { p.c = c; tile.style.setProperty("--c", c); Array.prototype.forEach.call(sw.children, function (b) { if (b.style.getPropertyValue("--c")) b.setAttribute("aria-pressed", b.style.getPropertyValue("--c") === c ? "true" : "false"); }); drawGrid(); } });
    }));
    sw.appendChild(btn("icon ob-cust", null, "palette", function () { tryIt("Any colour you like for a pad"); }, { title: "Custom colour…", "aria-label": "Custom colour" }));
    var pic = btn("", "Change picture", "image", function () {
      menuAt(pic, [{ t: "Pick an emoji", icon: "laugh", fn: function () { pickEmoji(p, function () { tile.firstChild.textContent = p.art; }); } },
        { t: "From a file…", icon: "folder", fn: function () { tryIt("Any picture from your PC (you can also drop one on the pad)"); } },
        { t: "From a link…", icon: "link", fn: function () { tryIt("A picture's address, a YouTube video or a web page"); } }]);
    });
    dd(pic);
    function card(title, kids, head) {
      return h("div", { class: "ob-ecard" }, [title ? h("div", { class: "eh" }, [h("b", { text: title }), head || null]) : null].concat(kids));
    }
    // Trim: the waveform between two handles (start and end)
    var bars = "", n = 120;
    for (var i = 0; i < n; i++) { var a = 0.08 + 0.9 * Math.exp(-i / 34) * (0.75 + 0.25 * Math.abs(Math.sin(i * 1.7))); bars += '<rect x="' + (i * 5 + 1) + '" y="' + (50 - a * 40).toFixed(1) + '" width="3" height="' + (a * 80).toFixed(1) + '"/>'; }
    var wave = h("div", { class: "ob-ewave", "aria-label": "Waveform", role: "img" });
    wave.innerHTML = '<svg viewBox="0 0 600 100" preserveAspectRatio="none" aria-hidden="true">' + bars + '</svg><i class="ln"></i><i class="hd l"></i><i class="hd r"></i>';
    function tbox(lbl, v) { return h("label", { class: "ob-etbox" }, [h("span", { text: lbl }), h("input", { value: v, "aria-label": lbl, readonly: true })]); }
    var trim = card("Trim", [wave,
      h("div", { class: "ob-etrim" }, [tbox("Start", clock(0, 2)), tbox("End", clock(len, 2)), h("span", { class: "dim", text: "plays " + clock(len, 1) + " of " + clock(len, 1) }),
        btn("small", "Keep all", null, function () {})]),
      h("small", { class: "dim", text: "Your file stays whole: only the part between the handles plays. Click the line to add a point. Right-click a point to remove it." })]);
    wave.addEventListener("click", function () { tryIt("Trimming a sound and drawing its volume"); });
    // Playback: hotkey, what a press does, loop
    var hk = btn("ob-hk", p.key || "Click to set", "keyboard", function () { hotkey(p); d.close(); });
    var mode = h("select", { "aria-label": "On press" }, ["Solo: stops the other sounds first (loops keep playing)", "Overlap: every press plays a new copy",
      "Toggle: press again stops it", "Queue: waits for the sounds playing to finish"].map(function (t) { return h("option", { text: t }); }));
    var more = btn("flat ob-emore", "More playback options", "chev", function () { tryIt("Hold to play, only others hear it, fades, a wait first and a cooldown"); });
    var play = card("Playback", [h("div", { class: "ob-prow" }, [h("span", { class: "ob-lab" }, [h("span", { class: "dim", text: "Hotkey" }), hk, btn("flat", "Clear", null, function () { p.key = ""; hk.querySelector("span").textContent = "Click to set"; drawGrid(); })]),
      h("span", { class: "ob-lab" }, [h("span", { class: "dim", text: "On press" }), h("span", { class: "sel ob-esel" }, [mode])]),
      h("label", { class: "chk" }, [h("input", { type: "checkbox" }), h("span", { text: "Loop until stopped" })])]), more]);
    // Speed & loudness: a slider row and its quick picks
    function srow(q, val, picks, set) {
      var row = liveSlider(q, val, set);
      var quick = h("div", { class: "ob-equick" }, picks.map(function (v) {
        return btn("small", q.unit === "x" ? v + "x" : v + "%", null, function () { set(v); var r = row.querySelector("input"); r.value = String(Math.round(liveFrac(q, v) * 1000)); setRange(r); row.querySelector(".v").textContent = liveVal(q, v); });
      }));
      return [row, quick];
    }
    var spd = p.speed || 1, vol = Math.round((p.vol === undefined ? 1 : p.vol) * 100);
    var speed = card("Speed & loudness", srow({ name: "Speed", lo: 0.25, hi: 2, def: 1, step: 0.05, unit: "x" }, spd, [0.5, 0.75, 1, 1.25, 1.5, 2], function (v) { p.speed = v; })
      .concat(srow({ name: "Volume", lo: 0, hi: 200, def: 100, step: 1, unit: "%" }, vol, [50, 100, 150, 200], function (v) { p.vol = v / 100; regain(); })));
    var fx = card("Effects", FX_Q.map(function (q) { return liveSlider(q, 0, function () {}, function () { tryIt("Effects on one sound, kept with it"); }); }),
      btn("", "Reset effects", "reload", function () {}));
    var bun = bunPic();
    var head = h("div", { class: "ob-ehead" }, [bun, h("div", { class: "tt" }, [h("h3", { text: "Edit sound" }), h("span", { class: "dim", text: clock(len, 1) + "   Effects: none" })]),
      h("div", { class: "ob-seg ob-emode" }, [btn("", "Simple", null, function () {}, { "aria-pressed": "true" }),
        btn("", "Advanced", null, function () { tryIt("The Advanced view: splices, zoom, an undo history, a 10-band EQ and every effect"); }, { "aria-pressed": "false" })])]);
    var look = card("", [h("div", { class: "ob-elook" }, [tile, h("div", { class: "nm" }, [h("span", { class: "dim", text: "Name" }), input,
      h("div", { class: "ob-crow" }, [pic, h("i", { class: "vr" }), sw])])])]);
    var d = dialog("Edit sound", [look, trim, play, speed, fx],
      [{ t: "Cancel", fn: function () {} }, { t: "Save", acc: true, fn: function () { var v = input.value.trim(); if (!v) return false; p.name = v; drawGrid(); } }]);
    d.el.classList.add("ob-edit");
    d.el.querySelector("h3").replaceWith(head);
    var foot = d.el.querySelector(".foot"), save = foot.lastChild;
    foot.insertBefore(btn("ob-prev", "Preview", "headphones", function () { start(p); }), foot.firstChild);
    var more2 = btn("acc icon", null, "chevd", function () { menuAt(more2, [{ t: "Save a copy", icon: "copy", fn: function () { d.close(); tryIt("A second pad with these settings, the first kept as it was"); } }]); }, { "aria-label": "More ways to save", title: "More ways to save" });
    foot.appendChild(h("span", { class: "ob-split" }, [save, more2]));
    setTimeout(function () { input.focus(); input.select(); }, 0);
  }
  function renamePad(p) {
    var input = h("input", { value: p.name, maxlength: "40", "aria-label": "Sound's name" });
    dialog("Rename sound", [h("div", { class: "field" }, [input])], [{ t: "Cancel", fn: function () {} }, { t: "Rename", acc: true, fn: function () {
      var v = input.value.trim();
      if (!v) return false;
      p.name = v; drawGrid();
    } }]);
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") { var v = input.value.trim(); if (v) { p.name = v; drawGrid(); input.closest(".ob-veil").remove(); } } });
    setTimeout(function () { input.focus(); input.select(); }, 0);
  }
  function pickEmoji(p, done) {
    var d;
    var grid = h("div", { class: "ob-emoji" }, EMOJI.map(function (e) {
      return h("button", { type: "button", text: e, "aria-pressed": p.art === e ? "true" : "false", onclick: function () { p.art = e; drawGrid(); d.close(); if (done) done(); } });
    }));
    d = dialog("Pick a picture", [grid, h("p", { class: "hint", text: "The app also takes your own pictures and GIFs." })], [{ t: "Close", fn: function () {} }]);
  }
  function hotkey(p) {
    var cap = h("div", { class: "btn ob-keycap wait", text: "Press a key…" });
    var d = dialog("Hotkey for " + p.name, [cap, h("p", { class: "hint", text: "Here it works while the demo has focus. In the app it works everywhere, even in a game." })],
      [{ t: "No hotkey", fn: function () { p.key = ""; drawGrid(); } }, { t: "Cancel", fn: function () {} }]);
    function grab(e) {
      if (e.key === "Escape" || e.key === "Tab") return;
      e.preventDefault(); e.stopPropagation();
      if (/^(Shift|Control|Alt|Meta)$/.test(e.key)) return;
      var k = (e.ctrlKey ? "Ctrl+" : "") + (e.altKey ? "Alt+" : "") + (e.shiftKey ? "Shift+" : "") + (e.key.length === 1 ? e.key.toUpperCase() : e.key);
      PADS.forEach(function (o) { if (o !== p && o.key === k) o.key = ""; });
      p.key = k;
      cap.textContent = k;
      document.removeEventListener("keydown", grab, true);
      did("hotkey");
      drawGrid();
      setTimeout(d.close, 450);
    }
    document.addEventListener("keydown", grab, true);
    var oldClose = d.close;
    d.close = function () { document.removeEventListener("keydown", grab, true); oldClose(); };
  }
  function removePad(p) {
    var i = PADS.indexOf(p);
    PADS.splice(i, 1);
    S.removed.unshift({ pad: p, at: i });
    drawGrid();
    clearTimeout(R.undoT);
    var u = h("div", { class: "ob-undo", role: "status" }, [h("span", { text: "Removed “" + p.name + "”" }),
      btn("small", "Undo", null, function () { restore(S.removed[0]); })]);
    if (R.undo) R.undo.remove();
    R.undo = u;
    root.appendChild(u);
    R.undoT = setTimeout(function () { u.remove(); }, 6000);
  }
  // Library > Recently deleted sounds: in the app a window lists them; here a menu does
  function deletedMenu(at) {
    if (!S.removed.length) return toast("Nothing deleted yet. Sounds you remove wait here.");
    menuAt(at, S.removed.slice(0, 8).map(function (r) { return { t: "Bring back “" + r.pad.name + "”", icon: "history", fn: function () { restore(r); } }; }));
  }
  function restore(r) {
    if (!r) return;
    S.removed.splice(S.removed.indexOf(r), 1);
    PADS.splice(Math.min(r.at, PADS.length), 0, r.pad);
    if (R.undo) R.undo.remove();
    drawGrid();
  }
  function addFiles(files) {
    var a = site.audio && site.audio();
    if (!a) return;
    var n = 0;
    Array.prototype.forEach.call(files, function (f) {
      if (!/^audio\/|\.(mp3|wav|ogg|m4a|flac|opus|webm)$/i.test(f.type + " " + f.name)) return;
      n++;
      f.arrayBuffer().then(function (b) {
        return new Promise(function (ok, no) { a.ac.decodeAudioData(b, ok, no); });
      }).then(function (buf) {
        PADS.push({ id: nextId++, name: f.name.replace(/\.[^.]+$/, "").slice(0, 40), art: "🎵", c: COLOURS[nextId % COLOURS.length],
                    key: "", tabs: S.tab === "All" ? [] : [S.tab], buf: buf, len: buf.duration, plays: 0 });
        drawGrid();
      }).catch(function () { toast("Can't read that one", "“" + f.name + "” didn't open in your browser. The app opens far more kinds of files."); });
    });
    if (n) { did("add-file"); toast("Added for this visit", "Your sounds stay on your computer: nothing is uploaded. The app keeps them for good."); }
    else toast("Those aren't sounds", "Drop audio files: MP3, WAV, OGG, M4A...");
  }
  function pickFiles() {
    var inp = h("input", { type: "file", accept: "audio/*", multiple: true, style: "display:none" });
    inp.addEventListener("change", function () { addFiles(inp.files); inp.remove(); });
    root.appendChild(inp);
    inp.click();
  }

  // Cards or a list: two icon buttons side by side, the one in use lit (panel.ViewToggle)
  function viewToggle(isList, set) {
    var box = h("div", { class: "ob-views" });
    function paint() { box.children[0].setAttribute("aria-pressed", isList() ? "false" : "true"); box.children[1].setAttribute("aria-pressed", isList() ? "true" : "false"); }
    box.append(h("button", { type: "button", "aria-label": "Show as cards", title: "Show as cards", onclick: function () { set(false); paint(); } }, [icon("sounds", "s")]),
      h("button", { type: "button", "aria-label": "Show as a list", title: "Show as a list", onclick: function () { set(true); paint(); } }, [icon("list", "s")]));
    paint();
    return box;
  }
  function soundsPage() {
    var search = h("input", { type: "search", placeholder: "Search sounds or paste a link", "aria-label": "Search sounds or paste a link", title: "Search sounds or paste a link", value: S.q });
    search.addEventListener("input", function () { S.q = search.value; drawGrid(); });
    search.addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      var v = search.value.trim();
      if (/^https?:\/\/|www\.|\.com\//i.test(v)) tryIt("Downloading a sound from a YouTube, TikTok or other link");
      else if (v && !shown().length) tryIt("Searching YouTube, SoundCloud and Myinstants for “" + v + "”");
    });
    var srcBtn = dd(h("button", { type: "button", class: "btn flat", "aria-label": "Search online", title: "Where to search" }, [icon(S.src, "s"), h("span", { class: "t srcw", text: "Search online" })]));
    srcBtn.addEventListener("click", function () {
      menuAt(srcBtn, [["youtube", "YouTube"], ["ytmusic", "YouTube Music"], ["soundcloud", "SoundCloud"], ["tiktok", "TikTok"], ["myinstants", "Myinstants"]].map(function (s) {
        return { t: s[1], icon: s[0], tick: S.src === s[0], fn: function () { S.src = s[0]; srcBtn.replaceChild(icon(s[0], "s"), srcBtn.firstChild); } };
      }));
    });
    var add = dd(btn("flat ob-add", "Add", "music"));
    add.addEventListener("click", function () {
      menuAt(add, [
        { t: "Sound files", icon: "music", fn: pickFiles },
        { t: "A whole folder", icon: "folder", fn: function () { tryIt("Adding a whole folder of sounds"); } },
        { t: "Record", icon: "mic", fn: function () { tryIt("Recording a sound"); } },
        { t: "From a link", icon: "link", fn: function () { tryIt("Downloading a sound from a YouTube, TikTok or other link"); } }
      ]);
    });
    var lib = dd(btn("flat ob-hide-m", "Library", "archive"));
    lib.addEventListener("click", function () {
      var items = [
        { t: "Free sound packs", icon: "store", fn: function () { tryIt("Getting free sound packs"); } },
        { t: "Import a backup or sound pack", icon: "folder", fn: function () { tryIt("Importing a backup or a sound pack"); } },
        { t: "Import from another soundboard", icon: "copy", sub: true, fn: function () { tryIt("Importing from Soundpad, Resanance, Soundux or EXP Soundboard"); } },
        { t: "Export everything (sounds + settings)", icon: "archive", fn: function () { tryIt("Backing up your sounds"); } },
        { t: "Export this category", icon: "folder", off: S.tab === "All", fn: function () { tryIt("Exporting a category"); } },
        "-",
        { t: "Recently deleted sounds", icon: "trash", fn: function () { deletedMenu(lib); } },
        { t: "Open the sounds folder", icon: "folder", fn: function () { tryIt("Your sounds folder"); } }];
      menuAt(lib, items);
    });
    var sortNames = { mine: "My order", az: "A–Z", newest: "Newest", most: "Most played" };
    var sortIcons = { mine: "sort", az: "rename", newest: "history", most: "star" };
    var sort = dd(btn("flat ob-hide-s", sortNames[S.sort], "sort"));
    sort.addEventListener("click", function () {
      var items = Object.keys(sortNames).map(function (k) {
        return { t: sortNames[k], icon: sortIcons[k], tick: S.sort === k, fn: function () { S.sort = k; sort.querySelector(".t").textContent = sortNames[k]; drawGrid(); } };
      });
      menuAt(sort, items);
    });
    var size = h("input", { type: "range", min: "110", max: "230", value: String(S.pad), "aria-label": "Pad size" });
    setRange(size);
    var sizeN = h("span", { class: "pct", text: String(S.pad) });
    // (soundsbuild.py btn_size) the card size, behind the sliders button at the toolbar's end
    var sizeB = btn("flat icon ob-szb", null, "sliders", function () {
      var was = R.menu && R.menu.classList.contains("ob-szmenu");
      closeMenu();
      if (was) return;
      var a = sizeB.getBoundingClientRect(), box = root.getBoundingClientRect();
      R.menu = h("div", { class: "ob-menu ob-szmenu" }, [h("div", { class: "r" }, [h("span", { text: "Card size" }), sizeN]), size]);
      root.appendChild(R.menu);
      R.menu.style.top = (a.bottom - box.top + 4) + "px";
      R.menu.style.left = Math.max(8, a.right - box.left - R.menu.offsetWidth) + "px";
    }, { "aria-label": "Card size", title: "Card size", "aria-haspopup": "dialog" });
    size.addEventListener("input", function () { S.pad = +size.value; sizeN.textContent = size.value; setRange(size); R.grid.style.setProperty("--pad", S.pad + "px"); });

    R.tabs = h("div", { class: "ob-tabs", role: "tablist" });
    R.grid = h("div", { class: "ob-grid ob-scroll" });
    R.drop = h("button", { type: "button", class: "ob-drop" }, [icon("download", "s"), h("span", { text: "Drop sound files here" })]);
    R.grid.addEventListener("dragover", function (e) { if (!dragging && e.dataTransfer.types.indexOf("Files") >= 0) { e.preventDefault(); R.drop.classList.add("hot"); } });
    R.grid.addEventListener("dragleave", function (e) { if (!R.grid.contains(e.relatedTarget)) R.drop.classList.remove("hot"); });
    R.grid.addEventListener("drop", function (e) { if (dragging) return; e.preventDefault(); R.drop.classList.remove("hot"); addFiles(e.dataTransfer.files); });
    R.drop.addEventListener("click", pickFiles);
    var page = h("div", { class: "ob-page" }, [
      // (soundsbuild.py) library actions, search, then the view controls on the right
      h("div", { class: "ob-bar ob-tools" }, [add, lib, h("span", { class: "ob-sep ob-hide-m" }), h("label", { class: "field ob-find" }, [icon("search", "s"), search]), srcBtn,
        h("span", { class: "ob-spare" }), sort, h("span", { class: "ob-sep ob-hide-s" }),
        viewToggle(function () { return S.view === "list"; }, function (l) { S.view = l ? "list" : "pads"; drawGrid(); }), sizeB]),
      // the overlay, quick hotkeys and the resource monitor end the categories' row
      h("div", { class: "ob-catrow" }, [R.tabs, h("div", { class: "ob-vtools" }, [
        btn("flat ob-ovb", "Overlay", "gamepad", function () { tryIt("The in-game overlay: your sounds over the game"); }, { "aria-label": "In-game overlay", title: "In-game overlay: open it or switch its preset" }),
        btn("flat icon", null, "keyboard", function () { tryIt("Setting the hotkeys people use most"); }, { "aria-label": "Quick hotkeys", title: "Quick hotkeys: set the ones people use most" }),
        btn("flat icon ob-hide-s", null, "wave", function () { tryIt("The resource monitor: what the app uses right now"); }, { "aria-label": "Resource monitor", title: "Resource monitor" })])]),
      R.grid
    ]);
    drawTabs(); drawGrid();
    return page;
  }

  // ------------------------------------------------------------------ the bars at the bottom
  function bars() {
    R.playBtn = h("button", { type: "button", class: "btn icon play", "aria-label": "Play", onclick: function () {
      if (playing.length) stopAll(); else start(S.last || shown()[0] || PADS[0]);
    } }, [icon("play")]);
    var stop = btn("icon ob-tp", null, "stop", stopAll, { "aria-label": "Stop", title: "Stop" });
    var next = btn("icon ob-tp", null, "next", function () {
      var list = shown(); if (!list.length) return;
      var i = S.last ? list.indexOf(S.last) : -1;
      start(list[(i + 1) % list.length]);
    }, { "aria-label": "Next sound", title: "Next sound" });
    R.nowName = h("span", { text: "Pick a sound" });
    R.seek = h("input", { type: "range", min: "0", max: "1000", value: "0", class: "ob-seek idle", "aria-label": "Position" });
    setRange(R.seek);
    R.seek.addEventListener("pointerdown", function () { R.seek._drag = true; });
    R.seek.addEventListener("change", function () {
      R.seek._drag = false;
      var it = playing[playing.length - 1];
      if (!it || !it.buf) return;
      var at = R.seek.value / 1000 * it.buf.duration;
      it.src.onended = null; try { it.src.stop(); } catch (e) { /* done */ }
      end(it); start(it.pad, at);
    });
    var speed = liveBtn("sounds");
    // Repeat and Overlap beside the speed, a pair as tall as it (soundsbuild.py)
    var repeat = btn("icon ob-tog", null, "repeat", function () {
      setRepeat(!S.repeat);
    }, { "aria-label": "Repeat", "aria-pressed": "false", title: "Repeat: the song playing starts again each time it ends, and so does each song you play after it, until you turn Repeat off" });
    R.repeat = repeat;
    var overlap = btn("ob-tog ob-ovl", "Overlap", "layers", function () {
      S.overlap = !S.overlap; overlap.setAttribute("aria-pressed", String(S.overlap));
    }, { "aria-label": "Overlap", "aria-pressed": "false", title: "Overlap: sounds play over each other instead of stopping the one playing. Looping sounds always keep playing under the others." });
    var vol = h("input", { type: "range", min: "0", max: "300", value: String(S.vol * 100), "aria-label": "Sounds for others" });
    var volPct = h("span", { class: "pct", text: Math.round(S.vol * 100) + "%" });
    setRange(vol);
    vol.addEventListener("input", function () { S.vol = vol.value / 100; volPct.textContent = vol.value + "%"; setRange(vol); regain(); });
    var hear = h("input", { type: "checkbox", checked: S.hear });
    hear.addEventListener("change", function () {
      S.hear = hear.checked; regain();
      if (!S.hear) toast("Hear it myself: off", "In the app your friends still hear your sounds, you just don't. Here nobody else is listening, so it goes quiet.");
    });
    R.now = h("div", { class: "now" }, [R.nowName, R.seek, h("div", { class: "ob-pair2" }, [speed, repeat, overlap])]);
    var player = h("div", { class: "ob-bar ob-player" }, [R.playBtn, stop, next, R.now, h("span", { class: "ob-sep ob-hide-s" }),
      h("span", { class: "ob-hide-s ob-vlbl", text: "Sounds for others", style: "white-space:nowrap" }), presetsBtn(vol, "Sounds for others", "ob-hide-s"), h("div", { class: "ob-hide-s", style: "width:90px;display:flex" }, [vol]), h("span", { class: "ob-hide-s" }, [volPct]),
      h("label", { class: "chk ob-hide-m" }, [hear, h("span", { text: "Hear it myself" })])]);

    var others = h("input", { type: "checkbox", checked: S.live });
    others.addEventListener("change", function () { setLive(others.checked); });
    R.othersChk = others;
    var mic = h("input", { type: "range", min: "0", max: "300", value: "100", "aria-label": "Mic volume" });
    var micPct = h("span", { class: "pct", text: "100%" });
    setRange(mic);
    mic.addEventListener("input", function () { micPct.textContent = mic.value + "%"; setRange(mic); });
    R.meter = h("i");
    var phones = h("input", { type: "range", min: "0", max: "300", value: String(S.phones * 100), "aria-label": "Headphones volume" });
    var phPct = h("span", { class: "pct", text: Math.round(S.phones * 100) + "%" });
    setRange(phones);
    phones.addEventListener("input", function () { S.phones = phones.value / 100; phPct.textContent = phones.value + "%"; setRange(phones); regain(); });
    var mbar = h("div", { class: "ob-bar ob-mic" }, [
      h("div", { class: "grp vol" }, [icon("mic", "s"), h("span", { class: "ob-hide-s lbl", text: "My mic" }), presetsBtn(mic, "My mic", "ob-hide-s ob-micp"), h("label", { class: "chk", title: "Others hear it" }, [others, h("span", { class: "ob-hide-m", text: "Others hear it" })]), h("i", { class: "ob-lvdot" }), mic, micPct]),
      h("span", { class: "ob-sep sep2" }),
      h("div", { class: "grp lv" }, [icon("live", "s"), h("span", { class: "lbl2 lbl", text: "What others hear" }), h("span", { class: "ob-meter" }, [R.meter]),
        btn("hear", "Hear mic output", "ear", function () { tryIt("Hearing your mic in your headphones, exactly what others hear"); }, { title: "Plays your mic into your headphones on top of the sounds, exactly what others hear.", "aria-label": "Hear mic output" })]),
      h("span", { class: "ob-sep sep2" }),
      h("div", { class: "grp vol hp" }, [icon("headphones", "s"), h("span", { class: "ob-hide-m lbl", text: "My headphones" }), presetsBtn(phones, "My headphones", "ob-hide-s ob-micp"), phones, phPct])
    ]);
    // the player card's top line (features/sounds/livedock.py FoldHeader): a chevron,
    // "Live controls" and what they change; a click opens them over the pads
    var chev = h("span", { class: "chev" }, [icon("fold", "s")]);
    var pill = h("button", { type: "button", class: "ob-lcpill", "aria-haspopup": "dialog", "aria-expanded": "false",
      title: "Speed, pitch and effects of the sounds playing now" }, [chev, icon("music", "s note"), h("b", { text: "Live controls" }), h("span", { class: "ob-lcsep" }), h("span", { class: "ob-lcsub", text: "All sounds" })]);
    pill.addEventListener("click", function () { openLive("sounds", pill); });
    R.lcpill = pill;
    new MutationObserver(function () { chev.replaceChildren(icon(pill.getAttribute("aria-expanded") === "true" ? "fold_open" : "fold", "s")); })
      .observe(pill, { attributes: true, attributeFilter: ["aria-expanded"] });
    // (ui/window/footpanel.py) one panel under both rows, a fine line between them; Live
    // controls stands over it, on the window itself
    R.player = player;
    return [pill, h("div", { class: "ob-deck" }, [player, mbar])];
  }
  function presetsBtn(range, name, cls) {
    var b = h("button", { type: "button", class: "ob-volp" + (cls ? " " + cls : ""), "aria-haspopup": "menu", "aria-label": name + ": volume presets",
      title: "Volume presets and an exact volume" }, [icon("chevd", "s")]);
    b.addEventListener("click", function () {
      menuAt(b, [["Quiet", 50], ["Normal", 100], ["Max", 300]].map(function (q) {
        return { t: q[0] + "  " + q[1] + "%", tick: +range.value === q[1], fn: function () { range.value = String(q[1]); range.dispatchEvent(new Event("input")); } };
      }));
    });
    return b;
  }
  function regain() { playing.forEach(function (it) { if (it.g) it.g.gain.value = gainNow() * 0.7 * (it.pad.vol === undefined ? 1 : it.pad.vol); }); }
  var toldLive = false;
  function setLive(on) {
    S.live = on;
    if (R.othersChk) R.othersChk.checked = on;
    R.live.classList.toggle("muted", !on);
    R.live.replaceChild(icon(on ? "live" : "live_off"), R.live.firstChild);
    R.live.querySelector(".t").textContent = on ? "On" : "Muted";
    R.live.title = on ? "Others hear your sounds and mic: click to mute both" : "Muted for others: click to send again";
    if (!toldLive) { toldLive = true; toast(on ? "Others hear you again" : "Muted for others", "In the app this cuts your sounds and mic from Discord or your game at once. The meter shows what they'd hear."); }
    tick();
  }

  // ------------------------------------------------------------------ Radio
  // The Radio tab (ui/radiopanel.py): the app's flat world map (ui/flatmap.py, the same
  // outlines) with a dot per station, and the list beside it. Made-up stations: nothing
  // streams here, clicking one shows what the app does and points to the download.
  var CITIES = [
    ["US", "United States", "New York", 40.7, -74, ["Pop", "Hip-hop", "News & Talk"]], ["US", "United States", "Los Angeles", 34.1, -118.2, ["Hip-hop", "Pop", "Chill"]],
    ["US", "United States", "Nashville", 36.2, -86.8, ["Country & Folk", "Rock"]], ["US", "United States", "Chicago", 41.9, -87.6, ["Jazz & Soul", "Dance"]],
    ["US", "United States", "Seattle", 47.6, -122.3, ["Rock", "Chill"]], ["US", "United States", "Miami", 25.8, -80.2, ["Latin", "Dance"]],
    ["US", "United States", "New Orleans", 30, -90.1, ["Jazz & Soul"]], ["US", "United States", "Denver", 39.7, -105, ["Chill", "Rock"]],
    ["CA", "Canada", "Toronto", 43.7, -79.4, ["Pop", "Classical"]], ["CA", "Canada", "Montréal", 45.5, -73.6, ["Jazz & Soul", "News & Talk"]],
    ["CA", "Canada", "Vancouver", 49.3, -123.1, ["Chill", "Rock"]], ["MX", "Mexico", "Mexico City", 19.4, -99.1, ["Latin", "Pop"]],
    ["JM", "Jamaica", "Kingston", 18, -76.8, ["Reggae"]], ["CU", "Cuba", "Havana", 23.1, -82.4, ["Latin", "Jazz & Soul"]],
    ["BR", "Brazil", "São Paulo", -23.6, -46.6, ["Dance", "Latin"]], ["BR", "Brazil", "Rio de Janeiro", -22.9, -43.2, ["Latin", "Chill"]],
    ["AR", "Argentina", "Buenos Aires", -34.6, -58.4, ["Latin", "Rock"]], ["CO", "Colombia", "Bogotá", 4.7, -74.1, ["Latin", "Pop"]],
    ["CL", "Chile", "Santiago", -33.4, -70.7, ["Rock", "News & Talk"]], ["PE", "Peru", "Lima", -12, -77, ["Latin"]],
    ["GB", "United Kingdom", "London", 51.5, -0.1, ["Pop", "Dance", "News & Talk"]], ["GB", "United Kingdom", "Manchester", 53.5, -2.2, ["Rock", "Dance"]],
    ["IE", "Ireland", "Dublin", 53.3, -6.3, ["Oldies", "Country & Folk"]], ["FR", "France", "Paris", 48.9, 2.4, ["Jazz & Soul", "Pop", "News & Talk"]],
    ["FR", "France", "Marseille", 43.3, 5.4, ["Hip-hop"]], ["ES", "Spain", "Madrid", 40.4, -3.7, ["Pop", "Latin"]],
    ["ES", "Spain", "Barcelona", 41.4, 2.2, ["Dance", "Chill"]], ["PT", "Portugal", "Lisbon", 38.7, -9.1, ["Country & Folk", "Chill"]],
    ["DE", "Germany", "Berlin", 52.5, 13.4, ["Dance", "Rock"]], ["DE", "Germany", "Munich", 48.1, 11.6, ["Rock", "Classical"]],
    ["NL", "Netherlands", "Amsterdam", 52.4, 4.9, ["Dance", "Pop"]], ["BE", "Belgium", "Brussels", 50.8, 4.4, ["News & Talk", "Pop"]],
    ["IT", "Italy", "Rome", 41.9, 12.5, ["Pop", "Oldies"]], ["IT", "Italy", "Milan", 45.5, 9.2, ["Jazz & Soul", "Dance"]],
    ["AT", "Austria", "Vienna", 48.2, 16.4, ["Classical"]], ["CH", "Switzerland", "Zürich", 47.4, 8.5, ["Chill", "Classical"]],
    ["SE", "Sweden", "Stockholm", 59.3, 18.1, ["Pop", "Dance"]], ["NO", "Norway", "Oslo", 59.9, 10.8, ["Rock"]],
    ["FI", "Finland", "Helsinki", 60.2, 24.9, ["Rock", "Classical"]], ["DK", "Denmark", "Copenhagen", 55.7, 12.6, ["Chill"]],
    ["PL", "Poland", "Warsaw", 52.2, 21, ["Pop", "Rock"]], ["CZ", "Czechia", "Prague", 50.1, 14.4, ["Classical", "Oldies"]],
    ["GR", "Greece", "Athens", 38, 23.7, ["Pop", "Country & Folk"]], ["TR", "Turkey", "Istanbul", 41, 29, ["Pop", "Country & Folk"]],
    ["UA", "Ukraine", "Kyiv", 50.5, 30.5, ["Pop", "News & Talk"]], ["RU", "Russia", "Moscow", 55.8, 37.6, ["Dance", "Rock"]],
    ["EG", "Egypt", "Cairo", 30, 31.2, ["Pop", "Country & Folk"]], ["MA", "Morocco", "Casablanca", 33.6, -7.6, ["Country & Folk"]],
    ["NG", "Nigeria", "Lagos", 6.5, 3.4, ["Hip-hop", "Dance"]], ["GH", "Ghana", "Accra", 5.6, -0.2, ["Hip-hop", "Reggae"]],
    ["KE", "Kenya", "Nairobi", -1.3, 36.8, ["Pop", "News & Talk"]], ["ZA", "South Africa", "Johannesburg", -26.2, 28, ["Dance", "Jazz & Soul"]],
    ["ZA", "South Africa", "Cape Town", -33.9, 18.4, ["Chill", "Rock"]], ["AE", "United Arab Emirates", "Dubai", 25.2, 55.3, ["Pop", "Chill"]],
    ["IN", "India", "Mumbai", 19.1, 72.9, ["Pop", "Dance"]], ["IN", "India", "Delhi", 28.6, 77.2, ["Pop", "News & Talk"]],
    ["TH", "Thailand", "Bangkok", 13.8, 100.5, ["Pop", "Chill"]], ["SG", "Singapore", "Singapore", 1.3, 103.8, ["Pop", "Jazz & Soul"]],
    ["ID", "Indonesia", "Jakarta", -6.2, 106.8, ["Pop", "Dance"]], ["PH", "Philippines", "Manila", 14.6, 121, ["Pop", "Oldies"]],
    ["VN", "Vietnam", "Hanoi", 21, 105.8, ["Pop"]], ["CN", "China", "Shanghai", 31.2, 121.5, ["Pop", "Classical"]],
    ["HK", "Hong Kong", "Hong Kong", 22.3, 114.2, ["Pop", "Jazz & Soul"]], ["TW", "Taiwan", "Taipei", 25, 121.6, ["Pop", "Chill"]],
    ["KR", "South Korea", "Seoul", 37.6, 127, ["Pop", "Hip-hop"]], ["JP", "Japan", "Tokyo", 35.7, 139.7, ["Pop", "Chill", "Rock"]],
    ["JP", "Japan", "Osaka", 34.7, 135.5, ["Jazz & Soul", "Dance"]], ["AU", "Australia", "Sydney", -33.9, 151.2, ["Rock", "Pop"]],
    ["AU", "Australia", "Melbourne", -37.8, 145, ["Dance", "Jazz & Soul"]], ["AU", "Australia", "Perth", -31.9, 115.9, ["Chill"]],
    ["NZ", "New Zealand", "Auckland", -36.8, 174.8, ["Reggae", "Rock"]], ["IS", "Iceland", "Reykjavík", 64.1, -21.9, ["Chill", "Rock"]]
  ];
  var KINDS = { "Pop": ["Hits", "Pop FM", "Top 40"], "Rock": ["Rock", "Classic Rock", "Alt Rock"], "Dance": ["Dance", "House Nation", "Club FM"],
    "Hip-hop": ["Hip-Hop", "Beats", "Rap Radio"], "Jazz & Soul": ["Jazz", "Soul Café", "Blue Note"], "Classical": ["Classical", "Symphony", "Opera"],
    "Chill": ["Lo-fi", "Chill", "Ambient"], "Oldies": ["Gold", "Oldies", "Retro"], "Country & Folk": ["Folk", "Country", "Roots"],
    "Latin": ["Latina", "Salsa", "Ritmo"], "Reggae": ["Reggae", "Roots Rock", "Dub"], "News & Talk": ["News", "Talk", "Info"] };
  var GENRES = ["Pop", "Rock", "Dance", "Hip-hop", "Jazz & Soul", "Classical", "Chill", "Oldies", "Country & Folk", "Latin", "Reggae", "News & Talk"];
  var STATIONS = [];
  CITIES.forEach(function (c, ci) {
    c[5].forEach(function (g, gi) {
      var k = KINDS[g][(ci + gi) % 3], city = c[2];
      STATIONS.push({ cc: c[0], country: c[1], city: city, lat: c[3] + (gi ? (gi % 2 ? 0.7 : -0.8) : 0), lon: c[4] + (gi ? (gi % 2 ? -0.9 : 1) : 0),
        genre: g, name: (ci + gi) % 2 ? city + " " + k : k + " " + city, kbps: [128, 320, 192, 128, 256][(ci * 3 + gi) % 5],
        tags: [g.toLowerCase().replace(" & ", ", "), city.toLowerCase()].join(", "), votes: (ci * 7919 + gi * 3571) % 9000 + (gi ? 0 : 2000) });
    });
  });
  STATIONS.sort(function (a, b) { return b.votes - a.votes; });
  // dot sizes, as the app works them out (flatmap._sizes): the most played tenth (with
  // enough plays) big on a log scale up to the most played, the rest all one small size
  var QUIET_R = 1.8, HOT_R = [3, 6], GLOW = 2.8, ROOM = 14, ROOM_GAP = 0.8;
  (function () {
    var floor = STATIONS[Math.floor(STATIONS.length * 0.1)].votes, top = STATIONS[0].votes;
    var lo = Math.log1p(floor), hi = Math.log1p(Math.max(floor, top));
    STATIONS.forEach(function (st) {
      st.hot = st.votes > floor;
      var q = Math.min(1, Math.max(0, (Math.log1p(st.votes) - lo) / Math.max(1e-9, hi - lo)));
      st.r = st.hot ? HOT_R[0] + (HOT_R[1] - HOT_R[0]) * Math.sqrt(q) : QUIET_R;
    });
  })();
  var radio = { list: "popular", genre: "All", q: "", country: "", quality: "", order: "", on: null, playing: false, stars: {}, recent: [],
                view: null, toldPlay: false };

  function hex2rgb(c) {
    c = String(c).trim();
    var m = /^#([0-9a-f]{3,8})$/i.exec(c);
    if (m) {
      var x = m[1].length < 6 ? m[1].replace(/./g, "$&$&") : m[1];
      return [parseInt(x.slice(0, 2), 16), parseInt(x.slice(2, 4), 16), parseInt(x.slice(4, 6), 16)];
    }
    m = /rgba?\(([^)]+)\)/.exec(c);
    return m ? m[1].split(",").slice(0, 3).map(Number) : [128, 128, 128];
  }
  function mix(a, b, t, alpha) {
    var x = hex2rgb(a), y = hex2rgb(b);
    return "rgba(" + [0, 1, 2].map(function (i) { return Math.round(x[i] + (y[i] - x[i]) * t); }).join(",") + "," + (alpha === undefined ? 1 : alpha) + ")";
  }
  function themeVar(n) { return root.style.getPropertyValue("--" + n) || "#888"; }

  // The flat map: drag (mouse or finger) moves it round the world, pinch or + / − zoom,
  // a dot is a station. Drawn on a canvas only when something changes.
  var LAT_TOP = 84, LAT_BOTTOM = -58;
  var landPath = null;
  function worldMap(onPick) {
    var box = h("div", { class: "ob-map", role: "application", "aria-label": "World map of radio stations: drag to move, + and − to zoom" });
    var cv = h("canvas", { "aria-hidden": "true" });
    var tip = h("div", { class: "ob-maptip", hidden: true });
    var V = radio.view || (radio.view = { cx: 12, cy: 22, zoom: 1 });
    var W = 0, H = 0, dpr = 1, want = 0, shown = [], hover = null, fly = 0;
    if (!landPath && D.map) landPath = new Path2D(D.map.d);
    function scale() { return Math.max(W / 360, H / (LAT_TOP - LAT_BOTTOM)) * V.zoom; }
    function clamp() {
      V.zoom = Math.min(40, Math.max(1, V.zoom));
      var s = scale(), half = H / s / 2;
      V.cx = ((V.cx + 180) % 360 + 360) % 360 - 180;
      var lo = LAT_BOTTOM + half, hi = LAT_TOP - half;
      V.cy = lo <= hi ? Math.min(hi, Math.max(lo, V.cy)) : (LAT_TOP + LAT_BOTTOM) / 2;
    }
    function at(st) {   // a dot's spot: its copy of the world nearest the middle
      var s = scale();
      return [W / 2 + ((st.lon - V.cx + 540) % 360 - 180) * s, H / 2 - (st.lat - V.cy) * s];
    }
    // each dot's place on screen: from the most played down, the first free spot on a
    // sunflower spiral round its own (up to ROOM px away), so none covers another
    function place() {
      var grow = Math.min(2, 1 + Math.log2(V.zoom) * 0.25), room = ROOM * grow, done = [];
      var step = 2 * QUIET_R * grow + ROOM_GAP;
      shown.slice().sort(function (a, b) { return b.votes - a.votes; }).forEach(function (st) {
        var o = at(st), r = st.r * grow, best = o;
        for (var j = 0, d = 0; d <= room; j++, d = step * Math.sqrt(j)) {
          var a = j * Math.PI * (3 - Math.sqrt(5)), x = o[0] + d * Math.cos(a), y = o[1] + d * Math.sin(a);
          if (done.every(function (q) { var lim = r + q.r * grow + ROOM_GAP; return (x - q._p[0]) * (x - q._p[0]) + (y - q._p[1]) * (y - q._p[1]) >= lim * lim; })) { best = [x, y]; break; }
        }
        st._p = best;
        done.push(st);
      });
    }
    function draw() {
      want = 0;
      if (!W || !H) return;
      clamp();
      var c = cv.getContext("2d"), s = scale(), bg = themeVar("bg"), text = themeVar("text"), accent = themeVar("accent");
      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.fillStyle = mix(bg, accent, 0.06);
      c.fillRect(0, 0, W, H);
      if (landPath) {
        c.fillStyle = mix(bg, text, 0.14);
        c.strokeStyle = mix(bg, text, 0.3);
        c.lineWidth = 0.8 / (s / 10);
        c.lineJoin = "round";
        [-360, 0, 360].forEach(function (k) {
          var left = W / 2 + (k - 180 - V.cx) * s;
          if (left > W || left + 360 * s < 0) return;
          c.setTransform(dpr * s / 10, 0, 0, dpr * s / 10, dpr * (W / 2 + (k - V.cx) * s), dpr * (H / 2 + V.cy * s));
          c.fill(landPath, "evenodd");
          c.stroke(landPath);
        });
        c.setTransform(dpr, 0, 0, dpr, 0, 0);
      }
      // the stations, like the app: the most played tenth big and glowing (bigger the
      // more they're played), the rest small plain dots; crowded dots move apart
      var grow = Math.min(2, 1 + Math.log2(V.zoom) * 0.25);
      place();
      var vis = shown.filter(function (st) { var p = st._p; return p[0] > -24 && p[0] < W + 24 && p[1] > -24 && p[1] < H + 24; });
      var hotC = mix(accent, themeVar("text_hi"), 0.3);
      vis.forEach(function (st) {
        if (!st.hot) return;
        var g = st.r * grow * GLOW, rg = c.createRadialGradient(st._p[0], st._p[1], 0, st._p[0], st._p[1], g);
        rg.addColorStop(0, rgba(accent, 0.95)); rg.addColorStop(0.3, rgba(accent, 0.6));
        rg.addColorStop(0.6, rgba(accent, 0.2)); rg.addColorStop(1, rgba(accent, 0));
        c.fillStyle = rg;
        c.beginPath(); c.arc(st._p[0], st._p[1], g, 0, 7); c.fill();
      });
      [false, true].forEach(function (lit) {
        c.fillStyle = lit ? hotC : rgba(accent, 0.8);
        vis.forEach(function (st) {
          if (!!st.hot !== lit) return;
          c.beginPath();
          c.arc(st._p[0], st._p[1], st.r * grow * (st === hover ? 1.4 : 1), 0, 7);
          c.fill();
        });
      });
      if (radio.on && shown.indexOf(radio.on) >= 0) {
        var q = radio.on._p || at(radio.on);
        c.beginPath(); c.arc(q[0], q[1], 5.5 * grow, 0, 7); c.fillStyle = accent; c.fill();
        c.beginPath(); c.arc(q[0], q[1], 9.5 * grow, 0, 7); c.strokeStyle = mix(accent, "#ffffff", 0.3); c.lineWidth = 2; c.stroke();
      }
      // the country names last, haloed in the land's colour, where they fit
      var fs = Math.min(2.2, Math.max(1, 1 + 0.4 * Math.log2(Math.max(V.zoom, 1) / 1.5))) * 10.5;
      c.font = "600 " + fs.toFixed(1) + "px " + getComputedStyle(root).fontFamily;
      c.textAlign = "center"; c.textBaseline = "middle";
      c.lineJoin = "round"; c.lineWidth = 3;
      c.strokeStyle = mix(bg, text, 0.14); c.fillStyle = themeVar("text_hi");
      var taken = [];
      (D.map ? D.map.labels : []).slice().sort(function (a, b) { return b[3] - a[3]; }).forEach(function (l) {
        var x = W / 2 + ((l[1] - V.cx + 540) % 360 - 180) * s, y = H / 2 - (l[2] - V.cy) * s;
        if (x < -80 || x > W + 80 || y < -20 || y > H + 20) return;
        var w = c.measureText(l[0]).width;
        if (w > Math.max(l[3] * s * 1.25, 18)) return;
        var b = [x - w / 2 - 3, y - fs / 2 - 2, x + w / 2 + 3, y + fs / 2 + 2];
        if (taken.some(function (t) { return b[0] < t[2] && b[2] > t[0] && b[1] < t[3] && b[3] > t[1]; })) return;
        taken.push(b);
        c.strokeText(l[0], x, y);
        c.fillText(l[0], x, y);
      });
    }
    function redraw() { if (!want) want = requestAnimationFrame(draw); }
    function size() {
      var r = box.getBoundingClientRect();
      dpr = Math.min(2, window.devicePixelRatio || 1);
      W = Math.max(1, Math.round(r.width)); H = Math.max(1, Math.round(r.height));
      cv.width = W * dpr; cv.height = H * dpr;
      draw();
    }
    function nearest(x, y) {
      var best = null, bd = 12 * 12;
      shown.forEach(function (st) {
        var p = st._p || at(st), d = (p[0] - x) * (p[0] - x) + (p[1] - y) * (p[1] - y);
        if (d < bd) { bd = d; best = st; }
      });
      return best;
    }
    function zoomAt(f, x, y) {
      var s0 = scale();
      if (x === undefined) { x = W / 2; y = H / 2; }
      var lon = V.cx + (x - W / 2) / s0, lat = V.cy - (y - H / 2) / s0;
      V.zoom *= f; clamp();
      var s1 = scale();
      V.cx = lon - (x - W / 2) / s1; V.cy = lat + (y - H / 2) / s1;
      redraw();
    }
    function flyTo(st) {
      cancelAnimationFrame(fly);
      var a = { cx: V.cx, cy: V.cy, zoom: V.zoom }, z = Math.max(V.zoom, 3), t0 = performance.now();
      var dx = ((st.lon - a.cx + 540) % 360) - 180;
      (function step(now) {
        var t = Math.min(1, (now - t0) / 550), e = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
        V.cx = a.cx + dx * e; V.cy = a.cy + (st.lat - a.cy) * e; V.zoom = a.zoom + (z - a.zoom) * e;
        draw();
        if (t < 1) fly = requestAnimationFrame(step);
      })(t0);
    }
    // pointers: one drags, two pinch; a tap without moving picks the dot under it
    var pts = {}, moved = false, pinch = 0;
    function local(e) { var r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
    cv.addEventListener("pointerdown", function (e) {
      cv.setPointerCapture(e.pointerId);
      pts[e.pointerId] = local(e);
      moved = false; pinch = 0;
      cancelAnimationFrame(fly);
      box.classList.add("drag");
    });
    cv.addEventListener("pointermove", function (e) {
      var p = local(e), ids = Object.keys(pts);
      if (!pts[e.pointerId]) {      // hovering: the dot under the mouse, and its name
        var st = nearest(p[0], p[1]);
        if (st !== hover) { hover = st; redraw(); }
        cv.style.cursor = st ? "pointer" : "";
        if (st) {
          tip.hidden = false;
          tip.replaceChildren(h("b", { text: st.name }), h("span", { text: st.city + ", " + st.country + " · " + st.genre }));
          tip.style.left = Math.min(p[0] + 12, W - tip.offsetWidth - 6) + "px";
          tip.style.top = Math.max(6, p[1] - tip.offsetHeight - 10) + "px";
        } else tip.hidden = true;
        return;
      }
      tip.hidden = true;
      var o = pts[e.pointerId];
      if (ids.length >= 2) {
        var other = pts[ids[0] === String(e.pointerId) ? ids[1] : ids[0]];
        var d0 = Math.hypot(o[0] - other[0], o[1] - other[1]), d1 = Math.hypot(p[0] - other[0], p[1] - other[1]);
        if (d0 > 4) zoomAt(d1 / d0, (p[0] + other[0]) / 2, (p[1] + other[1]) / 2);
        pinch = 1; moved = true;
      } else {
        if (Math.abs(p[0] - o[0]) + Math.abs(p[1] - o[1]) > 1) moved = moved || Math.hypot(p[0] - o[0], p[1] - o[1]) > 4;
        var s = scale();
        V.cx -= (p[0] - o[0]) / s; V.cy += (p[1] - o[1]) / s;
        redraw();
      }
      pts[e.pointerId] = p;
    });
    function up(e) {
      if (!pts[e.pointerId]) return;
      var p = local(e);
      delete pts[e.pointerId];
      if (!Object.keys(pts).length) box.classList.remove("drag");
      if (!moved && !pinch && e.type === "pointerup") {
        var st = nearest(p[0], p[1]);
        if (st) { did("radio-dot"); onPick(st); }
      }
    }
    cv.addEventListener("pointerup", up);
    cv.addEventListener("pointercancel", up);
    cv.addEventListener("pointerleave", function () { if (hover) { hover = null; redraw(); } tip.hidden = true; });
    cv.addEventListener("dblclick", function (e) { var p = local(e); zoomAt(2, p[0], p[1]); });
    // the wheel zooms only with Ctrl: on the page it scrolls the page
    cv.addEventListener("wheel", function (e) {
      if (!e.ctrlKey) return;
      e.preventDefault();
      var p = local(e);
      zoomAt(e.deltaY < 0 ? 1.25 : 0.8, p[0], p[1]);
    }, { passive: false });
    var zin = h("button", { type: "button", class: "mapbtn", "aria-label": "Zoom in", title: "Zoom in", text: "+", onclick: function () { zoomAt(1.6); } });
    var zout = h("button", { type: "button", class: "mapbtn", "aria-label": "Zoom out", title: "Zoom out", text: "−", onclick: function () { zoomAt(1 / 1.6); } });
    box.append(cv, tip, h("div", { class: "zoom" }, [zin, zout]));
    if ("ResizeObserver" in window) new ResizeObserver(size).observe(box);
    else setTimeout(size, 0);
    return { el: box, redraw: redraw, flyTo: flyTo, setShown: function (list) { shown = list; redraw(); } };
  }

  function ccColour(cc) {
    var n = (cc.charCodeAt(0) * 31 + cc.charCodeAt(1) * 7) % 360;
    return "hsl(" + n + ",38%,42%)";
  }
  function radioPage() {
    var map, list = h("div", { class: "ob-list ob-scroll" }), count = h("div", { class: "cnt" });
    function matches(s) {
      var q = radio.q.trim().toLowerCase();
      if (radio.list === "favs" && !radio.stars[s.name]) return false;
      if (radio.list === "recent" && radio.recent.indexOf(s) < 0) return false;
      if (radio.genre !== "All" && s.genre !== radio.genre) return false;
      if (radio.country && s.country !== radio.country) return false;
      if (radio.quality && s.kbps < +radio.quality) return false;
      return !q || (s.name + " " + s.city + " " + s.country + " " + s.tags).toLowerCase().indexOf(q) >= 0;
    }
    function rows() {
      var r = STATIONS.filter(matches);
      if (radio.list === "recent") r.sort(function (a, b) { return radio.recent.indexOf(a) - radio.recent.indexOf(b); });
      if (radio.order === "az") r.sort(function (a, b) { return a.name.localeCompare(b.name); });
      if (radio.order === "kbps") r.sort(function (a, b) { return b.kbps - a.kbps; });
      if (+radio.order) {   // (made-up stations have no listeners or votes: a steady made-up order for each)
        var score = function (st) { return (st.name + radio.order).split("").reduce(function (n, c) { return (n * 31 + c.charCodeAt(0)) % 9973; }, 7); };
        r.sort(function (a, b) { return score(b) - score(a); });
      }
      return r;
    }
    function draw() {
      var r = rows();
      list.replaceChildren();
      r.forEach(function (s) {
        var row = h("button", { type: "button", class: "ob-st" + (radio.on === s ? " on" : ""), title: s.name + "\n" + s.city + ", " + s.country, onclick: function () { pick(s, false); } },
          [h("span", { class: "fl", style: "--cc:" + ccColour(s.cc), text: s.cc }),
           h("span", { class: "tx" }, [h("b", { text: s.name }), h("small", { text: s.country + " · " + s.tags })]),
           h("span", { class: "kbps" + (s.kbps >= 320 ? " hi" : ""), text: s.kbps + "k" })]);
        list.appendChild(row);
      });
      if (!r.length) list.appendChild(h("div", { class: "ob-none", text: radio.list === "favs" ? "Star a station (the star by Play) to keep it here." :
        radio.list === "recent" ? "Stations you play show up here." : "No stations match. Try other words." }));
      count.textContent = r.length + (r.length === 1 ? " station" : " stations");
      if (map) map.setShown(r);
    }
    function pick(s, fromMap) {
      radio.on = s; radio.playing = true;
      radio.recent = [s].concat(radio.recent.filter(function (x) { return x !== s; })).slice(0, 12);
      if (!fromMap) map.flyTo(s); else map.redraw();
      draw(); bar();
      var row = list.querySelector(".ob-st.on");
      if (row) row.scrollIntoView({ block: "nearest" });
      if (!radio.toldPlay) { radio.toldPlay = true; tryIt("Live radio from 30,000 stations round the world"); }
    }
    map = worldMap(function (s) { pick(s, true); });
    R.repaint = map.redraw;

    // the list's own controls: Popular / Favorites / Recent, the genres, the filters
    var seg = h("div", { class: "ob-seg" });
    seg._i = { popular: 0, favs: 1, recent: 2 };
    [["popular", "Popular", null], ["favs", "Favorites", "star"], ["recent", "Recent", null]].forEach(function (t) {
      seg.appendChild(btn("", t[1], t[2], function () {
        radio.list = t[0];
        Array.prototype.forEach.call(seg.children, function (b, i) { b.setAttribute("aria-pressed", i === seg._i[t[0]] ? "true" : "false"); });
        draw();
      }, { "aria-pressed": radio.list === t[0] ? "true" : "false" }));
    });
    var chips = h("div", { class: "chips" });
    ["All"].concat(GENRES).forEach(function (g) {
      chips.appendChild(h("button", { type: "button", class: "chip", "data-g": g, "aria-pressed": radio.genre === g ? "true" : "false", text: g, onclick: function () {
        radio.genre = g; Array.prototype.forEach.call(chips.children, function (c) { c.setAttribute("aria-pressed", c.dataset.g === g ? "true" : "false"); }); draw();
      } }));
    });
    function sel(label, opts, cur, fn) {
      var s = h("select", { "aria-label": label, onchange: function () { fn(s.value); draw(); } });
      opts.forEach(function (o) { s.appendChild(h("option", { value: o[0], text: o[1], selected: o[0] === cur })); });
      return h("span", { class: "sel" }, [s]);
    }
    var countries = STATIONS.map(function (s) { return s.country; }).filter(function (c, i, a) { return a.indexOf(c) === i; }).sort();
    var filters = h("div", { class: "filters" }, [
      sel("Country", [["", "All countries"]].concat(countries.map(function (c) { return [c, c]; })), radio.country, function (v) { radio.country = v; }),
      sel("Quality", [["", "Any quality"], ["128", "128 kbps +"], ["192", "192 kbps +"], ["256", "256 kbps +"]], radio.quality, function (v) { radio.quality = v; }),
      sel("Order", [["", "Default order"], ["1", "Most listened"], ["2", "Trending"], ["3", "Most voted"], ["az", "Name A–Z"], ["kbps", "Best quality"]], radio.order, function (v) { radio.order = v; })]);
    var find = h("input", { type: "search", placeholder: "Search radio stations, genres, countries or cities…  (or click a dot on the map)", "aria-label": "Search stations", value: radio.q });
    find.addEventListener("input", function () { radio.q = find.value; draw(); });

    // the radio's own player bar
    var playB = btn("", "Play", "play", function () {
      if (!radio.on) return pick(rows()[0] || STATIONS[0], false);
      radio.playing = !radio.playing; bar();
      if (radio.playing) tryIt("Live radio from 30,000 stations round the world");
    });
    var shuffle = btn("icon", null, "shuffle", function () { var r = rows(); if (r.length) pick(r[Math.floor(Math.random() * r.length)], false); },
      { "aria-label": "A random station", title: "A random station" });
    var star = btn("icon", null, "star", function () {
      if (!radio.on) return toast("Pick a station first", "Then star it to keep it under Favorites.");
      radio.stars[radio.on.name] = !radio.stars[radio.on.name]; bar(); draw();
    }, { "aria-label": "Favorite", title: "Add to Favorites" });
    var now = h("div", { class: "rnow" });
    var vol = h("input", { type: "range", min: "0", max: "300", value: "100", "aria-label": "Radio volume" });
    var volPct = h("span", { class: "pct", text: "100%" });
    setRange(vol);
    vol.addEventListener("input", function () { volPct.textContent = vol.value + "%"; setRange(vol); });
    var hear = h("input", { type: "checkbox", checked: true });
    function bar() {
      playB.replaceChildren(icon(radio.playing ? "pause" : "play", "s"), h("span", { class: "t", text: radio.playing ? "Pause" : "Play" }));
      star.replaceChildren(icon(radio.on && radio.stars[radio.on.name] ? "star_filled" : "star", "s"));
      star.classList.toggle("lit", !!(radio.on && radio.stars[radio.on.name]));
      now.replaceChildren();
      if (!radio.on) now.appendChild(h("span", { class: "hint", text: "Nothing playing: click a station" }));
      else now.append(h("span", { class: "eq" + (radio.playing ? " on" : "") }, [h("i"), h("i"), h("i"), h("i")]),
        h("span", { class: "tx" }, [h("b", { text: radio.on.name }), h("small", { text: radio.on.city + ", " + radio.on.country + " · " + radio.on.kbps + "k" })]));
    }
    bar();
    draw();
    return h("div", { class: "ob-page" }, [
      h("div", { class: "ob-bar" }, [h("label", { class: "field", style: "flex:1" }, [icon("search", "s"), find]),
        btn("icon", null, "reload", function () { draw(); }, { "aria-label": "Load the stations again", title: "Load the stations again" })]),
      h("div", { class: "ob-radio" }, [map.el, h("div", { class: "ob-stations" }, [seg, chips, filters, count, list])]),
      h("div", { class: "ob-bar ob-rplayer" }, [playB, shuffle, star, btn("ob-hide-s", "Send to others", "live", function () { tryIt("Playing the radio into your call"); }),
        now, recBtn("ob-hide-s", function () { tryIt("Recording the radio into a pad"); }), liveBtn("radio"),
        h("span", { class: "ob-hide-m rvol" }, [icon("volume", "s"), vol, volPct]),
        h("label", { class: "chk ob-hide-m" }, [hear, h("span", { text: "Hear it myself" })])])
    ]);
  }

  // ------------------------------------------------------------------ Apps
  var APPS = [
    { grp: "Browsers", name: "Chrome", sub: "Lo-fi beats to relax to - YouTube · playing on Headphones", lvl: 0.8, vol: 100 },
    { grp: "Music & media", name: "Spotify", sub: "Spotify Premium · playing on Headphones", lvl: 0.85, vol: 100 },
    { grp: "Music & media", name: "VLC", sub: "movie-night.mkv · quiet", lvl: 0, vol: 100 },
    { grp: "Games", name: "Your game", sub: "Game audio · playing on Headphones", lvl: 0.6, vol: 80 }
  ];
  var appsAnim = 0;
  function appsPage() {
    var body = h("div", { class: "ob-page ob-scroll" });
    var bars = [];
    var grps = {};
    APPS.forEach(function (a) { (grps[a.grp] = grps[a.grp] || []).push(a); });
    var asize = h("input", { type: "range", min: "260", max: "460", value: String(S.appW || 340), "aria-label": "Card size" });
    setRange(asize);
    asize.addEventListener("input", function () { S.appW = +asize.value; setRange(asize); body.style.setProperty("--appw", S.appW + "px"); });
    if (S.appW) body.style.setProperty("--appw", S.appW + "px");
    body.classList.toggle("listed", !!S.appsList);
    body.appendChild(h("div", { class: "ob-apps-top" }, [liveBtn("apps"),
      btn("small", "Category", "plus", function () { tryIt("Sorting apps into your own categories"); }),
      // Card size and the view beside Category, as the app's Apps tab has them (not pushed to the right)
      h("span", { class: "hint ob-hide-m", style: "white-space:nowrap;color:var(--text);margin-left:8px", text: "Card size" }), h("div", { class: "ob-hide-m", style: "width:100px;display:flex" }, [asize]),
      viewToggle(function () { return !!S.appsList; }, function (l) { S.appsList = l; body.classList.toggle("listed", l); }), h("span", { style: "flex:1" })]));
    Object.keys(grps).forEach(function (g) {
      body.appendChild(h("div", { class: "ob-sect", text: g }));
      var grid = h("div", { class: "ob-appgrid" });
      grps[g].forEach(function (a) {
        var lvl = h("i"); bars.push([lvl, a]);
        var vol = h("input", { type: "range", min: "0", max: "300", value: String(a.vol), "aria-label": a.name + " volume" });
        var pct = h("span", { class: "pct", text: a.vol + "%" });
        setRange(vol);
        vol.addEventListener("input", function () { a.vol = +vol.value; pct.textContent = a.vol + "%"; setRange(vol); });
        var card = h("div", { class: "ob-app" }, [
          h("div", { class: "atop" }, [icon("apps"), h("div", { class: "tx" }, [h("b", { text: a.name }), h("small", { text: a.sub })]),
            btn("icon ob-x", null, "close", function () { card.remove(); }, { "aria-label": "Hide " + a.name, title: "Hide " + a.name })]),
          h("div", { class: "lvl" }, [lvl]),
          h("div", { class: "row" }, [btn("", "Send", "live", function () { tryIt("Sending " + a.name + "'s sound to your friends"); }),
            btn("rec", "Record", null, function () { tryIt("Recording " + a.name + " into a pad"); }, { html: null }),
            btn("flat icon", null, "eye", function () { tryIt("Watching " + a.name + " for a picture"); }, { "aria-label": "Watch it" }),
            btn("flat icon", null, "scissors", function () { tryIt("Cutting a clip of " + a.name + "'s last 30 seconds"); }, { "aria-label": "Save a clip", title: "Save a clip" })]),
          h("div", { class: "row" }, [vol, pct])
        ]);
        card.querySelector(".rec").insertBefore(h("span", { class: "dotr" }), card.querySelector(".rec").firstChild);
        grid.appendChild(card);
      });
      body.appendChild(grid);
    });
    cancelAnimationFrame(appsAnim);
    (function loop(t) {           // the level bars wobble like a real app playing
      if (!body.isConnected && t) return;
      bars.forEach(function (b, i) {
        var v = b[1].lvl ? b[1].lvl * (b[1].vol / 100) * (0.75 + 0.25 * Math.sin((t || 0) / (170 + i * 37) + i)) : 0;
        b[0].style.transform = "scaleX(" + v.toFixed(3) + ")";
      });
      appsAnim = requestAnimationFrame(loop);
    })(0);
    return body;
  }

  // ------------------------------------------------------------------ Autoplay
  // The app's Autoplay tab (features/autoplay): presets, cards that open in place with
  // Sounds, Schedule and Rules, and a runner that plays the demo's own pads on time.
  // What needs Windows (a full-screen app, your mic, talking) points to the download.
  var AP_PRESETS = [["silence", "ear", "Break the silence", "Play a sound after a random pause."], ["all", "shuffle", "Shuffle everything", "Play your whole board without repeats."],
    ["times", "clock", "At set times", "Choose times and days of the week."], ["event", "star", "On an event", "React to a full-screen app, your mic or a sound."]];
  var AP_WHEN = [["random", "shuffle", "Random pause"], ["same", "repeat", "Fixed pause"], ["times", "clock", "At set times"], ["nonstop", "play", "Non-stop"], ["event", "star", "On an event"]];
  var AP_EVENTS = [["game", "gamepad", "A full-screen app opens"], ["mic", "mic", "I turn on my mic in Onion Board"], ["talk", "speech", "I stop talking"], ["play", "play", "I play a sound"]];
  var AP_ORDER = [["shuffle", "shuffle", "Shuffle", "Play each sound once before repeating."], ["random", "repeat", "Random", "Allow repeats."], ["order", "list", "In order", "Follow board order."]];
  var AP_BUSY = [["wait", "pause", "Wait", "Play when it ends."], ["skip", "next", "Skip", "Miss this turn."], ["over", "layers", "Play over it", "Play both together."]];
  // key: icon, words, what it starts with, the box's top and unit (or what the app does that a page can't)
  var AP_RULES = { count: ["stop", "Sound limit", 20, 999, ""], time: ["clock", "Time limit", 60, 999, " min"], hours: ["history", "Active hours", ["18:00", "23:00"]],
    game: ["gamepad", "Only with a full-screen app", null, "Playing only while a game is full screen"], talking: ["mic", "Pause while I talk", null, "Pausing while you talk"],
    quiet: ["volume_off", "Only after quiet for", 5, 999, " min"], ears: ["headphones", "Headphones only", null, "Playing only in your headphones"], volume: ["volume", "Volume", 80, 200, "%"] };
  var AP_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  var auto = { items: [], open: null, choosing: false, timer: 0, own: false, quiet: 0 };
  function apNamed(key, m) { return m.filter(function (x) { return x[0] === key; })[0]; }
  function apPool(a) {
    return PADS.filter(function (p) { return a.everything || a.ids.indexOf(p.id) >= 0 || a.picks.some(function (c) { return p.tabs.indexOf(c) >= 0; }); });
  }
  function apSingles(a) { return PADS.filter(function (p) { return a.ids.indexOf(p.id) >= 0; }); }
  function apPace(a) {
    if (a.when === "random") return "Every " + a.lo + "–" + a.hi + " min";
    if (a.when === "same") return "Every " + a.gap + " min";
    if (a.when === "event") return apNamed(a.event, AP_EVENTS)[2];
    if (a.when === "nonstop") return "Non-stop";
    var d = a.days.slice().sort().join("");
    return (d === "0123456" ? "Every day" : d === "01234" ? "Weekdays" : d === "56" ? "Weekends" : a.days.slice().sort().map(function (i) { return AP_DAYS[i]; }).join(", ") || "Pick a day.") +
      " · " + (a.times.slice().sort().join(", ") || "Add a time.");
  }
  function apSaid(a) {
    var names = a.picks.concat(apSingles(a).map(function (p) { return p.name; }));
    var said = [a.everything ? "All sounds" : names.length ? names.slice(0, 3).join(", ") + (names.length > 3 ? " +" + (names.length - 3) : "") : "No selection", apPace(a)];
    if (apPool(a).length !== 1) said.push(apNamed(a.order, AP_ORDER)[2]);
    return said.join("  ·  ");
  }
  function apFmt(s) {
    s = Math.max(0, Math.ceil(s));
    var hr = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), two = function (n) { return (n < 10 ? "0" : "") + n; };
    return hr ? hr + ":" + two(m) + ":" + two(s % 60) : m + ":" + two(s % 60);
  }
  function apState(a) {
    if (a.now) return "Playing";
    if (a.held === "hours") return "Waiting until " + a.rules.hours[0];
    if (a.held === "quiet") return "Waiting for quiet";
    if (a.held || a.when === "nonstop") return "Waiting";
    return a.when === "event" ? "Listening" : "Next in " + apFmt((a.at - Date.now()) / 1000);
  }
  function apTimed(a) { return a.when !== "event" && a.when !== "nonstop"; }
  function apRunning() { return auto.items.filter(function (a) { return a.running; }); }
  function apNextTime(a) {        // its next set time, in the days picked
    var best = 0, now = new Date();
    for (var d = 0; d < 8; d++) a.times.forEach(function (t) {
      var at = new Date(now.getFullYear(), now.getMonth(), now.getDate() + d, +t.slice(0, 2), +t.slice(3));
      if (at > now && a.days.indexOf((at.getDay() + 6) % 7) >= 0 && (!best || +at < best)) best = +at;
    });
    return best;
  }
  function apArm(a) {             // when it plays next
    a.due = a.when === "nonstop"; a.held = "";
    a.from = Date.now();
    a.at = a.when === "times" ? apNextTime(a) : a.from + 60000 * (a.when === "same" ? a.gap : a.lo + Math.random() * (a.hi - a.lo));
  }
  function apWrong(a) {
    if (!a.everything && !a.picks.length && !a.ids.length) return "Pick a category or sound.";
    if (!apPool(a).length) return "No sounds in this selection.";
    if (a.when === "times" && !a.times.length) return "Add a time.";
    if (a.when === "times" && !a.days.length) return "Pick a day.";
    return "";
  }
  function apStart(a) {
    a.running = true; a.played = 0; a.began = Date.now(); a.left = []; a.last = null; a.now = null;
    apArm(a);
    did("autoplay");
    if (!auto.timer) auto.timer = setInterval(apTick, 250);
    apTick();
  }
  function apStop(a) {
    var it = a.now;
    a.running = false; a.now = null; a.held = "";
    if (it && playing.indexOf(it) >= 0) {
      if (it.src) { it.src.onended = null; try { it.src.stop(); } catch (e) { /* done */ } }
      end(it);
    }
    apShow();
  }
  function apPlay(a) {
    var pool = apPool(a), p;
    if (!pool.length) { apStop(a); return toast("“" + a.name + "” stopped", "No sounds available."); }
    if (a.order === "random") p = pool[Math.floor(Math.random() * pool.length)];
    else if (a.order === "order") p = pool[(pool.indexOf(a.last) + 1) % pool.length];
    else {
      a.left = a.left.filter(function (x) { return pool.indexOf(x) >= 0; });
      if (!a.left.length) a.left = pool.filter(function (x) { return x !== a.last || pool.length === 1; });
      p = a.left.splice(Math.floor(Math.random() * a.left.length), 1)[0];
    }
    var was = S.overlap, n = playing.length;
    auto.own = true; S.overlap = true;   // (its own rule says what happens to a sound playing)
    start(p);
    auto.own = false; S.overlap = was;
    a.last = p; a.due = false; a.held = "";
    if (playing.length === n) return apArm(a);   // no sound in this browser
    a.now = playing[playing.length - 1];
    if (a.rules.volume && a.now.g) a.now.g.gain.value *= a.rules.volume / 100;
    a.played++;
  }
  function apInHours(r) {
    var d = new Date(), t = ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
    return r[0] <= r[1] ? t >= r[0] && t < r[1] : t >= r[0] || t < r[1];
  }
  function apTick() {
    if (playing.length) auto.quiet = Date.now();
    apRunning().forEach(function (a) {
      if (a.now) {
        if (playing.indexOf(a.now) >= 0) return;
        a.now = null;
        if (a.rules.count && a.played >= a.rules.count) return apStop(a);
        apArm(a);
      }
      if (a.rules.time && Date.now() - a.began > a.rules.time * 60000) return apStop(a);
      if (apTimed(a) && Date.now() >= a.at) a.due = true;
      if (!a.due) return;
      if (a.rules.hours && !apInHours(a.rules.hours)) { a.held = "hours"; return; }
      if (a.rules.quiet && Date.now() - auto.quiet < a.rules.quiet * 60000) { a.held = "quiet"; return; }
      if (playing.length && a.busy === "wait") { a.held = "sound"; return; }
      if (playing.length && a.busy === "skip") return a.when === "nonstop" ? void (a.held = "sound") : apArm(a);
      apPlay(a);
    });
    if (!apRunning().length) { clearInterval(auto.timer); auto.timer = 0; }
    apShow();
  }
  function apHeard() {            // you played a sound yourself
    apRunning().forEach(function (a) { if (a.when === "event" && a.event === "play" && !a.now) a.due = true; });
  }
  function apStopAll() { apRunning().forEach(apStop); }
  function apShow() {
    var tab = R.nav && R.nav.querySelector('[data-p="autoplay"]');
    if (tab) tab.classList.toggle("ob-livetab", apRunning().length > 0);
    if (S.page === "autoplay" && R.autoTick) R.autoTick();
  }
  function apPreset(key) {
    var p = apNamed(key, AP_PRESETS);
    return { key: key, name: p ? p[2] : "New autoplay", icon: p ? p[1] : "autoplay", when: { all: "nonstop", times: "times", event: "event" }[key] || "random", lo: 5, hi: 20, gap: 10,
      times: ["18:00"], days: [0, 1, 2, 3, 4], event: "game", everything: key === "all", picks: [], ids: [], order: "shuffle", busy: "wait", rules: {}, simple: key === "silence", error: "" };
  }
  // the ticks to pick categories or sounds from (features/autoplay/soundpick.py)
  function apPicker(title, rows, on, done) {
    var picked = on.slice(), list = h("div", { class: "ob-aptl" }), n = h("span", { class: "hint" });
    var find = h("input", { type: "search", placeholder: "Search", "aria-label": "Search" });
    function draw() {
      var q = find.value.trim().toLowerCase();
      list.replaceChildren();
      rows.forEach(function (r) {
        if (q && r[1].toLowerCase().indexOf(q) < 0) return;
        var c = h("input", { type: "checkbox", checked: picked.indexOf(r[0]) >= 0, onchange: function () {
          if (c.checked) picked.push(r[0]); else picked.splice(picked.indexOf(r[0]), 1);
          n.textContent = "Picked: " + picked.length;
        } });
        list.appendChild(h("label", { class: "chk" }, [c, h("span", { text: r[1] })]));
      });
      if (!list.children.length) list.appendChild(h("div", { class: "ob-none", text: "Nothing matches. Try other words." }));
      n.textContent = "Picked: " + picked.length;
    }
    find.addEventListener("input", draw);
    draw();
    dialog(title, [h("label", { class: "field" }, [icon("search", "s"), find]), list, n],
      [{ t: "Cancel", fn: function () {} }, { t: "Done", acc: true, fn: function () { done(picked); } }]);
    find.focus({ preventScroll: true });
  }
  function autoplayPage() {
    var page = h("div", { class: "ob-page ob-appg" });
    var ticks = [];
    R.autoTick = function () { ticks.forEach(function (f) { f(); }); };
    function add(a, at) {
      auto.items.splice(at || 0, 0, a);
      auto.open = a; auto.choosing = false;
      draw(true);
    }
    function named() { return h("div", { class: "ob-apname" }, [h("b", { text: "Autoplay" }), h("span", { class: "ob-beta", text: "Beta", title: "Autoplay is new and still changing." })]); }
    function presets() {
      return h("div", { class: "ob-appre" + (auto.items.length ? "" : " alone") }, [h("span", { class: "hint", text: "Choose a preset to customize." }),
        h("div", { class: "ob-aptiles" }, AP_PRESETS.map(function (p) {
          return h("button", { type: "button", class: "ob-aptile", onclick: function () { add(apPreset(p[0])); } },
            [h("span", { class: "ob-apart" }, [icon(p[1], "l")]), h("span", { class: "tx" }, [h("b", { text: p[2] }), h("small", { text: p[3] })]), icon("fold", "s")]);
        })),
        btn("ob-ap36", "Start from scratch", "plus", function () { add(apPreset("scratch")); })]);
    }
    function wave() {             // Bun between two fading waveforms (presettiles.py SoundWave)
      var bars = [6, 12, 20, 10, 7, 18, 30, 42, 24, 14, 20, 10, 5, 10, 16, 22, 12, 8, 13, 6, 4];
      function side(cls) { return h("span", { class: "ob-apwave " + cls, "aria-hidden": "true" }, bars.map(function (b, i) { return h("i", { style: "height:" + b + "px;opacity:" + (0.85 - i * 0.038).toFixed(2) }); })); }
      return h("div", { class: "ob-aphero" }, [side("l"), bunPic(), side("r")]);
    }
    // a whole clickable card for each choice (parts.py Option)
    function options(cols, rows, on, pick) {
      return h("div", { class: "ob-apopts c" + cols, role: "group" }, rows.map(function (r) {
        return h("button", { type: "button", class: "ob-apopt", "aria-pressed": r[0] === on ? "true" : "false", onclick: function () { if (r[0] !== on) pick(r[0]); } },
          [h("span", { class: "ln" }, [icon(r[1]), h("b", { text: r[2] }), h("i")]), r[3] ? h("small", { text: r[3] }) : null]);
      }));
    }
    function spin(v, lo, hi, unit, label, fn) {
      var box = h("input", { type: "text", inputmode: "numeric", value: v + unit, "aria-label": label });
      function put(n) { v = Math.max(lo, Math.min(hi, n)); box.value = v + unit; fn(v); }
      box.addEventListener("change", function () { var n = parseInt(box.value, 10); put(isNaN(n) ? v : n); });
      box.addEventListener("keydown", function (e) {
        if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); put(v + (e.key === "ArrowUp" ? 1 : -1)); }
      });
      var el = h("span", { class: "ob-apspin" }, [box, h("span", { class: "ud" }, [
        h("button", { type: "button", tabindex: "-1", "aria-label": "More", onclick: function () { put(v + 1); } }, [icon("fold_up")]),
        h("button", { type: "button", tabindex: "-1", "aria-label": "Less", onclick: function () { put(v - 1); } }, [icon("fold_open")])])]);
      el.put = put;
      return el;
    }
    function timeBox(v, fn) {
      var t = h("input", { type: "text", class: "ob-aptime", value: v, maxlength: "5", "aria-label": "Time" });
      t.addEventListener("change", function () {
        var m = /^(\d{1,2}):?(\d{2})$/.exec(t.value.trim());
        if (m && +m[1] < 24 && +m[2] < 60) { v = ("0" + m[1]).slice(-2) + ":" + m[2]; fn(v); }
        t.value = v;
      });
      return t;
    }
    function chip(text, ic, on, fn, tip) { return h("button", { type: "button", class: "chip", "aria-pressed": on === null ? null : on ? "true" : "false", title: tip, onclick: fn }, [ic ? icon(ic, "s") : null, h("span", { text: text })]); }
    function xBtn(label, fn) { return btn("flat ob-x", null, "close", fn, { "aria-label": label, title: label }); }
    // what the next hour could look like: a dot for each sound (card.py Hour)
    function hour(a) {
      var el = h("div", { class: "ob-aphour" });
      el.draw = function () {
        var rnd = a.when === "random", many = Math.floor(60 / (rnd ? (a.lo + a.hi) / 2 : a.gap)), spots = [];
        for (var tries = 0; tries < 60; tries++) {
          var t = 0; spots = [];
          while (spots.length < 400) {
            // (the same dots each time for the same pause: no jumping about)
            var r = Math.sin((tries + 1) * 91.7 + spots.length * 47.3 + a.lo * 3.1 + a.hi) * 9973; r -= Math.floor(r);
            t += rnd ? a.lo + r * (a.hi - a.lo) : a.gap;
            if (t > 60) break;
            spots.push(t / 60);
          }
          if (spots.length === many) break;
        }
        var line = h("div", { class: "ln" });
        for (var m = 0; m <= 60; m += 5) line.appendChild(h("i", { class: m % 15 ? "" : "q", style: "left:" + (m / 60 * 100) + "%" }));
        spots.forEach(function (x) { line.appendChild(h("u", { style: "left:" + (x * 100).toFixed(2) + "%" })); });
        el.replaceChildren(line, h("div", { class: "w" }, [h("span", { text: "Now" }), h("span", { text: "Sounds per hour: ~" + (many || "<1") }), h("span", { text: "In 1 hour" })]));
      };
      el.draw();
      return el;
    }
    function block(ic, title, hint, kids) {
      return h("div", { class: "ob-apblock" }, [h("div", { class: "hd" }, [h("div", { class: "t" }, [icon(ic), h("b", { text: title })]), hint ? h("span", { class: "hint", text: hint }) : null]), h("div", { class: "bd" }, kids)]);
    }
    function settings(a) {
      function put(k, v) { a[k] = v; changed(k === "when" || k === "event"); }
      function changed(again) { a.error = ""; if (again && a.running) { a.now = null; apArm(a); } draw(); }
      function soft(again) { a.error = ""; if (again && a.running && !a.now) apArm(a); R.autoTick(); }
      function needsApp() { if (!a.running || a.when !== "event" || a.event === "play") return false; apStop(a); return true; }
      var one = apPool(a).length === 1, singles = apSingles(a);
      function cats() {
        apPicker("Categories", S.tabs.slice(1).map(function (c) { return [c, c + "  ·  " + PADS.filter(function (p) { return p.tabs.indexOf(c) >= 0; }).length]; }), a.picks,
          function (ids) { a.picks = ids; if (ids.length) a.everything = false; changed(); });
      }
      function sounds() {
        apPicker("Pick sounds", PADS.map(function (p) { return [p.id, p.name]; }), a.ids, function (ids) { a.ids = ids; if (ids.length) a.everything = false; changed(); });
      }
      var what = [h("div", { class: "chips" }, [
        chip("All sounds  " + PADS.length, "sounds", a.everything, function () { a.everything = !a.everything; a.picks = []; a.ids = []; changed(); }),
        chip("Categories" + (a.picks.length ? "  " + a.picks.length : ""), "folder", null, cats), chip("Pick sounds", "plus", null, sounds)])];
      if (a.picks.length || singles.length) what.push(h("div", { class: "chips" },
        a.picks.map(function (c) { return chip(c, "close", true, function () { put("picks", a.picks.filter(function (x) { return x !== c; })); }, "Remove from this autoplay"); })
          .concat(singles.map(function (p) { return chip(p.name, "close", true, function () { put("ids", a.ids.filter(function (x) { return x !== p.id; })); }, "Remove from this autoplay"); }))));
      if (!a.simple && !one) what.push(options(3, AP_ORDER, a.order, function (k) { put("order", k); }));

      var said = { random: "Every " + a.lo + "–" + a.hi + " min", same: "Every " + a.gap + " min", times: "Choose times and days of the week.", nonstop: "Play back to back.", event: apNamed(a.event, AP_EVENTS)[2] };
      var modes = options(5, AP_WHEN.map(function (w) { return w.concat(said[w[0]]); }), a.when, function (k) { a.when = k; needsApp(); changed(true); });
      var when = [modes];
      if (a.when === "random" || a.when === "same") {
        var hr = hour(a), paced = function () { modes.querySelector('[aria-pressed="true"] small').textContent = apPace(a); hr.draw(); soft(true); };
        if (a.when === "random") {
          var lo = spin(a.lo, 1, 600, " min", "Shortest pause", function (v) { a.lo = v; if (a.hi < v) hi.put(v); paced(); });
          var hi = spin(a.hi, 1, 600, " min", "Longest pause", function (v) { a.hi = v; if (a.lo > v) lo.put(v); paced(); });
          when.push(h("div", { class: "ln" }, [lo, h("span", { text: "–" }), hi]), hr);
        } else when.push(h("div", { class: "ln" }, [spin(a.gap, 1, 600, " min", "Pause", function (v) { a.gap = v; paced(); })]), hr);
      } else if (a.when === "times") {
        when.push(h("div", { class: "ln" }, a.times.map(function (t, i) {
          return h("span", { class: "ob-apt" }, [timeBox(t, function (v) { a.times[i] = v; soft(true); }), xBtn("Remove time", function () { a.times.splice(i, 1); if (!a.times.length && a.running) apStop(a); changed(true); })]);
        }).concat([btn("", "Add time", "plus", function () { a.times.push("21:00"); changed(true); })])),
        h("div", { class: "chips" }, AP_DAYS.map(function (d, i) {
          return chip(d, null, a.days.indexOf(i) >= 0, function () {
            var at = a.days.indexOf(i);
            if (at >= 0) a.days.splice(at, 1); else a.days.push(i);
            if (!a.days.length && a.running) apStop(a);
            changed(true);
          });
        })));
      } else if (a.when === "event") {
        when.push(options(4, AP_EVENTS, a.event, function (k) { a.event = k; needsApp(); changed(true); }),
          h("span", { class: "hint", text: "Use Triggers for events on your screen." }), btn("ob-apself", "Open Triggers", "triggers", function () { go("triggers"); }));
      }
      var out = [block("sounds", "Sounds", a.simple && !one ? apNamed(a.order, AP_ORDER)[3] : "", what), block("clock", "Schedule", "", when)];
      if (!a.simple) {
        var rules = [h("div", { class: "ob-aprule" }, [icon("layers"), h("span", { class: "hint", text: "If a sound is playing" })]), options(3, AP_BUSY, a.busy, function (k) { put("busy", k); })];
        Object.keys(a.rules).forEach(function (k) {
          var r = AP_RULES[k], v = a.rules[k];
          rules.push(h("div", { class: "ob-aprule" }, [icon(r[0]), h("span", { text: r[1] })].concat(k === "hours" ?
            [timeBox(v[0], function (t) { v[0] = t; soft(); }), h("span", { text: "–" }), timeBox(v[1], function (t) { v[1] = t; soft(); })] :
            [spin(v, 1, r[3], r[4], r[1], function (n) { a.rules[k] = n; soft(); })], [h("span", { class: "sp" }), xBtn("Remove rule", function () { delete a.rules[k]; changed(); })])));
        });
        rules.push(h("span", { class: "hint", text: "Add rule" }), h("div", { class: "chips" }, Object.keys(AP_RULES).filter(function (k) { return !(k in a.rules); }).map(function (k) {
          var r = AP_RULES[k];
          return chip(r[1], r[0], null, function () { if (r[2] === null) return tryIt(r[3]); a.rules[k] = Array.isArray(r[2]) ? r[2].slice() : r[2]; changed(); });
        })));
        out.push(block("sliders", "Rules", "", rules));
      }
      out.push(h("button", { type: "button", class: "ob-apmore", onclick: function () { put("simple", !a.simple); } }, [icon(a.simple ? "fold" : "fold_open"), h("span", { text: a.simple ? "More options" : "Fewer options" })]));
      return h("div", { class: "ob-apbody" }, out);
    }
    function card(a) {
      var open = auto.open === a;
      var fold = function () { auto.open = open ? null : a; draw(); };
      var name = h("b", { text: a.name }), said = h("small"), under = h("small", { class: "under" }), status = h("span", { class: "ob-appill" });
      var tx = h("div", { class: "tx", onclick: function (e) { if (e.target.tagName !== "INPUT") fold(); } }, [name, under, said]);
      var skip = btn("flat icon", null, "next", function () { if (a.now) { var it = a.now; a.now = null; if (it.src) { it.src.onended = null; try { it.src.stop(); } catch (e) { /* done */ } } end(it); } apPlay(a); apShow(); }, { "aria-label": "Play next now", title: "Play next now" });
      var act = h("button", { type: "button", class: "btn ob-apgo", onclick: function () {
        if (a.running) { apStop(a); return draw(); }
        a.error = apWrong(a);
        if (a.error) { auto.open = a; return draw(); }
        if (a.when === "event" && a.event !== "play") return tryIt("Playing a sound when " + { game: "a full-screen app opens", mic: "you turn on your mic", talk: "you stop talking" }[a.event]);
        apStart(a); draw();
      } });
      function rename() {
        var i = h("input", { type: "text", class: "ob-apren", value: a.name, maxlength: "40", "aria-label": "Rename" }), over = false;
        function done(keep) { if (over) return; over = true; if (keep) a.name = i.value.trim() || a.name; draw(); }
        i.addEventListener("blur", function () { done(true); });
        i.addEventListener("keydown", function (e) { if (e.key === "Enter") done(true); else if (e.key === "Escape") { e.stopPropagation(); done(false); } });
        name.replaceWith(i); i.focus({ preventScroll: true }); i.select();
      }
      function remove() {
        var at = auto.items.indexOf(a);
        if (a.running) apStop(a);
        auto.items.splice(at, 1);
        if (!auto.items.length) auto.choosing = false;
        draw();
        if (R.undo) R.undo.remove();
        clearTimeout(R.undoT);
        var u = R.undo = h("div", { class: "ob-undo", role: "status" }, [h("span", { text: "Deleted “" + a.name + "”" }),
          btn("small", "Undo", null, function () { u.remove(); auto.items.splice(at, 0, a); auto.open = null; if (S.page === "autoplay") go("autoplay"); })]);
        root.appendChild(u);
        R.undoT = setTimeout(function () { u.remove(); }, 6000);
      }
      function copy() {
        var b = JSON.parse(JSON.stringify(Object.assign({}, a, { now: null, left: [], last: null })));
        b.running = false; b.held = ""; b.name = a.name.slice(0, 38) + " 2";
        add(b, auto.items.indexOf(a) + 1);
      }
      var picture = function () { tryIt("Giving an autoplay its own picture"); };
      var more = btn("flat icon", null, "more", function () {
        menuAt(more, [{ t: "Rename", icon: "rename", fn: rename }, { t: "Change picture", icon: "image", fn: picture }, { t: "Duplicate", icon: "copy", fn: copy }, { t: "Delete", icon: "trash", fn: remove }]);
      }, { "aria-label": "More options", title: "More options" });
      var foldB = btn("flat icon ob-apfold", null, open ? "fold_open" : "fold", fold, { "aria-label": open ? "Hide settings" : "Show settings", "aria-expanded": open ? "true" : "false", title: open ? "Hide settings" : "Show settings" });
      var bar = h("div", { class: "ob-apbar" }, [h("i")]);
      var el = h("div", { class: "ob-apcard" }, [h("div", { class: "hd" }, [foldB, h("button", { type: "button", class: "ob-apart", "aria-label": "Change picture", title: "Change picture", onclick: picture }, [icon(a.icon, "l")]), tx, status, skip, act, more]),
        bar, a.error ? h("div", { class: "err", role: "alert", text: a.error }) : null, open ? settings(a) : null]);
      var was = null;
      function tick() {
        said.textContent = apSaid(a);
        if (was !== a.running) {
          was = a.running;
          el.classList.toggle("run", !!a.running);
          act.className = "btn ob-apgo" + (a.running ? " stop" : open ? " acc" : "");
          act.setAttribute("aria-label", a.running ? "Stop" : "Start");
          act.replaceChildren(icon(a.running ? "stop" : "play", "s"), h("span", { class: "t", text: a.running ? "Stop" : "Start" }));
          status.hidden = under.hidden = skip.hidden = !a.running;
        }
        bar.hidden = !a.running || !apTimed(a);
        if (!a.running) return;
        status.textContent = under.textContent = apState(a);
        bar.firstChild.style.width = (a.now ? 0 : Math.min(1, Math.max(0, (Date.now() - a.from) / (a.at - a.from))) * 100) + "%";
      }
      tick();
      ticks.push(tick);
      return el;
    }
    var scroll;
    // a redraw keeps the keyboard where it was
    function draw(top) {
      var all = function () { return Array.prototype.slice.call(page.querySelectorAll("button, input")); };
      var at = all().indexOf(document.activeElement), was = at >= 0 ? document.activeElement.className : "";
      paint(top);
      var to = top && auto.choosing ? page.querySelector(".ob-aptile") : at >= 0 ? all()[at] : null;
      if (to && (to.className === was || top)) to.focus({ preventScroll: true });
    }
    function paint(top) {
      var y = scroll && !top ? scroll.scrollTop : 0, none = !auto.items.length;
      ticks = [];
      scroll = h("div", { class: "ob-scroll ob-aplist" + (none ? " none" : "") });
      if (none) {
        scroll.append(wave(), named(), presets());
        page.replaceChildren(scroll);
        return;
      }
      var n = h("span", { class: "ob-apcount" });
      var stop = btn("danger ob-ap36", "Stop all", "stop", function () { apStopAll(); draw(); });
      ticks.push(function () { var r = apRunning().length; n.textContent = r ? "Running: " + r : "Nothing running"; stop.hidden = r < 2; });
      ticks[0]();
      if (auto.choosing) scroll.appendChild(presets());
      auto.items.forEach(function (a) { scroll.appendChild(card(a)); });
      page.replaceChildren(h("div", { class: "ob-shero ob-aptop" }, [bunPic(), h("div", { class: "tt" }, [named(), h("span", { class: "hint", text: "Play sounds on a schedule or after an event." })]), n, stop,
        btn((auto.choosing ? "" : "acc ") + "ob-ap36", auto.choosing ? "Cancel" : "New autoplay", auto.choosing ? "close" : "plus", function () { auto.choosing = !auto.choosing; draw(true); })]), scroll);
      scroll.scrollTop = y;
    }
    page.addEventListener("keydown", function (e) { if (e.key === "Escape" && auto.choosing) { auto.choosing = false; draw(); page.querySelector(".ob-aptop .acc").focus({ preventScroll: true }); e.stopPropagation(); } });
    draw();
    return page;
  }

  // ------------------------------------------------------------------ Triggers
  // The Triggers tab is Onion Watch inside the board (onionwatch/board.py): its own
  // Triggers / Log / Settings tabs, the trigger cards on the left and the one picked in
  // the editor. Start watching pretends a game showed a picture a moment later, so the
  // sound plays like it would.
  var TRIG = [
    { name: "Died", what: "YOU DIED", col: "#c0392b", on: true, when: "a picture shows up", pad: 3, keep: false, cat: "Boss fights", match: 80 },
    { name: "Boss beaten", what: "VICTORY", col: "#d4a017", on: true, when: "a picture shows up", pad: 6, keep: false, cat: "Boss fights", match: 80 },
    { name: "Headshot", what: "HEADSHOT", col: "#e67e22", on: false, when: "a picture shows up", pad: 2, keep: false, cat: "Uncategorised", match: 75 },
    { name: "Queue popped", what: "MATCH FOUND", col: "#2ecc71", on: true, when: "a picture shows up", pad: 10, keep: true, cat: "Uncategorised", match: 85 }
  ];
  var WHENS = ["a picture shows up", "the picture goes away", "something changes in an area", "an area stops changing", "a bar runs low"];
  var trig = { sel: 0, tab: "triggers", q: "", watching: false, timer: 0, log: [], more: false };
  function trigStatus(t) {
    var p = PADS.filter(function (x) { return x.id === t.pad; })[0];
    if (!p) return ["warn", "Pick the sound to play"];
    if (!t.on) return ["off", "Off"];
    return trig.watching ? ["ok", "Watching"] : ["", "Ready"];
  }
  function triggersPage() {
    var body = h("div", { class: "ob-wbody" });
    var tabs = h("div", { class: "ob-wtabs", role: "tablist" });
    function thumb(t, big) { return h("span", { class: "ob-tpic" + (big ? " big" : ""), style: "--tc:" + t.col, text: t.what }); }
    function drawTabs() {
      tabs.replaceChildren(h("img", { class: "wlogo", src: "demo/watch-logo.png", alt: "Onion Watch", width: "22", height: "22" }));
      [["triggers", "Triggers", "eye"], ["log", "Log", "history"], ["settings", "Settings", "settings"]].forEach(function (x) {
        var b = h("button", { type: "button", role: "tab", "aria-selected": trig.tab === x[0] ? "true" : "false", onclick: function () { trig.tab = x[0]; drawTabs(); drawBody(); } },
          [icon(x[2], "s"), h("span", { text: x[1] })]);
        tabs.appendChild(b);
      });
    }
    var list, detail;
    function drawList() {
      list.replaceChildren();
      var q = trig.q.trim().toLowerCase();
      TRIG.forEach(function (t, i) {
        if (q && t.name.toLowerCase().indexOf(q) < 0) return;
        var st = trigStatus(t);
        var sw = h("button", { type: "button", class: "sw", role: "switch", "aria-checked": t.on ? "true" : "false", "aria-label": t.name + " on", onclick: function (e) {
          e.stopPropagation(); t.on = !t.on; drawList(); if (i === trig.sel) drawDetail();
        } });
        list.appendChild(h("div", { class: "ob-trow" + (i === trig.sel ? " on" : "") + (t.fired ? " fired" : ""), role: "button", tabindex: "0",
          onclick: function () { trig.sel = i; drawList(); drawDetail(); },
          onkeydown: function (e) { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); trig.sel = i; drawList(); drawDetail(); } } },
          [thumb(t), h("span", { class: "tx" }, [h("b", { text: t.name }), h("small", null, [h("span", { class: "st " + st[0] }, [h("i"), h("span", { text: st[1] })]),
             h("span", { class: "snd", text: "♪ " + ((PADS.filter(function (p) { return p.id === t.pad; })[0] || { name: "Choose a sound" }).name) })])]),
           trig.more ? h("span", { class: "hint ob-hide-s", text: t.match + "%" }) : null, sw]));
      });
      if (!list.children.length) list.appendChild(h("div", { class: "ob-none", text: "No triggers called “" + trig.q + "”." }));
    }
    function sel(items, cur, fn, cls) {
      var s = h("select", { onchange: function () { fn(s.value); } });
      items.forEach(function (o) { s.appendChild(h("option", { text: o, value: o, selected: o === cur })); });
      return h("span", { class: "sel " + (cls || "") }, [s]);
    }
    function drawDetail() {
      var t = TRIG[trig.sel];
      if (!t) return detail.replaceChildren(h("div", { class: "ob-none", text: "Make a trigger: New trigger, then cut a picture out of your game." }));
      var st = trigStatus(t), pad = PADS.filter(function (p) { return p.id === t.pad; })[0];
      var sw = h("button", { type: "button", class: "sw", role: "switch", "aria-checked": t.on ? "true" : "false", "aria-label": "On", onclick: function () {
        t.on = !t.on; drawList(); drawDetail();
      } });
      var chip = pad ? h("span", { class: "ob-schip" }, [icon("volume", "s"), h("span", { text: pad.name }),
        h("button", { type: "button", "aria-label": "Take it off", title: "Take it off", onclick: function () { t.pad = 0; drawList(); drawDetail(); } }, [icon("close", "s")])])
        : h("span", { class: "hint warn", text: "No sound yet" });
      var addSound = btn("icon small", null, "plus", function (e) {
        menuAt(addSound, PADS.map(function (p) { return { t: p.name, tick: p.id === t.pad, fn: function () { t.pad = p.id; drawList(); drawDetail(); } }; }));
      }, { "aria-label": "Pick the sound", title: "Pick the sound" });
      var keep = h("input", { type: "checkbox", checked: t.keep });
      keep.addEventListener("change", function () { t.keep = keep.checked; });
      detail.replaceChildren(
        h("div", { class: "ob-thead" }, [thumb(t, true),
          h("button", { type: "button", class: "ob-tmore", "aria-label": "Add another picture", title: "Add another picture (it plays when any of them shows up)", onclick: function () { tryIt("Cutting another picture out of your game"); } }, [icon("plus", "s")]),
          h("div", { class: "tx" }, [
          h("input", { class: "tname", value: t.name, maxlength: "40", "aria-label": "Trigger's name", oninput: function (e) { t.name = e.target.value || "Trigger"; drawList(); } })]),
          h("span", { class: "rdy" }, [h("i", { class: st[0] }), h("span", { text: st[1] }), sw])]),
        h("hr"),
        h("div", { class: "wrow" }, [h("b", { text: "When" }), sel(WHENS, t.when, function (v) { t.when = v; drawDetail(); }, "acc"),
          h("b", { text: "in" }), sel(["Default (Screen 1)", "Screen 2", "Your game's window"], "Default (Screen 1)", function () {}, "acc")]),
        h("div", { class: "wrow" }, [h("b", { text: "Play" }), chip, addSound]),
        h("label", { class: "chk" }, [keep, h("span", { text: "Keep playing" })]),
        h("div", null, [btn("small", "Extra settings", "sliders", function () { tryIt("A trigger's extra settings (cooldown, hotkey, how often it looks)"); })]),
        h("div", { class: "ob-wfoot" }, [
          btn("acc", "Test", "play", function () { if (pad) start(pad); else toast("Pick the sound first", "Then Test plays it, like the trigger will."); }),
          icon("folder", "s"), sel(["Uncategorised", "Boss fights", "Ranked"], t.cat, function (v) { t.cat = v; }),
          btn("flat", "Duplicate", "copy", function () {
            var c = Object.assign({}, t, { name: t.name + " copy", fired: false });
            TRIG.splice(trig.sel + 1, 0, c); trig.sel++; drawList(); drawDetail();
          }),
          btn("flat", "Delete", "trash", function () { TRIG.splice(trig.sel, 1); trig.sel = Math.max(0, Math.min(trig.sel, TRIG.length - 1)); drawList(); drawDetail(); })])
      );
    }
    function drawTriggers() {
      list = h("div", { class: "ob-tlist ob-scroll" });
      detail = h("div", { class: "ob-tdetail ob-scroll" });
      var find = h("input", { type: "search", placeholder: "Search triggers", "aria-label": "Search triggers", value: trig.q });
      find.addEventListener("input", function () { trig.q = find.value; drawList(); });
      var more = h("input", { type: "checkbox", checked: trig.more });
      more.addEventListener("change", function () { trig.more = more.checked; drawList(); });
      body.append(
        h("div", { class: "ob-wtool" }, [
          btn("ob-newt", "New trigger", "plus", function () {
            TRIG.push({ name: "Trigger " + (TRIG.length + 1), what: "NEW", col: "#7f8c8d", on: false, when: "a picture shows up", pad: 0, keep: false, cat: "Uncategorised", match: 80 });
            trig.sel = TRIG.length - 1; drawList(); drawDetail();
            toast("Now cut its picture", "In the app you drag a box round the thing in your game to watch for: a word, a health bar, a pop-up.");
          }),
          h("label", { class: "field ob-wfind" }, [icon("search", "s"), find]),
          h("span", { class: "sp" }),
          sel(["List and editor", "Pads", "Auto per row", "1 per row", "2 per row", "3 per row"], "List and editor", function () { tryIt("The other views of your triggers"); }, "ob-hide-s"),
          h("label", { class: "chk ob-hide-m" }, [more, h("span", { text: "Show more info" })])]),
        h("div", { class: "ob-trig" }, [list, detail]));
      drawList(); drawDetail();
    }
    function drawLog() {
      var box = h("div", { class: "ob-wlog ob-scroll" });
      if (!trig.log.length) box.appendChild(h("div", { class: "ob-none", text: "Nothing yet. Start watching, and what it saw and played shows up here." }));
      trig.log.forEach(function (l) {
        box.appendChild(h("div", { class: "ln" }, [h("span", { class: "tm", text: l[0] }), h("b", { text: l[1] }), h("span", { class: "hint", text: l[2] })]));
      });
      body.append(h("div", { class: "ob-wtool" }, [h("b", { text: "What it saw" }), h("span", { class: "sp" }),
        btn("small", "Clear", "trash", function () { trig.log = []; drawBody(); })]), box);
    }
    // Watch's settings inside the board (features/settings/boardsettings.py, watching.py)
    function drawSettings() {
      function told() { tryIt("Onion Watch's settings"); }
      function box(title, hint, kids) {
        return h("div", { class: "ob-scard2" }, [title ? h("div", { class: "head" }, [h("span", { class: "t", text: title })]) : null, hint ? h("div", { class: "h", text: hint }) : null].concat(kids || []));
      }
      function radios(name, list) {
        var kids = [];
        list.forEach(function (o, i) {
          kids.push(h("label", { class: "chk" }, [h("input", { type: "radio", name: name, checked: i === 0, onchange: told }), h("span", { text: o[0] })]));
          kids.push(h("div", { class: "h ob-under", text: o[1] }));
        });
        return kids;
      }
      function check(t, on) { return h("label", { class: "chk" }, [h("input", { type: "checkbox", checked: on, onchange: told }), h("span", { text: t })]); }
      function link(t, ic, tip) { return btn("small", t, ic, function () { tryIt("Onion Watch's page, in your browser"); }, { title: tip }); }
      body.append(h("div", { class: "ob-wset ob-scroll" }, [
        h("div", { class: "ob-scard2" }, [h("div", { class: "ob-wabout" }, [h("img", { src: "demo/watch-logo.png", alt: "", width: "48", height: "48" }),
            h("div", null, [h("b", { text: "Onion Watch" }), h("div", { class: "h", text: "An add-on for Onion Board: it plays the board's sounds, and the board keeps its triggers and settings." }),
              h("div", { class: "h", text: "It only looks at the screen and plays sounds; it never clicks, types or reads a game's memory." })])]),
          h("div", { class: "r" }, [link("Send feedback", "edit", "Opens a short form in your browser (no account)"), link("Report a problem", "warn", "Opens a new issue on GitHub in your browser"),
            link("What's new", "star", "Opens the list of Onion Watch's versions and what each changed, on GitHub in your browser"), link("GitHub", "forward", "Opens Onion Watch's page on GitHub in your browser")])]),
        box("CHECK SPEED", "How often each trigger left on “Default” looks. A trigger can have its own speed: “Check every”, on its card.", [h("div", { class: "r" }, [h("span", { text: "Default: every" }),
          sel(["16 ms (every frame)", "33 ms", "50 ms", "100 ms", "250 ms", "500 ms"], "250 ms", told)])]),
        box("PROCESSOR USE", "How much of your processor Onion Watch may use to look for your pictures. More lets it check each trigger sooner when a lot are on; less leaves more for your game.", radios("ob-wcpu", [
          ["Light: up to 1%", "Best while you play: your game keeps its frame rate. With a lot of pictures on, each one is checked less often."],
          ["Normal: up to 2%", "Checks about twice as often as Light when there's a lot to look for."],
          ["Fast: up to 5%", "For dozens of pictures that must be noticed straight away."],
          ["As fast as it can", "No limit: checks each trigger as often as its check speed says, whatever it costs. A busy game may lose frames."]])),
        box("MAX DETECTION", "Look as hard as it can, for pictures shown bigger or smaller than they were cut too, whatever it costs.", radios("ob-wmax", [
          ["Off", "Keeps to the processor use above."],
          ["While I'm not in the game", "All out only while none of the watched windows is in front and no fullscreen window covers a watched screen. Back to the share above once you're in the game."],
          ["Always", "No limit, and it searches much harder for pictures at other sizes. Can use a whole processor core: a busy game may lose frames."]])),
        box("LOG PICTURES", "Each alert in the Log shows the window as it was when the trigger went off.", [check("In colour", false)]),
        box("LIVE CHANCES", "A Chances button on the bottom bar opens a window with every trigger's chance of going off, live.", [check("Show the Chances button", true)]),
        box(null, null, [h("div", { class: "r" }, [h("div", { class: "h lb", text: "Uninstall the add-on from Onion Board. Your triggers are kept, for when you get it again." }), btn("small", "Remove Onion Watch…", "trash", told)])])]));
    }
    function drawBody() {
      body.replaceChildren();
      if (trig.tab === "log") drawLog(); else if (trig.tab === "settings") drawSettings(); else drawTriggers();
    }
    var watchB = btn("", "Start watching", "eye", toggleWatch);
    var nowP = h("span", { class: "ob-wnow" }, [icon("volume", "s"), h("span", { text: "Nothing playing" })]);
    function toggleWatch() {
      trig.watching = !trig.watching;
      clearTimeout(trig.timer);
      watchB.replaceChildren(icon(trig.watching ? "stop" : "eye", "s"), h("span", { class: "t", text: trig.watching ? "Stop watching" : "Start watching" }));
      watchB.classList.toggle("acc", trig.watching);
      if (trig.watching) {
        did("watch");
        toast("Watching… (pretend)", "Here a game “shows” one of your pictures in a moment. In the app Onion Watch looks at your real game.");
        var ready = TRIG.filter(function (t) { return t.on && PADS.some(function (p) { return p.id === t.pad; }); });
        trig.timer = setTimeout(function fire() {
          if (!trig.watching || !ready.length || !watchB.isConnected) { trig.watching = false; return; }
          var t = ready[Math.floor(Math.random() * ready.length)], p = PADS.filter(function (x) { return x.id === t.pad; })[0];
          if (!p) return;
          start(p);
          var d = new Date();
          trig.log.unshift([("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2) + ":" + ("0" + d.getSeconds()).slice(-2), t.name, "seen (" + (t.match + 12) + "% alike), played " + p.name]);
          nowP.replaceChildren(icon("volume", "s"), h("span", { text: p.name + " · " + t.name }));
          t.fired = true;
          if (trig.tab === "triggers" && list && list.isConnected) drawList(); else if (trig.tab === "log") drawBody();
          setTimeout(function () { t.fired = false; if (list && list.isConnected) drawList(); }, 1600);
          trig.timer = setTimeout(fire, 6000 + Math.random() * 4000);
        }, 2600);
      } else nowP.replaceChildren(icon("volume", "s"), h("span", { text: "Nothing playing" }));
      if (list && list.isConnected) { drawList(); drawDetail(); }
    }
    if (trig.watching) { trig.watching = false; clearTimeout(trig.timer); }
    drawTabs(); drawBody();
    return h("div", { class: "ob-page ob-watch" }, [tabs, body,
      h("div", { class: "ob-bar ob-wbar" }, [watchB, dd(btn("ob-hide-s", "More", "history", function () { trig.tab = "log"; drawTabs(); drawBody(); })),
        h("span", { class: "hint ob-hide-m", style: "color:var(--text)", text: "Look in" }), h("span", { class: "ob-hide-m" }, [sel(["Screen 1", "Screen 2", "Your game's window"], "Screen 1", function () {})]),
        btn("flat icon ob-hide-m", null, "settings", function () { tryIt("Onion Watch's settings: how often it looks, and how sure it must be"); }, { "aria-label": "Watch settings", title: "Watch settings" })]),
      h("div", { class: "ob-bar ob-wbar" }, [nowP, h("span", { class: "sp" }),
        btn("", "Chances", "sliders", function () { tryIt("Chances: how likely each trigger is to fire"); }),
        btn("", "Stop all", "stop", stopAll)])
    ]);
  }

  // ------------------------------------------------------------------ Voice
  // The Voice tab (features/voice/voicepanel.py): the Say bar on top, its tabs (Clean mic, Voice
  // changer, AI voices, Languages and, once you have one, Voice combos), one card at a time;
  // each voice that's on has a bar pinned under the cards, then the Voices strip. Voices,
  // effects and AI voices come from the app (board-demo-data.js, D.voices).
  var VD = D.voices, VGROUPS = VD.groups, PRESETS = VD.presets;
  function voicePic(name) { return name === "My own mix" ? "custom" : name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""); }
  var voiceTab = "fx", pickedVoice = null, fxLast = "Demon", voiceGroup = "", voiceFavs = { "Demon": true, "Robot": true }, 
      voiceOnTop = {}, voiceFold = {}, voiceSaid = [], voiceLang = "Spanish", voicePaused = {},
      cleanOn = true, cleanPreset = "normal", cleanLevel = "normal", voiceFind = "", voiceLight = false, voiceList = false,
      aiInstalled = false, aiVoice = null, aiGroup = "", aiFind = "", aiFavs = {}, evOn = null;
  var GROUP_ICONS = Object.assign({ "": "sounds", favs: "star_filled", mine: "mic" }, VD.icons);
  var TAB_DEFS = [["fx", "Voice changer", "voice"], ["ai", "AI voices", "wave"], ["speak", "Languages", "browser"], ["mixes", "Voice combos", "shuffle"]];
  var BACKGROUNDS = ["Rain", "Wind", "Engine hum", "Crowd", "Spaceship hum", "Crackling fire", "Rain on a window"];
  var ON_TOP = ["Robot", "Radio", "Echo", "Reverb", "Autotune", "Bit crusher"];
  var LANGS = ["English", "Spanish", "French", "German", "Japanese", "Korean", "Portuguese (Brazil)", "Italian", "Dutch", "Russian", "Turkish", "Chinese"];
  var AI_KINDS = VD.kinds.filter(function (k) { return k[1] !== "Languages" && k[0] !== "mine"; });
  var AI_MINE = VD.kinds.filter(function (k) { return k[0] === "mine"; })[0] || ["mine", "Mine"];
  function fxLive() { return !!pickedVoice && !voicePaused.fx; }
  function aiLive() { return !!aiVoice && !voicePaused.ai; }
  function voicesLive() { return fxLive() || aiLive(); }
  // a voice's own effects that count as "on" (Edit voice's switches; Pitch is always there)
  function presetOn(v) {
    var on = {}, p = PRESETS[v];
    if (p) Object.keys(p.fx).forEach(function (t) { if (t !== "pitch" && t !== "backdrop") on[t] = true; });
    return on;
  }
  function voiceCount() {
    var on = evOn && evOn.voice === pickedVoice ? evOn.on : presetOn(pickedVoice);
    return Object.keys(on).filter(function (t) { return on[t]; }).length;
  }
  // a card's big on/off, next to its name (voicetiles.py BigSwitch): ON or OFF written in it
  function bigSwitch(on, label, fn, words) {
    return h("button", { type: "button", class: "ob-big", role: "switch", "aria-checked": on ? "true" : "false", "aria-label": label, onclick: fn },
      [h("i"), words === false ? null : h("span", { text: on ? "ON" : "OFF" })]);
  }
  // the On Air card's Voice panel, and the dot on the rail's Voice tab (netcontrol.py voice lines)
  function drawAir() {
    if (!R.air) return;
    var lines = [];
    [["fx", !!pickedVoice, fxLive()], ["ai", !!aiVoice, aiLive()]].forEach(function (x) {
      if (!x[1]) return;
      var d = TAB_DEFS.filter(function (t) { return t[0] === x[0]; })[0];
      lines.push(h("button", { type: "button", class: "ob-airline " + (x[2] ? "ok" : "off"), title: d[1] + "\n" + (x[2] ? "Click to turn it off. Right-click to open it." : "Off. Click to turn it back on. Right-click to open it."),
        onclick: function () { voicePaused[x[0]] = x[2]; redrawVoice(); },
        oncontextmenu: function (e) { e.preventDefault(); voiceTab = x[0]; if (S.page === "voice") redrawVoice(); else go("voice"); } }, [icon(d[2], "s"), h("span", { class: "t", text: d[1] })]));
    });
    R.air.hidden = !lines.length;
    R.air.replaceChildren.apply(R.air, lines.length ? [h("small", { text: "Voice" })].concat(lines) : []);
    var tab = R.nav && R.nav.querySelector('[data-p="voice"]');
    if (tab) tab.classList.toggle("ob-livetab", voicesLive());
  }
  function redrawVoice() { if (R.voiceAll && S.page === "voice") R.voiceAll(); drawAir(); }
  function voicePage() {
    var say = h("input", { placeholder: "Type a line and press Enter", "aria-label": "Text to say" });
    function speak() {
      var v = say.value.trim();
      if (!v) return say.focus();
      if (!window.speechSynthesis) return tryIt("Text-to-speech");
      speechSynthesis.cancel();
      var u = new SpeechSynthesisUtterance(v);
      u.volume = (document.getElementById("mute") || {}).getAttribute && document.getElementById("mute").getAttribute("aria-pressed") === "true" ? 0 : 0.8;
      speechSynthesis.speak(u);
      did("say");
      voiceSaid.unshift(v);
      say.value = "";
      if (voiceTab === "speak") drawBody();
      toast("Said it to you", "The app says it into your call, in 100+ voices and languages.");
    }
    say.addEventListener("keydown", function (e) { if (e.key === "Enter") speak(); });
    var tabs = h("div", { class: "ob-vtabs" });
    var body = h("div", { class: "ob-vcard" });
    var picked = h("div", { class: "ob-bars" });
    var strip = h("div", { class: "ob-bar ob-vstrip" });
    function drawAll() { if (voiceTab === "mixes" && !SETUPS.length) voiceTab = "fx"; drawTabs(); drawBody(); drawPicked(); drawStrip(); drawAir(); }
    R.voiceAll = drawAll;
    var lightChk = h("label", { class: "chk ob-light", title: "For slower PCs: the voices use less CPU. The voice changer skips hiss removal and its robot voices and echoes are a little simpler." },
      [h("input", { type: "checkbox", checked: voiceLight, onchange: function (e) { voiceLight = e.target.checked; } }), h("span", { text: "Use less CPU" })]);
    var importB = btn("ob-vcode", "Import code", "download", function () { tryIt("Adding a voice someone sent you as a code"); }, { title: "Add a voice someone sent you as a code (it starts with “OB”)" });
    var exportB = btn("ob-vcode", "Export code", "upload", function () { tryIt("Copying the voice you have on as a code for a friend"); }, { title: "Copy the voice you have on as a short code to paste to a friend" });
    function drawTabs() {
      tabs.replaceChildren();
      TAB_DEFS.forEach(function (t) {
        if (t[0] === "mixes" && !SETUPS.length) return;   // there once you have a combo
        var live = t[0] === "fx" ? fxLive() : t[0] === "ai" && aiLive();
        var b = btn("ob-vtab", t[1], t[2], function () { voiceTab = t[0]; closeLive(); drawAll(); }, { "aria-pressed": voiceTab === t[0] ? "true" : "false" });
        b.appendChild(h("i", { class: "dot" + (live ? " on" : "") }));   // every tab keeps the dot's room, so none jumps
        tabs.appendChild(b);
      });
      tabs.appendChild(lightChk);
      tabs.appendChild(importB);
      if (pickedVoice || aiVoice) tabs.appendChild(exportB);   // once a voice is on
    }
    function head(ic, title, extra, end) {
      return h("div", { class: "hd" }, [h("span", { class: "ic" }, [icon(ic)]), h("b", { text: title })].concat(extra || [], [h("span", { class: "sp" })], end || []));
    }
    function fold(key, label, kids) {
      var open = !!voiceFold[key];
      var b = h("button", { type: "button", class: "ob-fold", "aria-expanded": open ? "true" : "false", onclick: function () { voiceFold[key] = !open; drawBody(); } },
        [icon("chev"), h("span", { text: label })]);
      return [b].concat(open ? kids : []);
    }
    function pick(v) {
      if (pickedVoice === v && !voicePaused.fx) pickedVoice = null;
      else { if (pickedVoice !== v) voiceOnTop = {}; pickedVoice = v; fxLast = v; voicePaused.fx = false; evOn = null; }
      closeLive();
      drawAll();
      if (pickedVoice) toast("Voice changer: " + v, "In the app your mic sounds like this, live. Save it as a voice combo and Live controls plays your sounds in it too.", true);
    }
    // (voicetiles.py _paint_library) a card is one row: picture, name over what it does, then
    // Hear it, Edit voice and the star
    function tool(ic, label, fn) {
      return h("button", { type: "button", class: "tool", "aria-label": label, title: label, onclick: function (e) { e.stopPropagation(); fn(); } }, [icon(ic, "s")]);
    }
    function tile(o) {
      return h("div", { class: "ob-voice" + (o.cls ? " " + o.cls : ""), role: "button", tabindex: "0", title: o.tip || null, "aria-pressed": o.on ? "true" : "false", onclick: o.fn,
        onkeydown: function (e) { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); o.fn(); } } },
        [o.pic, h("span", { class: "tx" }, [h("span", { class: "nm", text: o.name }), o.detail ? h("small", { text: o.detail }) : null])].concat(
          o.hear ? [tool("play", "Hear it (only you)", o.hear), tool("sliders", "Edit voice", o.tune)] : [], [o.star || null]));
    }
    function star(store, v) {
      return h("button", { type: "button", class: "star" + (store[v] ? " on" : ""), "aria-label": store[v] ? "Remove from favorites" : "Add to favorites", title: store[v] ? "Remove from favorites" : "Add to favorites",
        onclick: function (e) { e.stopPropagation(); store[v] = !store[v]; drawBody(); } }, [icon(store[v] ? "star_filled" : "star", "s")]);
    }
    function grid(kids) { return h("div", { class: "ob-voices" }, kids); }
    function card(v) {
      return tile({ name: v, on: pickedVoice === v, detail: (PRESETS[v] || {}).d, star: star(voiceFavs, v), fn: function () { pick(v); },
        hear: function () { tryIt("Hearing " + v + " on a sample or your own voice"); }, tune: function () { if (!fxLive() || pickedVoice !== v) pick(v); editVoice(); },
        pic: h("img", { src: "demo/voices/" + voicePic(v) + ".webp", alt: "", width: "96", height: "96" }) });
    }
    function plusTile(name, detail, fn, tip) { return tile({ name: name, detail: detail, fn: fn, tip: tip, cls: "plus", pic: icon("plus", "bigplus") }); }
    function makeTile() {
      return plusTile("Make your own voice", "No effects", function () { pickedVoice = "My own mix"; voicePaused.fx = false; evOn = null; drawAll(); editVoice(); });
    }
    function dieTile(pool) {
      return tile({ name: "Random voice", detail: "One of the voices shown", cls: "die", tip: "Turns on one of the voices shown here, picked at random. Click again for another.", pic: h("img", { src: "demo/voices/random.webp", alt: "" }),
        fn: function () { var left = pool.filter(function (v) { return v !== pickedVoice; }); if (left.length) pick(left[Math.floor(Math.random() * left.length)]); } });
    }
    // which voices show (voice/groupbar.py): a search box with Cards / List after it, the
    // groups as buttons over the cards or down the side of a list; a narrow window gets a
    // dropdown of them instead
    function groupBar(names, cur, setCur, q, setQ, place) {
      var now = names.filter(function (g) { return g[0] === cur; })[0] || names[0];
      var pickBtn = dd(btn("ob-vpick", now[1], GROUP_ICONS[now[0]] || "sounds", null, { title: "Which voices show", "aria-haspopup": "menu" }));
      pickBtn.addEventListener("click", function () {
        menuAt(pickBtn, names.map(function (g) { return { t: g[1] + "  ·  " + g[2], icon: GROUP_ICONS[g[0]] || "sounds", tick: cur === g[0], fn: function () { setCur(g[0]); drawBody(); } }; }));
      });
      var find = h("input", { type: "search", placeholder: place, "aria-label": place, value: q, maxlength: "40" });
      find.addEventListener("input", function () {
        setQ(find.value);
        var at = find.selectionStart;
        drawBody();
        var f2 = body.querySelector(".ob-vfind input");
        if (f2) { f2.focus(); f2.setSelectionRange(at, at); }
      });
      return h("div", { class: "ob-vchips" }, [pickBtn, h("label", { class: "field ob-vfind" }, [icon("search", "s"), find]),
        viewToggle(function () { return voiceList; }, function (l) { voiceList = l; drawBody(); })]);
    }
    function library(names, cur, setCur, grids) {
      return h("div", { class: "ob-vlib" + (voiceList ? " list" : "") }, [h("div", { class: "ob-vfilt" }, names.map(function (g) {
        return h("button", { type: "button", class: "chip", "aria-pressed": cur === g[0] ? "true" : "false", text: g[1], onclick: function () { setCur(g[0]); drawBody(); } });
      })), grids]);
    }
    function drawChanger() {
      var sw = bigSwitch(fxLive(), "Voice changer", function () { if (fxLive()) { pickedVoice = null; drawAll(); } else pick(pickedVoice || fxLast); });
      var favNames = Object.keys(voiceFavs).filter(function (v) { return voiceFavs[v]; });
      var total = VGROUPS.reduce(function (s, g) { return s + g[2].length; }, 0);
      var names = [["", "All", total + 1], ["favs", "Favorites", favNames.length]].concat(VGROUPS.map(function (g) { return [g[0], g[1], g[2].length]; }), [["mine", "Mine", 1]]);
      body.append(head("voice", "Voice changer", [sw]), groupBar(names, voiceGroup, function (k) { voiceGroup = k; }, voiceFind, function (v) { voiceFind = v; }, "Search voices"));
      var q = voiceFind.trim().toLowerCase();
      function hit(v) { return !q || v.toLowerCase().indexOf(q) >= 0; }
      var grids = h("div", { class: "ob-vgroups" }), any = false, shown = [];
      if (voiceGroup === "favs") {
        var favs = favNames.filter(hit);
        any = favs.length > 0;
        grids.appendChild(any ? grid(favs.map(card).concat(!q && favs.length >= 2 ? [dieTile(favs)] : []))
          : h("div", { class: "ob-none", text: q ? "No favorite voices match “" + voiceFind.trim() + "”." : "No favorites yet. Click the star in a voice's corner to keep it here." }));
      } else {
        VGROUPS.forEach(function (g) {
          if (voiceGroup && voiceGroup !== g[0]) return;
          var vs = g[2].filter(hit);
          if (!vs.length) return;
          any = true; shown = shown.concat(vs);
          if (!voiceGroup) grids.appendChild(h("div", { class: "ob-vgroup", text: g[1] }));
          grids.appendChild(grid(vs.map(card).concat(voiceGroup && !q && vs.length >= 2 ? [dieTile(vs)] : [])));
        });
        if ((!voiceGroup || voiceGroup === "mine") && !q) {   // Mine, first: your own mix, the die, Describe a voice
          any = true;
          var mine = [makeTile()].concat(voiceGroup ? [] : [dieTile(shown)], [tile({ name: "Describe a voice", detail: "An AI makes it", pic: icon("speech", "bigplus"),
            tip: "Say what it should sound like and an AI service you have a key for picks the effects", fn: function () { tryIt("Describing a voice for an AI to make"); } })]);
          grids.prepend.apply(grids, (voiceGroup ? [] : [h("div", { class: "ob-vgroup", text: "Mine" })]).concat([grid(mine)]));
        }
        if (!any) grids.appendChild(h("div", { class: "ob-none", text: "No voices match “" + voiceFind.trim() + "”." }));
      }
      body.appendChild(library(names, voiceGroup, function (k) { voiceGroup = k; }, grids));
    }
    function installBox(pic, text, label, fn, folder) {
      return h("div", { class: "ob-install" }, [pic, h("div", null, [h("p", { class: "hint", text: text }),
        h("div", { class: "r" }, [btn("acc ob-glow", label, "plus", fn),
          folder ? btn("flat icon", null, "folder", fn, { "aria-label": "Open the folder", title: "Open the folder" }) : null])])]);
    }
    function pickAi(v) {
      if (aiVoice === v.n && !voicePaused.ai) aiVoice = null;
      else { aiVoice = v.n; voicePaused.ai = false; }
      drawAll();
      if (aiVoice) toast("AI voice: " + v.n, "In the app you talk and others hear this voice: your words and tone, live on your PC.", true);
    }
    function aiCard(v) {
      return tile({ name: v.n, on: aiVoice === v.n, detail: v.d, star: star(aiFavs, v.n), fn: function () { pickAi(v); },
        hear: function () { tryIt("Hearing " + v.n); }, tune: function () { tryIt("The full Edit voice window, on an AI voice"); }, pic: h("img", { src: "demo/ai/" + v.id + ".webp", alt: "", loading: "lazy" }) });
    }
    function drawAi() {
      var custom = btn("", "Custom voices", "speech", function () { tryIt("Your own voices: a TTS server on your PC, or Piper voice packs"); }, { title: "Your own voices: a TTS server on your PC (Kokoro, AllTalk…) or Piper voice packs" });
      var sw = bigSwitch(aiLive(), "AI voices", function () {
        if (!aiInstalled) return tryIt("AI voices: a one-time install first");
        if (aiLive()) { aiVoice = null; drawAll(); } else pickAi(VD.ai[0]);
      });
      body.append(head("wave", "AI voices", [sw], [custom]));
      var opts = [h("div", { class: "r" }, [h("span", { text: "If the AI voice stops" }),
        h("span", { class: "sel" }, [h("select", { "aria-label": "If the AI voice stops" }, ["A built-in voice (still hides yours)", "My real voice", "Silence"].map(function (o) { return h("option", { text: o }); }))])])];
      if (!aiInstalled) {
        body.append(installBox(h("img", { class: "bun", src: "demo/ai/bun-robot.webp", alt: "" }), "AI voices need a one-time install first: about 65 MB (the voice model and its runtime).", "Install AI voices", function () {
          aiInstalled = true; drawBody();
          toast("Installed, for show", "In the app this is a one-time install of about 65 MB. Here the voices are ready right away.", true);
        }));
      } else {
        var favNames = VD.ai.filter(function (v) { return aiFavs[v.n]; });
        var names = [["", "All", VD.ai.length + 1], ["favs", "Favorites", favNames.length]].concat(AI_KINDS.map(function (k) {
          return [k[0], k[1], VD.ai.filter(function (v) { return v.k === k[0]; }).length];
        }), [[AI_MINE[0], AI_MINE[1], 1]]);
        body.append(groupBar(names, aiGroup, function (k) { aiGroup = k; }, aiFind, function (v) { aiFind = v; }, "Search AI voices"));
        var q = aiFind.trim().toLowerCase(), grids = h("div", { class: "ob-vgroups" }), any = false;
        var hit = function (v) { return !q || v.n.toLowerCase().indexOf(q) >= 0; };
        if (aiGroup === "favs") {
          var f = favNames.filter(hit); any = f.length > 0;
          grids.appendChild(any ? grid(f.map(aiCard)) : h("div", { class: "ob-none", text: q ? "No favorite voices match “" + aiFind.trim() + "”." : "No favorites yet. Click the star in a voice's corner to keep it here." }));
        } else {
          AI_KINDS.forEach(function (k) {
            if (aiGroup && aiGroup !== k[0]) return;
            var vs = VD.ai.filter(function (v) { return v.k === k[0] && hit(v); });
            if (!vs.length) return;
            any = true;
            if (!aiGroup) grids.appendChild(h("div", { class: "ob-vgroup", text: k[1] }));
            grids.appendChild(grid(vs.map(aiCard)));
          });
          if ((!aiGroup || aiGroup === AI_MINE[0]) && !q) {   // Make your own voice: the last card, under Mine
            any = true;
            if (!aiGroup) grids.appendChild(h("div", { class: "ob-vgroup", text: AI_MINE[1] }));
            grids.appendChild(grid([plusTile("Make your own voice", "From your voice or a mix", function () { tryIt("Blending two voices into your own"); }, "Blend two voices and set how deep and how high it is")]));
          }
          if (!any) grids.appendChild(h("div", { class: "ob-none", text: "No voices match “" + aiFind.trim() + "”." }));
        }
        body.appendChild(library(names, aiGroup, function (k) { aiGroup = k; }, grids));
        opts.push(h("div", { class: "r" }, [btn("", "Update AI voices", null, function () { tryIt("Updating AI voices"); }, { title: "Runs its install again (and fetches the voice model if it's missing)." }),
          btn("", "Remove AI voices", null, function () { aiInstalled = false; aiVoice = null; voicePaused.ai = false; drawAll(); }, { title: "Deletes the add-on, its voice model and its Python environment from this PC. Get it again any time." })]));
      }
      body.append.apply(body, fold("ai", "More options", opts));
    }
    function drawLang() {
      var s = h("select", { "aria-label": "Speak in", onchange: function () { voiceLang = s.value; tryIt("Speaking " + s.value + " in your call"); } });
      LANGS.forEach(function (l) { s.appendChild(h("option", { text: l, selected: l === voiceLang })); });
      body.append(head("browser", "Speak another language"),
        installBox(h("img", { class: "globe", src: "demo/globe.webp", alt: "" }), "Speaking another language needs speech recognition installed first (runs on this PC; what you say never leaves it).",
          "Install speech recognition", function () { tryIt("Speaking another language"); }, true));
      body.append.apply(body, fold("lang", "More options", [h("div", { class: "r" }, [h("span", { text: "Speak in" }), h("span", { class: "sel" }, [s])])]));
      body.append(h("b", { text: "What the voice said" }),
        voiceSaid.length ? h("div", { class: "ob-lines" }, voiceSaid.slice(0, 6).map(function (l) { return h("div", null, [h("small", { text: "You typed" }), l]); }))
          : h("div", { class: "hint", style: "padding:6px 12px", text: "Nothing yet. Lines show up here as they're spoken." }));
    }
    function saveCombo() {
      var now = [pickedVoice, aiVoice].filter(Boolean);
      if (!now.length) return toast("Nothing's on yet", "Nothing is on: turn on a voice changer voice, an AI voice or a language first.");
      var name = h("input", { value: now.join(" + ").slice(0, 32), maxlength: "32", "aria-label": "Name" });
      dialog("Save what's on", [h("label", { class: "field" }, [name])], [{ t: "Cancel", fn: function () {} }, { t: "Save", acc: true, fn: function () {
        var n = name.value.trim().slice(0, 32);
        if (!n) return false;
        SETUPS = SETUPS.filter(function (s) { return s.name !== n; }).concat([{ name: n, voice: pickedVoice, ai: aiVoice }]);
        drawAll();
        toast("Saved “" + n + "”", "It's in Live controls now too: the 1x button by the player puts it on your sounds.");
      } }]);
      setTimeout(function () { name.focus(); name.select(); }, 0);
    }
    // Voice combos (voicesetupsbar.py): a card each, what's in it spelled out, then a + card
    function drawCombos() {
      var share = btn("ob-vcat", "Share", "upload", function () {
        menuAt(share, SETUPS.map(function (s) { return { t: s.name, icon: "upload", fn: function () { tryIt("Sharing a voice combo: to the store for everyone, or as a code for a friend"); } }; }));
      }, { title: "Share one of your voice combos: to the store for everyone, or as a code to send a friend" });
      body.append(head("shuffle", "Voice combos", null, [btn("ob-vcat", "Import a code", "download", function () { tryIt("Importing a voice someone shared as a code"); }, { title: "Add a voice someone sent you as a code (it starts with “OB”)" }), share]),
        h("p", { class: "hint", text: "One click turns a whole combo on: its voice changer voice, AI voice and language." }));
      var flow = h("div", { class: "ob-combos" });
      SETUPS.forEach(function (s) {
        var parts = [];
        if (s.voice) parts.push(h("span", { class: "pt" }, [h("img", { src: "demo/voices/" + voicePic(s.voice) + ".webp", alt: "" }), h("span", { text: "Voice changer: " + s.voice })]));
        if (s.ai) parts.push(h("span", { class: "pt" }, [icon("wave", "s"), h("span", { text: "AI voice: " + s.ai })]));
        flow.appendChild(h("button", { type: "button", class: "ob-combo", title: "Click to turn it all on; right-click to delete it.",
          onclick: function () { pickedVoice = s.voice || null; aiVoice = s.ai || null; voicePaused = {}; evOn = null; drawAll(); toast("“" + s.name + "” is on.", "One click turned the whole combo on. In the app your mic sounds like this, live.", true); },
          oncontextmenu: function (e) {
            e.preventDefault();
            menu(e.clientX, e.clientY, [
              { t: "Rename", icon: "edit", fn: function () {
                var name = h("input", { value: s.name, maxlength: "32", "aria-label": "New name:" });
                dialog("Rename", [h("label", { class: "field" }, [name])], [{ t: "Cancel", fn: function () {} }, { t: "OK", acc: true, fn: function () { var n = name.value.trim().slice(0, 32); if (!n) return false; s.name = n; drawAll(); } }]);
              } },
              { t: "Copy share code", icon: "copy", fn: function () { tryIt("Sharing a combo with a code"); } },
              { t: "Share to the store…", icon: "upload", fn: function () { tryIt("Sharing a combo with everyone"); } },
              "-",
              { t: "Delete", icon: "trash", fn: function () {
                SETUPS.splice(SETUPS.indexOf(s), 1);
                Object.keys(LIVE).forEach(function (k) { if (LIVE[k].setup === s.name) { LIVE[k].setup = ""; paintLive(k); } });
                drawAll();
              } }]);
          } }, [h("b", { text: s.name })].concat(parts)));
      });
      flow.appendChild(h("button", { type: "button", class: "ob-combo ob-comboadd", onclick: saveCombo,
        title: "Keep the voice changer voice, AI voice and language you have on now under a name: one click turns them all on again, and you can put it on sounds (Edit sound → Effects → Voice)" }, [icon("plus", "bigplus"), h("span", { text: "Save what's on" })]));
      body.appendChild(flow);
    }
    function drawBody() {
      body.replaceChildren();
      if (voiceTab === "fx") drawChanger(); else if (voiceTab === "ai") drawAi(); else if (voiceTab === "speak") drawLang(); else drawCombos();
    }
    // each voice that's on has a bar under the cards, on every tab (voicebar.py, VoicePanel._barred):
    // picture, name and kind, pause and stop, then Effects and Edit voice
    function voiceBar(key, pic, name, kind, buttons) {
      var paused = !!voicePaused[key];
      return h("div", { class: "ob-picked" + (paused ? " paused" : "") }, [pic, h("b", { text: name }), h("span", { class: "kind ob-hide-s", text: kind }),
        btn("icon", null, paused ? "play" : "pause", function () { voicePaused[key] = !paused; drawAll(); }, { "aria-label": "Pause this voice (click again to bring it back)", title: "Pause this voice (click again to bring it back)" }),
        btn("icon", null, "stop", function () {
          if (key === "fx") pickedVoice = null; else aiVoice = null;
          voicePaused[key] = false; drawAll();
        }, { "aria-label": "Turn this voice off (Voices ON won't bring it back)", title: "Turn this voice off (Voices ON won't bring it back)" })].concat(buttons));
    }
    function effectsBtn() {
      var n = Object.keys(voiceOnTop).length;
      var fx = btn("", n ? "Effects  ·  " + n : "Effects", "sounds", function () { openEffects(fx); }, { "aria-haspopup": "dialog", title: "Rain, a crowd, an echo or sounds from your board, on top of any voice" });
      return fx;
    }
    function drawPicked() {
      var kids = [];
      // Save what's on, over the bars while there's more than one voice to keep together
      if (fxLive() && aiLive()) kids.push(h("div", { class: "ob-saverow" }, [btn("", "Save what's on", "plus", saveCombo, { title: "Keep the voice changer voice, AI voice and language you have on now under a name: one click turns them all on again, and you can put it on sounds (Edit sound → Effects → Voice)" })]));
      if (pickedVoice) {
        var n = voiceCount();
        kids.push(voiceBar("fx", h("img", { src: "demo/voices/" + voicePic(pickedVoice) + ".webp", alt: "" }), pickedVoice, "(Voice changer)",
          [effectsBtn(), btn("", n ? "Edit voice  ·  " + n + " on" : "Edit voice", "sliders", editVoice)]));
      }
      if (aiVoice) {
        var av = VD.ai.filter(function (v) { return v.n === aiVoice; })[0];
        kids.push(voiceBar("ai", h("img", { src: "demo/ai/" + (av ? av.id : "bear") + ".webp", alt: "" }), aiVoice, "(AI voice)",
          [effectsBtn(), btn("", "Edit voice", "sliders", function () { tryIt("The full Edit voice window, on an AI voice"); })]));
      }
      picked.replaceChildren.apply(picked, kids);
      picked.hidden = !kids.length;
    }
    // the Effects pop-up (effectspopup.py): what's on, with a slider, then Background sounds and Add an effect
    function openEffects(anchor) {
      if (R.pop && R.pop.anchor === anchor) return closeLive();
      closeLive(); closeMenu();
      var el = h("div", { class: "ob-lpop ob-fxpop", role: "dialog", "aria-label": "Effects" });
      function changed() {
        drawPicked();   // (its button's count: a new button, so the pop-up goes with it)
        var fresh = picked.querySelector('[aria-haspopup="dialog"]');
        if (fresh) { anchor = fresh; R.pop.anchor = fresh; fresh.setAttribute("aria-expanded", "true"); }
        draw();
      }
      function add(n) { return btn("", n, "plus", function () { voiceOnTop[n] = 50; tryIt("“" + n + "” on top of your voice"); changed(); }, { "aria-label": "Add " + n }); }
      function draw() {
        var on = Object.keys(voiceOnTop).map(function (n) {
          var r = h("input", { type: "range", min: "0", max: "100", value: String(voiceOnTop[n]), "aria-label": n });
          setRange(r);
          r.addEventListener("input", function () { voiceOnTop[n] = +r.value; setRange(r); });
          return h("div", { class: "fxon" }, [h("span", { text: n }), r, btn("icon ob-x", null, "close", function () { delete voiceOnTop[n]; changed(); }, { "aria-label": "Take “" + n + "” off", title: "Take “" + n + "” off" })]);
        });
        var backs = BACKGROUNDS.filter(function (n) { return !voiceOnTop[n]; }).map(function (n) {
          var b = add(n);
          b.appendChild(h("span", { class: "chipplay", role: "button", "aria-label": "Hear " + n + " (only you)", title: "Hear " + n + " (only you)", onclick: function (e) { e.stopPropagation(); tryIt("Hearing " + n + " (only you)"); } }, [icon("play", "s")]));
          return b;
        });
        if (!voiceOnTop["A sound from my board"]) backs.push(add("A sound from my board"));
        var extras = ON_TOP.filter(function (n) { return !voiceOnTop[n]; }).map(add);
        el.replaceChildren.apply(el, [h("b", { class: "tt", text: "Effects" }), h("div", { class: "hint", text: "On top of your voice, until you pick another voice." })].concat(on,
          backs.length ? [h("b", { text: "Background sounds" }), h("div", { class: "fxchips" }, backs)] : [],
          extras.length ? [h("b", { text: "Add an effect" }), h("div", { class: "fxchips" }, extras)] : [],
          [h("div", { class: "fxchips" }, (on.length ? [btn("flat", "Reset effects", "reload", function () { voiceOnTop = {}; changed(); })] : []).concat([btn("flat", "Advanced: Edit voice", "sliders", function () { closeLive(); editVoice(); })]))]));
        var box = root.getBoundingClientRect(), a = anchor.getBoundingClientRect();
        var x = Math.max(8, Math.min(a.left - box.left, box.width - el.offsetWidth - 8));
        var y = a.top - box.top - el.offsetHeight - 6;
        if (y < 8) y = a.bottom - box.top + 6;
        el.style.left = x + "px"; el.style.top = Math.max(8, Math.min(y, box.height - el.offsetHeight - 8)) + "px";
      }
      root.appendChild(el);
      R.pop = { el: el, anchor: anchor };
      anchor.setAttribute("aria-expanded", "true");
      draw();
      did("voice-effects");
    }
    function paramText(p, v) {
      v = Math.round(v * 1000) / 1000;
      if (p.u) return (p.lo < 0 && v > 0 ? "+" : "") + v + p.u;
      if (p.hi <= 1 && p.lo >= 0) return Math.round(v * 100) + "%";
      return (p.lo < 0 && v > 0 ? "+" : "") + v;
    }
    // Edit voice (voicefxpanel.py, voiceadvanced.py): its own window in the app. Simple and
    // Advanced both list the effects in this voice (Advanced numbers them, in the order they
    // run); a click on one shows its settings below; Add effect opens the effect library,
    // which the window starts with open.
    function editVoice() {
      var preset = PRESETS[pickedVoice] || { fx: {} }, adv = false, lib = true, sel = "", libFind = "", libCat = "", more = false;
      if (!evOn || evOn.voice !== pickedVoice) evOn = { voice: pickedVoice, on: presetOn(pickedVoice) };
      if (!evOn.list) evOn.list = Object.keys(preset.fx).filter(function (t) { return t !== "backdrop" && VD.cards[t]; });
      var tabsEl = h("div", { class: "ob-evtabs", role: "tablist" }), pageEl = h("div", { class: "ob-evpage ob-scroll" });
      function title(t) { return t === "pitch" ? "Pitch" : VD.cards[t].n; }
      function slider(p, val) {
        var r = h("input", { type: "range", min: String(p.lo), max: String(p.hi), step: String(p.st || (p.hi - p.lo) / 100), value: String(val === undefined ? p.v : val), "aria-label": p.n });
        var valEl = h("b", { class: "v" });
        function show() { valEl.textContent = paramText(p, +r.value); setRange(r); }
        r.addEventListener("input", show);
        r.addEventListener("change", function () { tryIt("Building your own voice"); });
        show();
        return h("div", { class: "sl" }, [h("div", { class: "t" }, [h("span", { text: p.n }), valEl]), r, p.e && (p.e[0] || p.e[1]) ? h("div", { class: "ends" }, [h("span", { text: p.e[0] }), h("span", { text: p.e[1] })]) : null]);
      }
      function settings() {
        if (!sel) return h("div", { class: "ob-evcard ob-evnone", text: "Select an effect to change its settings." });
        var c = VD.cards[sel], cfg = preset.fx[sel] || {}, on = sel === "pitch" || evOn.on[sel] !== false;
        var sw = h("button", { type: "button", class: "sw", role: "switch", "aria-checked": on ? "true" : "false", "aria-label": "Turn " + title(sel) + " on or off",
          onclick: function () { if (sel === "pitch") return; evOn.on[sel] = !on; draw(); drawPicked(); } });
        var ps = c.p.slice(0, more ? c.p.length : 2);
        return h("div", { class: "ob-evcard ob-fxcard" }, [h("div", { class: "hd2" }, [h("b", { text: title(sel) }), sw]), h("div", { class: "hint", text: c.d }),
          h("div", { class: "sls" }, ps.map(function (p) { return slider(p, cfg[p.k]); })),
          c.p.length > 2 ? dd(btn("", "More settings (" + (c.p.length - 2) + ")", "sliders", function () { more = !more; draw(); })) : null,
          btn("", "Remove effect", "trash", function () { evOn.list.splice(evOn.list.indexOf(sel), 1); delete evOn.on[sel]; sel = ""; draw(); drawPicked(); })]);
      }
      function library() {
        var all = Object.keys(VD.cards);
        var cat = libCat ? (VD.tabs.filter(function (g) { return g[0] === libCat; })[0] || [0, []])[1] : null;
        var q = libFind.toLowerCase(), shown = all.filter(function (t) { return (!cat || cat.indexOf(t) >= 0) && (!q || VD.cards[t].n.toLowerCase().indexOf(q) >= 0); });
        var find = h("input", { type: "search", placeholder: "Search effects", "aria-label": "Search effects", value: libFind });
        find.addEventListener("input", function () { libFind = find.value; var pos = find.selectionStart; draw(); var f = pageEl.querySelector(".ob-evlib input"); if (f) { f.focus(); f.setSelectionRange(pos, pos); } });
        var cats = h("select", { "aria-label": "Category", onchange: function () { libCat = cats.value; draw(); } },
          [h("option", { value: "", text: "All categories", selected: !libCat })].concat(VD.tabs.map(function (g) { return h("option", { value: g[0], text: g[0], selected: libCat === g[0] }); })));
        return h("div", { class: "ob-evcard ob-evlib" }, [h("div", { class: "hd2" }, [h("b", { text: "Effect library" }), h("span", { class: "hint", text: all.length + " effects" })]),
          h("div", { class: "frow" }, [h("label", { class: "field" }, [find]), h("span", { class: "sel" }, [cats])]),
          h("div", { class: "grid" }, shown.map(function (t) {
            return h("button", { type: "button", class: "ob-evadd", title: VD.cards[t].d, onclick: function () { if (evOn.list.indexOf(t) < 0) { evOn.list.push(t); evOn.on[t] = true; } sel = t; more = false; lib = false; draw(); drawPicked(); } },
              [h("span", { text: title(t) }), icon("plus", "s")]);
          }))]);
      }
      function draw() {
        tabsEl.replaceChildren();
        [["Simple", false], ["Advanced", true]].forEach(function (x) {
          tabsEl.appendChild(h("button", { type: "button", role: "tab", "aria-selected": adv === x[1] ? "true" : "false", onclick: function () { adv = x[1]; draw(); }, text: x[0] }));
        });
        var n = evOn.list.length;
        var head = h("div", { class: "ob-evyours" }, [h("b", { text: "Your effects" }), h("span", { class: "hint", text: n + " in this voice" }), h("span", { class: "sp" }),
          lib ? btn("acc", "Close library", null, function () { lib = false; draw(); }) : btn("", "Add effect", "plus", function () { lib = true; draw(); })]);
        var rows = evOn.list.map(function (t, i) {
          return h("button", { type: "button", class: "ob-evrow" + (sel === t ? " cur" : "") + (t !== "pitch" && evOn.on[t] === false ? " off" : ""), "aria-pressed": sel === t ? "true" : "false",
            onclick: function () { sel = sel === t ? "" : t; more = false; draw(); } }, [icon(VD.cards[t].i, "s"), h("span", { text: (adv ? i + 1 + " · " : "") + title(t) })]);
        });
        var list = h("div", { class: "ob-evcard ob-evlist" }, [h("b", { text: adv ? "Processing order" : "In this voice" })].concat(rows,
          adv ? [h("div", { class: "hint", text: "Effects run from top to bottom. Drag them to change the order. Voices you mix in play on top of yours." })] : []));
        pageEl.replaceChildren.apply(pageEl, [head, lib ? library() : null, list, settings()].filter(Boolean));
      }
      draw();
      var d = dialog("Edit voice", [
        h("div", { class: "ob-evhead" }, [h("img", { src: "demo/voices/" + voicePic(pickedVoice || "My own mix") + ".webp", alt: "" }), h("span", { class: "nm", text: pickedVoice || "My own mix" }), h("span", { class: "sp" }),
          h("span", { text: "Voice changer" }), bigSwitch(fxLive(), "Voice changer", function () { tryIt("Switching the voice changer from here"); }), h("span", { class: "hint", text: "60 ms delay" })]),
        h("div", { class: "ob-evtest" }, [btn("acc", "Test voice", "ear", function () { tryIt("Hearing this voice in your headphones"); }, { title: "You hear this voice in your headphones. Nobody else hears your mic until you stop." }),
          btn("", "Hear original", null, function () { tryIt("Hearing your own voice, untouched, to compare"); })]),
        h("div", { class: "ob-evtop" }, [btn("", "Randomize", "shuffle", function () { tryIt("Randomize: a new voice every click"); }),
          btn("", "Mix in a voice", "shuffle", function () { tryIt("Mixing another voice into this one"); }),
          btn("", "Copy share code", "copy", function () { tryIt("Sharing a voice as a code"); }, { disabled: true, title: "Change something first: a voice from the list shares by its name" }),
          btn("", "Import a code", "plus", function () { tryIt("Importing a voice someone shared"); })]),
        tabsEl, pageEl
      ], [{ t: "Undo", fn: function () { return false; } }, { t: "Redo", fn: function () { return false; } },
        { t: "Reset", fn: function () { evOn = null; d.close(); editVoice(); drawPicked(); return false; } },
        { t: "Save as a voice", fn: function () { tryIt("Saving your own voice"); return false; } },
        { t: "Done", acc: true, fn: function () {} }]);
      d.el.classList.add("ob-editv");
      d.el.querySelector("h3").remove();   // the app's has its name in the title bar only
      var fb = d.el.querySelectorAll(".foot .btn");
      fb[0].disabled = true; fb[1].disabled = true;
      fb[2].prepend(icon("reload", "s")); fb[2].classList.add("ob-evreset"); fb[3].prepend(icon("plus", "s"));
      did("voice-edit");
    }
    function drawStrip() {      // the Voice tab's own bar: the Voices switch, Record, Reset, your mic
      var on = voicesLive(), row1 = h("div", { class: "row1" });
      if (!on) row1.appendChild(h("span", { class: "hint st", title: "Pick a voice to turn one on" }, [icon("ear", "s"), h("span", { text: "Mic unchanged" })]));
      row1.hidden = !row1.children.length;
      strip.replaceChildren(row1,
        h("div", { class: "row2" }, [h("span", { class: "vlbl", text: "Voices" }),
          bigSwitch(on, "Voices on or off", function () {
            if (on) { if (pickedVoice) voicePaused.fx = true; if (aiVoice) voicePaused.ai = true; drawAll(); }
            else if (voicePaused.fx || voicePaused.ai) { voicePaused.fx = false; voicePaused.ai = false; drawAll(); }
            else tryIt("Voices ON: the voices you had on come back");
          }, false),
          btn("ob-recv", "Record", "record", function () { tryIt("Recording your voice as others hear it"); }, { title: "Record your voice as others hear it" }),
          btn("", "Reset", "reload", function () { pickedVoice = null; aiVoice = null; voiceOnTop = {}; voicePaused.fx = false; voicePaused.ai = false; evOn = null; drawAll(); }, { title: "Turn every voice off and forget them, for a fresh start" }),
          icon("mic", "s"), h("span", { class: "ob-meter" }, [h("i")])]));
    }
    drawAll();
    return h("div", { class: "ob-page" }, [
      h("div", { class: "ob-bar ob-say" }, [h("button", { type: "button", class: "btn flat ob-reader", "aria-label": "Read by: Windows default",
          title: "Windows default reads what you type (an AI voice or the voice changer, when one is on, changes it too). Click to pick another voice.",
          onclick: function () { tryIt("Picking the voice that reads what you type"); } }, [icon("speech", "s"), h("span", { class: "ob-hide-m", text: "Read by:" }), h("span", { class: "ob-hide-s", text: "Windows default" })]), h("label", { class: "field" }, [say,
          h("button", { type: "button", class: "ob-infield", "aria-label": "Lines you've said", title: "Lines you've said", onclick: function () { tryIt("Saying a line again from your history"); } }, [icon("history", "s")]),
          h("button", { type: "button", class: "ob-infield", "aria-label": "Long text", title: "Long text", onclick: function () { tryIt("Saying a long text, line by line"); } }, [icon("expand", "s")])]),
        btn("", "Say", null, speak),
        btn("ob-hide-s", "Save as sound", "plus", function () { tryIt("Saving a spoken line as a pad"); }),
        btn("", "Stop", null, function () { if (window.speechSynthesis) speechSynthesis.cancel(); })]),
      h("div", { class: "ob-scroll ob-vscroll" }, [
        h("div", { class: "ob-vtabrow" }, [tabs]),
        h("hr", { class: "ob-vline" }), body]),
      picked, strip
    ]);
  }

  // ------------------------------------------------------------------ Community (the store)
  // The Community tab (ui/storetab.py): sounds and voices people share, voted on. Bun in
  // his headphones over it, then a row per sound: its picture (an emoji on its category's
  // colour), play, who shared it, its category, when, the votes, add, report. Hear one or
  // add it to your pads for real; sharing and reporting need the app.
  var CATS = ["memes", "reactions", "games", "movies", "tv", "music", "sports", "viral", "pranks", "politics", "streamer", "esports", "podcast", "spooky"];
  var CAT_NAMES = { memes: "Memes", reactions: "Reactions", games: "Games", movies: "Movies", tv: "TV", music: "Music", sports: "Sports", viral: "Viral",
    pranks: "Pranks", politics: "Politics", streamer: "Streaming", esports: "Esports", podcast: "Podcast", spooky: "Spooky" };
  var STORE = [
    { sfx: "boom", name: "Vine boom (extra bass)", by: "by bassboi", tags: "meme, boom", up: 4210, down: 38, cat: "memes", art: "💥", days: 3 },
    { sfx: "horn", name: "MLG air horn", by: "by Onion Board", tags: "meme, horn", up: 3870, down: 52, cat: "memes", art: "📯", days: 41 },
    { sfx: "buzzer", name: "Wrong answer", by: "Shared by a player", tags: "game show", up: 2950, down: 21, cat: "reactions", art: "❌", days: 12 },
    { sfx: "trombone", name: "Sad trombone", by: "by Onion Board", tags: "fail, comedy", up: 2410, down: 17, cat: "reactions", art: "😢", days: 60 },
    { sfx: "rimshot", name: "Ba dum tss", by: "by jokester", tags: "drum, joke", up: 1980, down: 30, cat: "reactions", art: "🥁", days: 8 },
    { sfx: "coin", name: "Coin pickup", by: "Shared by a player", tags: "retro, game", up: 1630, down: 9, cat: "games", art: "🪙", days: 1 },
    { sfx: "laser", name: "Laser zap", by: "by pewpew", tags: "sci-fi", up: 1120, down: 14, cat: "games", art: "⚡", days: 19 },
    { sfx: "drop", name: "Bass drop", by: "by dj_onion", tags: "music, drop", up: 980, down: 22, cat: "music", art: "🔊", days: 5 },
    { sfx: "clap", name: "Crowd applause", by: "Shared by a player", tags: "crowd", up: 870, down: 4, cat: "sports", art: "👏", days: 27 },
    { sfx: "ring", name: "Stream alert ding", by: "by Onion Board", tags: "alert, stream", up: 640, down: 3, cat: "streamer", art: "🔔", days: 2 },
    { sfx: "squeak", name: "Tiny squeak", by: "Shared by a player", tags: "prank, mouse", up: 520, down: 11, cat: "pranks", art: "🐭", days: 6 },
    { sfx: "hoot", name: "Owl at night", by: "by Hoot", tags: "animal, spooky", up: 410, down: 2, cat: "spooky", art: "🦉", days: 14 }
  ];
  var SHARED_VOICES = [
    { name: "Raid boss", about: "Deep and growly", kind: "Voice changer", art: "😈", hue: 52, up: 1320, down: 12, days: 4 },
    { name: "Space station AI", about: "Calm computer", kind: "Voice changer", art: "🤖", hue: 222, up: 990, down: 8, days: 9 },
    { name: "Radio DJ at 3am", about: "Late-night radio", kind: "Voice combo", art: "📻", hue: 44, up: 760, down: 5, days: 2 },
    { name: "Grumpy goblin", about: "Small and cross", kind: "Voice changer", art: "👺", hue: 112, up: 540, down: 9, days: 17 },
    { name: "Cathedral choir", about: "Big hall", kind: "Voice combo", art: "⛪", hue: 300, up: 380, down: 1, days: 30 }
  ];
  var store = { tab: "sounds", pick: "trending", kind: "", q: "", voted: {}, told: false, playing: "" };
  var CAT_ICON = { memes: "laugh", reactions: "wow", games: "gamepad", movies: "clapper", tv: "tv", music: "music", sports: "ball", viral: "star",
    pranks: "wink", politics: "columns", streamer: "live", esports: "trophy", podcast: "mic", spooky: "ghost" };
  function ago(d) { return d <= 0 ? "today" : d === 1 ? "yesterday" : d < 14 ? d + " days ago" : d < 60 ? Math.round(d / 7) + " weeks ago" : Math.round(d / 30) + " months ago"; }
  function count(n) { return n >= 1000 ? (n / 1000).toFixed(1).replace(".0", "") + "k" : String(n); }
  function storePage() {
    var list = h("div", { class: "ob-store" });
    function vote(s, way) {
      var was = store.voted[s.name] || 0;
      store.voted[s.name] = was === way ? 0 : way;
      if (!store.told) { store.told = true; toast("Thanks for voting", "Here your vote stays on this page. In the app it counts for everyone, so the best sounds rise to the top."); }
      draw();
    }
    function voteBtns(s) {
      var v = store.voted[s.name] || 0;
      return [btn("vote", count(s.up + (v === 1 ? 1 : 0)), "like", function () { vote(s, 1); }, { title: "I like it", "aria-pressed": v === 1 ? "true" : "false" }),
        btn("vote", count(s.down + (v === -1 ? 1 : 0)), "dislike", function () { vote(s, -1); }, { title: "Not for me", "aria-pressed": v === -1 ? "true" : "false" })];
    }
    // a voice's card (storevoices.VoiceRow): its picture, name and votes, what it is, then
    // Play and Add, when it came and Report
    function cardEl(v) {
      var meta = v.kind + " · " + v.about;
      return h("div", { class: "ob-ccard" }, [
        h("button", { type: "button", class: "tile", style: "--h:" + v.hue, "aria-label": "Hear " + v.name, title: "Hear a line in it (only you)", onclick: function () { tryIt("Hearing a shared voice"); } }, [h("span", { text: v.art })]),
        h("div", { class: "ob-ct" }, [h("b", { text: v.name, title: v.name })].concat(voteBtns(v))),
        h("small", { class: "ob-cm", text: meta, title: meta }),
        h("div", { class: "ob-ca" }, [
          btn("", "Play", "play", function () { tryIt("Hearing a shared voice"); }, { title: "Hear a line in it (only you)", "aria-label": "Play" }),
          btn("", "Add", "plus", function () { tryIt("Adding a shared voice to your Voice tab"); }, { title: "Add it to your voices", "aria-label": "Add" }),
          h("span", { class: "sp" }), h("small", { class: "ob-where", text: ago(v.days) }),
          btn("flat icon", null, "flag", function () { tryIt("Reporting a voice"); }, { "aria-label": "Report it", title: "Report it" })])]);
    }
    // a sound's line (storerow.SoundRow): Play, its name, its facts (who shared it, sound
    // effect or music, how long), the votes, Play next, Add and Report. Narrow, Play stands
    // beside two lines: the name and Add, then the facts and the quiet buttons.
    function secs(s) { return Math.max(1, Math.round(LENS[s.sfx] || 1)) + "s"; }
    function lineEl(s, on, hear, add) {
      var who = s.by.indexOf("by ") === 0 ? s.by.slice(3) : "";
      var music = s.cat === "music";
      var said = [who ? "by " + who : "Shared by a player", CAT_NAMES[s.cat], music ? "Music" : "Sound effect", secs(s), ago(s.days)].join(" · ");
      var facts = h("span", { class: "ob-facts", title: said, "aria-label": said }, [
        h("span", { class: "src" }, [icon(who ? "onion" : "person", "s"), h("span", { text: who || "Player" })]),
        h("span", { class: "kind" }, [icon(music ? "music" : "wave", "s" + (music ? " acc" : "")), h("span", { class: "w", text: music ? "Music" : "Sound effect" })]),
        h("span", { class: "len" }, [icon("clock", "s"), h("b", { text: secs(s) })]),
        h("span", { class: "age", text: ago(s.days) })]);
      var brief = h("span", { class: "ob-brief", title: said }, [icon(music ? "music" : "wave", "s" + (music ? " acc" : "")), h("span", { text: (music ? "Music" : "Sound") + "  ·  " + secs(s) })]);
      var vb = voteBtns(s);
      vb[0].classList.add("up"); vb[1].classList.add("dn"); add.classList.add("ob-ladd");
      var next = btn("ob-lnext", null, "next", function () { tryIt("Queueing a sound: it waits for the sounds playing to finish"); }, { "aria-label": "Play next", title: "Queue: waits for the sounds playing to finish" });
      var flag = btn("flat icon ob-lflag", null, "flag", function () { tryIt("Reporting a sound"); }, { "aria-label": "Report this sound", title: "Report this sound" });
      next.appendChild(icon("list_plus", "s ob-nar"));   // (a narrow line's pictures: Play next and a "…" for Report)
      flag.appendChild(icon("more", "s ob-nar"));
      return h("div", { class: "ob-sline" + (on ? " on" : "") }, [
        btn("ob-lplay" + (on ? " on" : ""), null, "play", hear, { "aria-label": "Play", title: "Hear it (only you)" }),
        h("b", { class: "nm", text: s.name, title: s.name }), facts, brief, vb[0], vb[1],
        next, add, flag]);
    }
    function hot(s) { return s.up / Math.pow(s.days + 2, 0.8); }   // popular right now: votes, newer ones weighed up
    function trending(a, b) { return hot(b) - hot(a); }
    function order(rows) {
      if (store.pick === "new") rows.sort(function (a, b) { return a.days - b.days; });
      else if (store.pick === "top") rows.sort(function (a, b) { return b.up - a.up; });
      else rows.sort(trending);
      return rows;
    }
    function draw() {
      list.replaceChildren();
      var q = store.q.trim().toLowerCase();
      if (store.tab === "voices") {
        var vs = SHARED_VOICES.filter(function (v) { return (!store.kind || v.kind === store.kind) && (!q || (v.name + " " + v.kind).toLowerCase().indexOf(q) >= 0); });
        vs.sort(function (a, b) { return b.up - a.up; });
        list.className = "ob-store ob-vgrid";
        vs.forEach(function (v) { list.appendChild(cardEl(v)); });
        if (!vs.length) list.appendChild(h("div", { class: "ob-none", text: "Nothing matches. Try other words." }));
        return;
      }
      list.className = "ob-store ob-slist";
      var cat = CATS.indexOf(store.pick) >= 0 ? store.pick : "";
      var ours = store.pick === "ours";
      var rows = order(STORE.filter(function (s) { return (!cat || s.cat === cat) && (!ours || s.by !== "by Onion Board") && (!q || (s.name + " " + s.tags).toLowerCase().indexOf(q) >= 0); }));
      rows.forEach(function (s) {
        var added = PADS.some(function (p) { return p.fromStore === s.name; });
        var on = store.playing === s.name;
        function hear() {
          if (site.play) site.play(s.sfx);
          did("store-play");
          store.playing = s.name; draw();
          setTimeout(function () { if (store.playing === s.name) { store.playing = ""; if (list.isConnected) draw(); } }, (LENS[s.sfx] || 1) * 1000 + 200);
        }
        var add = btn(added ? "done" : "", added ? "Added" : "Add", added ? "check" : "plus", function () {
          if (added) return go("sounds");
          PADS.push({ sfx: s.sfx, name: s.name, art: s.art, c: COLOURS[nextId % COLOURS.length], key: "", tabs: [], id: nextId++, len: LENS[s.sfx] || 1, plays: 0, fromStore: s.name });
          did("store-add");
          draw();
          toast("Added “" + s.name + "”", "It's on your Sounds tab now. Shared sounds are free for anyone to use (CC0).");
        }, { title: added ? "On your Sounds tab" : "Add it to your Sounds" });
        list.appendChild(lineEl(s, on, hear, add));
      });
      if (!rows.length) list.appendChild(h("div", { class: "ob-none", text: "Nothing matches. Try other words." }));
    }
    var seg = h("div", { class: "ob-seg" });
    function drawSeg() {
      seg.replaceChildren();
      [["sounds", "Sounds", "sounds"], ["voices", "Voices", "voice"]].forEach(function (t) {
        seg.appendChild(btn("", t[1], t[2], function () {
          store.tab = t[0]; drawSeg(); drawPick();
          find.placeholder = t[0] === "voices" ? "Search the voices" : "Search sounds";
          share.querySelector(".t").textContent = t[0] === "voices" ? "Share a voice" : "Share a sound"; draw();
        }, { "aria-pressed": store.tab === t[0] ? "true" : "false" }));
      });
    }
    var find = h("input", { type: "search", placeholder: store.tab === "voices" ? "Search the voices" : "Search sounds", "aria-label": "Search the store", value: store.q });
    find.addEventListener("input", function () { store.q = find.value; draw(); });
    // the sounds: Trending, Most liked, Newest, then each category; the voices: each kind
    var cs = h("select", { "aria-label": "Order and category" });
    var pickIc = h("span", { class: "pic" });
    var catSel = h("span", { class: "sel withic" }, [pickIc, cs]);
    function drawPick() {
      cs.replaceChildren();
      if (store.tab === "voices") {
        [["", "All categories"], ["Voice changer", "Voice changer"], ["AI voice", "AI voice"], ["Voice combo", "Voice combo"]].forEach(function (c) { cs.appendChild(h("option", { value: c[0], text: c[1], selected: store.kind === c[0] })); });
        pickIc.replaceChildren(icon("sounds", "s"));
        return;
      }
      [["trending", "Trending"], ["top", "Most liked"], ["new", "Newest"], ["ours", "Community uploads"]].forEach(function (c) { cs.appendChild(h("option", { value: c[0], text: c[1], selected: store.pick === c[0] })); });
      cs.appendChild(h("option", { disabled: true, text: "──────────" }));
      CATS.forEach(function (c) { cs.appendChild(h("option", { value: c, text: CAT_NAMES[c], selected: store.pick === c })); });
      pickIc.replaceChildren(icon({ trending: "flame", top: "like", "new": "history", ours: "onion" }[store.pick] || CAT_ICON[store.pick] || "sounds", "s"));
    }
    cs.addEventListener("change", function () { if (store.tab === "voices") store.kind = cs.value; else store.pick = cs.value; drawPick(); draw(); });
    var share = btn("acc", store.tab === "voices" ? "Share a voice" : "Share a sound", "upload", function () { tryIt("Sharing your own " + (store.tab === "voices" ? "voice" : "sound") + " with everyone"); });
    drawSeg();
    drawPick();
    draw();
    var bun = bunPic();
    return h("div", { class: "ob-page ob-scroll ob-storepg" }, [
      h("div", { class: "ob-shero" }, [
        h("div", { class: "top" }, [bun, h("div", { class: "tt" }, [
          h("div", { class: "ln1" }, [h("b", { text: "Community" }), h("span", { class: "ob-beta", text: "Beta", title: "The Community tab is new and still changing." })]),
          h("span", { class: "hint", text: "Sounds and voices players share, voted on by everyone: add them to your board or share your own" })])]),
        h("div", { class: "row" }, [seg, h("label", { class: "field" }, [icon("search", "s"), find]), catSel, share,
          btn("flat icon", null, "reload", function () { draw(); }, { "aria-label": "Refresh", title: "Refresh" })])]),
      list
    ]);
  }

  // ------------------------------------------------------------------ Setup
  var MODES = [["game", "Game", "gamepad", "Game: shaping for your game's voice chat, so your sounds come through it clearly."],
    ["chat", "Voice chat", "headphones", "Voice chat: shaping for Discord, so its noise filter leaves your sounds alone."],
    ["clean", "Clean", "wave", "Clean: your sounds go out exactly as mixed."],
    ["adv", "Advanced", "sliders", "Advanced: pick the shaping yourself, for each app."]];
  var mode = "clean";
  // Your mic (features/setup/setupbuild.py + statuscontrol.py): the mic, how the sounds get in,
  // one status box.
  var ROUTES = [["mic", "Driver", "Onion Board puts your sounds into your real mic, so Discord and games need no virtual cable and nothing picked"],
    ["cable", "Virtual cable", "Use a free virtual cable instead: you pick it as the mic in Discord and games"],
    ["off", "Nobody", "Nothing goes out as a mic: only you hear your sounds"]];
  var route = "mic";
  function setupCombo(title, label) {
    var c = (D.settings.audio || []).filter(function (x) { return x.title === title; })[0] || { items: [] };
    var b = c.items.filter(function (i) { return i.k === "combo"; })[0] || { items: ["(none)"], cur: "(none)" };
    return { items: b.items, cur: b.cur, label: label };
  }
  function infoBtn(title, html) {
    return btn("flat icon", null, "info", function () { dialog(title, [h("p", { html: html })], [{ t: "OK", acc: true, fn: function () {} }]); }, { "aria-label": title, title: title });
  }
  // Clean mic: noise out of your mic before your sounds are added (the app's cleanmicpanel.py)
  var CLEAN_PRESETS = { normal: ["Normal", "normal", "Normal: noise cleaned, and the sensitivity set by itself."],
    loud: ["Loud room", "strong", "Loud room: Strong cleaning and a stricter sensitivity, for loud fans, a TV or people talking nearby."],
    voice: ["Just my voice", "strong", "Just my voice: Strong cleaning, a strict sensitivity and your voice kept at one loudness. Quiet words can be cut: speak up."],
    quiet: ["Quiet room", "light", "Quiet room: Light cleaning, and your voice stays most natural."] };
  var CLEAN_LEVELS = { off: ["Off", "Off: no noise is taken out. Input volume, sensitivity and gain control still work."],
    light: ["Light", "Light: noise is turned well down, and your voice stays most natural."],
    normal: ["Normal", "Normal: fans, keyboards and a TV go. Uses about 5% of one CPU core."],
    strong: ["Strong", "Strong: nearly everything but your voice goes, even loud noise. Uses about twice Normal's CPU."] };
  // Mic settings (cleanmicpanel.py settings_card): a pop-up card from Your mic
  function micSettings() {
    var body = h("div", { class: "ob-cleanbox" });
    function draw() {
      body.replaceChildren();
        var chips = function (list, cur, fn) {
          return h("div", { class: "chips" }, Object.keys(list).map(function (k) {
            return h("button", { type: "button", class: "chip", "aria-pressed": cur === k ? "true" : "false", text: list[k][0], onclick: function () { fn(k); } });
          }));
        };
        var vol = h("input", { type: "range", min: "0", max: "200", value: "100", "aria-label": "Input volume" });
        setRange(vol);
        vol.addEventListener("input", function () { setRange(vol); cleanPreset = "custom"; });
        body.append(h("div", { class: "ob-cleanset" }, [
          h("b", { text: "Preset" }),
          chips(CLEAN_PRESETS, cleanPreset, function (k) { cleanPreset = k; cleanLevel = CLEAN_PRESETS[k][1]; draw(); }),
          h("p", { class: "hint", text: cleanPreset === "custom" ? "Custom: your own settings. Pick a preset to start from one again." : CLEAN_PRESETS[cleanPreset][2] }),
          h("b", { text: "Input volume" }), vol,
          h("b", { text: "Noise suppression" }),
          chips(CLEAN_LEVELS, cleanLevel, function (k) {
            cleanLevel = k; cleanPreset = "custom";
            Object.keys(CLEAN_PRESETS).forEach(function (p) { if (CLEAN_PRESETS[p][1] === k && p !== "loud" && p !== "voice") cleanPreset = p; });
            draw();
            if (k === "strong") tryIt("Strong cleaning: a one-time 50 MB download");
          }),
          h("p", { class: "hint", text: CLEAN_LEVELS[cleanLevel][1] })]));
      var mic = h("span", { class: "ob-meter" }, [h("i")]), clean = h("span", { class: "ob-meter" }, [h("i")]);
      body.append(h("b", { text: "Right now" }),
        h("div", { class: "ob-cleanm" }, [h("span", { text: "Your mic" }), mic, h("span", { text: "Cleaned" }), clean]),
        h("b", { text: "Hear the difference" }),
        h("div", { class: "r" }, [btn("", "Record 5 seconds", "mic", function () { tryIt("Hear the difference: 5 seconds of your mic, as it was and cleaned"); },
            { title: "Talk with your usual noise around, then hear it as it was and cleaned." }),
          btn("", "Before", "play", null, { disabled: true, title: "Your mic as it was" }),
          btn("", "After", "play", null, { disabled: true, title: "Your mic cleaned" })]),
        h("p", { class: "hint", text: "Talk with your usual noise around, then play both." }));
      // a pretend mic: a fan's steady hiss, words on top; the cleaned bar keeps only the words
      var t = 0, tick = setInterval(function () {
        if (!mic.isConnected) return clearInterval(tick);
        t++;
        var talk = Math.max(0, Math.sin(t / 7) * Math.sin(t / 3.1)), noise = 0.28 + Math.random() * 0.06;
        mic.firstChild.style.transform = "scaleX(" + Math.min(1, noise + talk * 0.6).toFixed(3) + ")";
        var left = !cleanOn || cleanLevel === "off" ? 1 : cleanLevel === "light" ? 0.25 : 0;   // of the noise
        clean.firstChild.style.transform = "scaleX(" + Math.min(1, noise * left + talk * 0.6).toFixed(3) + ")";
      }, 60);
    }
    draw();
    dialog("Mic settings", [body], [{ t: "Done", acc: true, fn: function () {} }]);
  }
  // Clean mic's line in Your mic (setupbuild.py _clean_line): its switch, and Mic settings
  function cleanLine() {
    var why = h("div", { class: "hint" });
    var sw = h("button", { type: "button", class: "sw", role: "switch", "aria-label": "Clean mic", onclick: function () {
      cleanOn = !cleanOn; show();
      if (cleanOn) toast("Clean mic on", "In the app, fans, keyboards and other noise come out of your voice here, before your sounds are added.", true);
    } });
    function show() {
      sw.setAttribute("aria-checked", String(cleanOn));
      why.textContent = cleanOn ? "Takes background noise out of your voice, never your sounds." : "Off: others hear your mic as it is, noise and all.";
    }
    show();
    return h("div", { class: "ob-okbox ob-cleanrow" }, [h("span", { class: "bic" }, [icon("mic")]), h("div", { class: "lines" }, [h("b", { text: "Clean mic" }), why,
      h("div", null, [btn("flat small", "Mic settings", "settings", micSettings, { title: "Input volume, sensitivity, noise suppression and gain control" })])]), sw]);
  }
  function micCard(cls) {
    var c = setupCombo("Your mic", "Your mic");
    var sel = h("select", { "aria-label": c.label });
    c.items.forEach(function (o) { sel.appendChild(h("option", { text: o, selected: o === c.cur })); });
    var pill = h("span", { class: "ob-pill" }), sub = h("div", { class: "hint" }), box = h("div", { class: "ob-okbox" });
    var seg = h("div", { class: "ob-seg ob-route" });
    var tips = infoBtn("Sounds chopped up?", "If sounds get chopped up, switch off the voice app's noise suppression (Discord: <b>Input Profile → Custom</b>, <b>Noise Suppression → None</b>, <b>Echo Cancellation</b> off. Not Studio: it skips Onion Board).");
    function draw() {
      seg.replaceChildren();
      ROUTES.forEach(function (r) { seg.appendChild(btn("small", r[1], null, function () { route = r[0]; draw(); }, { "aria-pressed": route === r[0] ? "true" : "false", title: r[2] })); });
      var line, ic, tone = "", extra = [], fix = null;
      if (route === "mic") {
        line = "Your sounds go into your mic"; ic = "check"; tone = "ok"; pill.textContent = "Connected";
        fix = h("span", { class: "l1" }, [btn("flat small", "Test", "volume", function () { tryIt("Testing your mic: a short sound others should hear"); }, { title: "Plays a short test sound into your mic so you can check if others hear it." }), btn("flat small", "Reinstall", null, function () { tryIt("Setting up your mic"); }), btn("flat small danger", "Remove", null, function () { tryIt("Setting up your mic"); })]);
      } else if (route === "cable") {
        line = "The virtual cable isn't installed yet"; ic = "cable"; tone = "warn"; pill.textContent = "Setup needed";
        extra = [h("p", { class: "why", html: "<b class=\"warn\">One step left:</b> install the free virtual cable, or pick <b>Driver</b> above: nothing to install." }),
          h("div", null, [btn("small acc", "Install the free virtual cable", "cable", function () { tryIt("Installing the virtual cable"); })])];
      } else {
        line = "Only you hear your sounds"; ic = "headphones"; pill.textContent = "Only you";
        extra = [h("p", { class: "why", html: "<b>Nothing goes out as a mic</b>, so Discord and games don't hear your sounds. They play in your headphones (OBS's <b>Desktop Audio</b> picks them up there) and on the <b>stream output</b> if you set one (Settings → Audio). To send them out, pick <b>Driver</b> above." })];
      }
      pill.className = "ob-pill" + (route === "cable" ? " warn" : route === "off" ? " mute" : "");
      sub.textContent = route === "cable" ? "Your voice comes from here" : "";
      sub.hidden = route !== "cable";
      tips.style.visibility = route === "mic" ? "visible" : "hidden";
      box.replaceChildren(h("span", { class: "bic" + (tone ? " " + tone : "") }, [icon(ic)]),
        h("div", { class: "lines" }, [h("div", { class: "l1" }, [h("span", { class: "line" + (tone ? " " + tone : ""), text: line }), fix])].concat(extra)));
    }
    draw();
    return h("div", { class: "ob-scard ob-wide" + (cls ? " " + cls : "") }, [
      h("div", { class: "head" }, [icon("mic"), h("span", { text: "Your mic" }),
        btn("flat icon", null, "reload", function () { toast("Devices re-scanned: nothing new"); }, { "aria-label": "Re-scan devices", title: "Re-scan devices" }), tips, pill]),
      h("div", { class: "ob-microw" }, [h("span", { class: "sel ob-micsel" }, [sel]), h("span", { class: "ob-meter", title: "Your mic level" }, [h("i")])]), sub,
      h("div", { class: "ob-how" }, [h("span", { text: "How your sounds get in" }),
        h("span", { class: "ob-howsw" }, [seg, infoBtn("When to use the cable", "Most people don't need it: your sounds go into the mic you already use. The cable is for two cases:<br><br>• <b>You don't have a mic.</b> Without one there's nothing to put your sounds into, but the cable works on its own: others hear your sounds through it.<br>• <b>You'd rather Onion Board didn't touch your mic.</b> Putting sounds into your mic adds Onion Board's audio driver to it, and Windows asks you to allow that. With the cable, Onion Board leaves your mic as it is: the cable is VB-Audio's own free driver (its installer asks Windows too).<br><br>With the cable, pick <b>CABLE Output</b> as the mic in Discord and in each game.")])]),
      box, cleanLine()
    ]);
  }
  // ------------------------------------------------------------------ Pocket
  // The Pocket tab (features/pocket/pockettab.py) before the add-on is in: one card in the
  // middle, its points and Get Onion Pocket on the left, Bun diving on the right
  // (divebun.py, drawn by the app and saved as a picture)
  function pocketPage() {
    var lines = [["phone", "Scan a code with your phone's camera to pair it"], ["sounds", "Tap a pad on the phone to play it here"],
      ["browser", "iPhone or Android, in the browser: nothing to install on the phone"], ["shield", "Off until you turn it on, for phones on your own Wi-Fi"]];
    var card = h("div", { class: "ob-pkcard" }, [
      h("div", { class: "ob-pktext" }, [
        h("div", { class: "ob-pkhead" }, [icon("phone", "s"), h("b", { text: "Onion Pocket" })]),
        h("div", { class: "hint", text: "your pads on your phone" })].concat(
        lines.map(function (l) { return h("div", { class: "ob-pkline" }, [icon(l[0], "s"), h("span", { text: l[1] })]); }), [
        h("div", null, [btn("acc", "Get Onion Pocket", "phone", function () { tryIt("Getting Onion Pocket: your pads on your phone"); })]),
        h("div", { class: "hint", text: "Free, from GitHub, and only downloaded when you click." })])),
      h("img", { class: "ob-pkbun", src: "demo/pocket-bun.webp", alt: "", width: "206", height: "196" })]);
    return h("div", { class: "ob-page ob-scroll ob-pocket" }, [card]);
  }

  function setupPage() {
    function devSel(c) {
      var s = h("select", { "aria-label": c.label });
      c.items.forEach(function (o) { s.appendChild(h("option", { text: o, selected: o === c.cur })); });
      return h("span", { class: "sel" }, [s]);
    }
    var hint = h("div", { class: "hint" });
    var modes = h("div", { class: "ob-modes" });
    function drawModes() {
      modes.replaceChildren();
      MODES.forEach(function (m) { modes.appendChild(btn("", m[1], m[2], function () { mode = m[0]; drawModes(); }, { "aria-pressed": mode === m[0] ? "true" : "false" })); });
      hint.textContent = MODES.filter(function (m) { return m[0] === mode; })[0][3];
    }
    drawModes();
    function chk(t, on) { return h("label", { class: "chk" }, [h("input", { type: "checkbox", checked: on }), h("span", { text: t })]); }
    var lower = h("span", { class: "sel" }, [h("select", { "aria-label": "Lower my sounds" }, ["Off", "A little (-6 dB)", "Half (-12 dB)", "A lot (-20 dB)"].map(function (o) { return h("option", { text: o, selected: o === "Off" }); }))]);
    return h("div", { class: "ob-page ob-scroll" }, [h("div", { class: "ob-setup" }, [
      micCard(),
      h("div", { class: "ob-scard" }, [
        h("div", { class: "head" }, [icon("headphones"), h("span", { text: "Speakers and headphones" }),
          btn("flat icon ob-end", null, "reload", function () { tryIt("Finding your real devices"); }, { "aria-label": "Re-scan devices", title: "Re-scan devices" })]),
        h("div", { class: "hint", text: "Already set up for you, only change these if something's wrong." }),
        h("div", { class: "ob-dev" }, [icon("headphones", "s"), h("span", { class: "lbl", text: "Play on" }), devSel(setupCombo("Speakers and headphones", "Play on")),
          icon("live", "s"), h("span", { class: "lbl", text: "Also play on" }), h("div", null, [btn("small", "Add a device", "plus", function () { tryIt("Sending your sounds to a second device too"); })])])
      ]),
      h("div", { class: "ob-scard" }, [
        h("div", { class: "head" }, [icon("ear"), h("span", { text: "Who's listening" }),
          btn("flat icon", null, "info", function () { tryIt("Sound modes: what each one does"); }, { "aria-label": "What do these do?", title: "What do these do?" })]),
        h("div", { class: "hint", text: "Where people hear you: a game, a voice chat app, or a stream. Your sounds are shaped to come through clearly." }),
        modes, hint, chk("Send in mono (recommended)", true), chk("Keep my voice at one volume", true),
        h("div", { class: "r", style: "display:flex;align-items:center;gap:10px" }, [h("span", { text: "While I talk, lower my sounds:" }), lower]),
        chk("Mute my mic while a sound plays", false)
      ]),
      h("div", { class: "ob-scard" }, [
        h("div", { class: "head" }, [icon("sliders"), h("span", { text: "Equalizer and volume" })]),
        h("div", { class: "r", style: "display:flex;align-items:center;gap:10px" }, [chk("EQ on", false), h("span", { text: "for" }),
          h("span", { class: "sel" }, [h("select", { "aria-label": "EQ on" }, ["My voice", "My sounds", "Both"].map(function (o) { return h("option", { text: o }); }))])]),
        chk("Level volumes (all sounds equally loud)", true)
      ]),
      h("div", { class: "ob-scard" }, [
        h("div", { class: "head" }, [icon("speech"), h("span", { text: "Set up your voice apps" })]),
        h("div", { class: "hint", text: "Choose your app for the recommended microphone settings." }),
        h("div", { class: "ob-chatbtns" }, [btn("small", "Set up game voice chat", null, function () { tryIt("Setting up a game's voice chat"); }),
          btn("small", "Zoom, Teams or a browser call", null, function () { tryIt("The settings for Zoom, Teams and browser calls"); }),
          btn("small", "Step-by-step guide", "check", function () { tryIt("The step-by-step setup guide"); })])
      ])
    ])]);
  }

  // ------------------------------------------------------------------ Settings
  // (the app's own pages and icons: settings.py SettingsDialog)
  var SET_PAGES = [["Audio", "audio", "volume"], ["Hotkeys", "hotkeys", "keyboard"], ["Overlay", "overlay", "gamepad"], ["Appearance", "appearance", "palette"],
    ["General", "general", "settings"], ["Storage", "storage", "archive"], ["Tabs", "tabs", "sounds"], ["About", "about", "star"]];
  var SET_ADV = [["Remote", "remote", "cable"], ["Add-ons", "help", "plus"], ["Updates", "updates", "reload"], ["Data & quality", "data", "wave"],
    ["Privacy & security", "privacy", "shield"], ["Connection", "connection", "radio"], ["Achievements", "achievements", "trophy"]];
  // the lines on a page outside its cards (keys.py): over them, and under them
  var SET_OVER = { hotkeys: "Per-sound hotkeys: right-click a pad → Set hotkey. All hotkeys work while you're in a game." };
  var SET_UNDER = { overlay: "Use borderless or windowed mode to see the overlay in games." };
  function tellSettings() {
    if (S.toldSettings) return;
    S.toldSettings = true;
    toast("Just for show", "Settings change here, but they only change things in the app.");
  }
  // A Settings card from the app's own layout (board-demo-data.js, dumped from its
  // Settings pages): parts that overlap top to bottom make one row; in a row, the names
  // and hints stacked on the left stay together and the controls sit to their right.
  // Label texts are the app's, already escaped, with only b, i, br, ul and li kept.
  var HEAD_ICONS = { "Mic effect": "mic", "Theme style": "image" };
  function cardEl(card) {
    if (card.title === "Your mic" && card.items.some(function (i) { return i.k === "combo"; })) return micCard("ob-inset");   // the same card, as in the app
    // (the dump came from the cable route; the demo's on Driver)
    var rows = [], items = card.items.filter(function (i) { return !/^Your sounds don't go into your mic/.test(i.t || ""); }).sort(function (a, b) { return a.y - b.y || a.x - b.x; });
    items.forEach(function (it) {
      var row = rows[rows.length - 1];
      if (row && it.y < row.bot - 2) { row.items.push(it); row.bot = Math.max(row.bot, it.y + it.h); }
      else rows.push({ items: [it], bot: it.y + it.h });
    });
    var el = h("div", { class: "ob-scard2" });
    // a button that shows and hides an explanation (pagelayout.py fold_away): the ⓘ by a
    // card's heading, or a quiet "Details"
    function fold(it) {
      var words = h("div", { class: "h lb ob-fold", html: it.fold, hidden: true });
      var b = btn(it.only ? "icon ob-info" : "small flat ob-details", it.only ? null : it.t, it.ic, function () {
        words.hidden = !words.hidden;
        b.setAttribute("aria-expanded", words.hidden ? "false" : "true");
        if (!it.only) b.replaceChild(icon(words.hidden ? "fold" : "fold_open", "s"), b.firstChild);
      }, { "aria-expanded": "false", "aria-label": it.t, title: it.only ? it.t : null });
      b.words = words;
      return b;
    }
    // the overlay builder's layouts (presetparts.py GridSample): a tiny grid over its size
    function layoutTile(it) {
      var n = it.t.split(" × "), cols = +n[0], rows = +n[1], side = Math.min(10, 42 / rows - 2, 66 / cols - 2);
      var grid = h("span", { class: "g", style: "grid-template-columns:repeat(" + cols + "," + side + "px)" });
      for (var i = 0; i < cols * rows; i++) grid.appendChild(h("i", { class: (i % cols + Math.floor(i / cols)) % 3 ? "" : "hi", style: "height:" + side + "px" }));
      return layoutPick(h("button", { type: "button", class: "btn ob-layout", title: it.tip || null }, [grid, h("span", { text: it.t })]), it);
    }
    function layoutPick(b, it) {
      b.setAttribute("aria-pressed", it.checked ? "true" : "false");
      b.addEventListener("click", function () {
        el.querySelectorAll(".ob-layout").forEach(function (o) { o.setAttribute("aria-pressed", o === b ? "true" : "false"); });
        tellSettings();
      });
      return b;
    }
    function part(it, ri) {
      if (it.k === "label") {
        if (it.on === "section") return h("div", { class: "head" }, [ri === 0 ? icon(card.icon || HEAD_ICONS[card.title] || "settings", "s") : null, h("span", { class: "t", html: it.t })]);
        var t = /^Version [\d.]+$/.test(it.t) ? "Version " + S.version : it.t.replace(/^Now: Dark's/, "Now: " + S.theme + "'s");
        if (it.on === "pill") return h("span", { class: "ob-pill2", html: t });
        if (it.on === "tabcardtitle") return h("div", { class: "lb ob-stbig", html: t });   // Storage's "0 MB", its words right after it
        return h("div", { class: (it.on === "hint" || it.on === "muted" ? "h " : "") + "lb", html: t });
      }
      if (it.k === "check" && it.dis && card.title === "Tabs") return h("div", { class: "chk lb ob-always", title: it.tip || null }, [h("span", { class: "tk" }), h("span", { text: it.t })]);
      if (it.k === "check") return h("label", { class: "chk lb", title: it.tip || null }, [h("input", { type: "checkbox", checked: it.on, onchange: tellSettings }), h("span", { text: it.t })]);
      if (it.k === "radio") return h("label", { class: "chk lb" }, [h("input", { type: "radio", name: "ob-r" + card.title.length + "-" + it.y, checked: it.on, onchange: tellSettings }), h("span", { text: it.t })]);
      if (it.k === "combo") {
        var s = h("select", { "aria-label": "Choice", onchange: tellSettings });
        it.items.forEach(function (o) { s.appendChild(h("option", { text: o, selected: o === it.cur })); });
        return h("span", { class: "sel" }, [s]);
      }
      if (it.k === "slider") {
        var sl = h("input", { type: "range", min: String(it.v[0]), max: String(it.v[2]), value: String(it.v[1]), "aria-label": "Amount" });
        if (card.title === "Highlight colour") sl.className = "ob-hue";
        setRange(sl);
        sl.addEventListener("input", function () { setRange(sl); tellSettings(); });
        return sl;
      }
      if (it.k === "edit") return h("label", { class: "field", style: "max-width:" + Math.max(it.w, 160) + "px" }, [h("input", { value: it.t || "", placeholder: it.ph || "", "aria-label": it.ph || "Value", oninput: tellSettings })]);
      if (it.k === "btn") {
        if (card.title === "Language") {   // the app's language picker: "Aa", the language, its arrow
          return dd(h("button", { type: "button", class: "btn ob-langbtn", title: "32 languages", onclick: function () { tryIt("Onion Board in 32 languages"); } },
            [h("span", { class: "aa", text: "Aa" }), h("span", { class: "t", text: it.t.replace(/\s*▾$/, "") })]));
        }
        if (it.fold) return fold(it);
        if (/^\d+ × \d+$/.test(it.t)) return layoutTile(it);
        if (it.t === "Custom" && card.title === "Overlay builder") return layoutPick(btn("ob-layout ob-custom", it.t, it.ic, null), it);
        if (it.only) return btn("icon ob-x", null, it.ic || "close", function () { tellSettings(); }, { "aria-label": it.t, title: it.t });
        var key = /hotkey|^Click to set$|^Off$|^(Ctrl|Alt|Shift|F\d)|^.$/.test(it.t) && it.w >= 150;
        if (it.t === "Shrink sounds I already have") {   // off at High, as in the app (storage.py)
          var sb = btn("small", it.t, null, null); sb.disabled = true; return sb;
        }
        return btn("small" + (it.prim ? " acc" : "") + (key ? " ob-key" : ""), it.t, it.ic || null, function () { tryIt("“" + it.t + "”"); },
          { title: it.tip ? it.tip.replace(/<[^>]+>/g, "") : null, "aria-pressed": it.checked === true ? "true" : null });
      }
      if (it.k === "icon") return null;
      return null;
    }
    rows.forEach(function (row, ri) {
      row.items.sort(function (a, b) { return a.x - b.x || a.y - b.y; });
      var prev = rows[ri - 1];
      // names and hints stacked on the left with controls beside them (a hotkey's name,
      // what it does, then its key and ✕)
      var labels = row.items.filter(function (it) { return it.k === "label" && it.on !== "section" && it.on !== "pill"; });
      var others = row.items.filter(function (it) { return labels.indexOf(it) < 0; });
      var stacked = labels.length > 1 && others.length && others.every(function (o) { return labels.every(function (l) { return o.x >= l.x + l.w - 4; }); });
      var r = h("div", { class: "r" });
      if (stacked) {
        labels.sort(function (a, b) { return a.y - b.y; });
        r.classList.add("stk");
        r.appendChild(h("div", { class: "lbs" }, labels.map(function (l) { return part(l, ri); })));
        others.forEach(function (it) { var p = part(it, ri); if (p) r.appendChild(p); });
      } else {
        row.items.forEach(function (it) {
          var p = part(it, ri);
          if (!p) return;
          // a name with its control after it: the name keeps the app's width, the control sits right by it
          if (it.k === "label" && it.on !== "section" && it.on !== "hint" && row.items.some(function (o) { return o !== it && o.x > it.x + it.w - 4 && (o.k !== "label" || it.w < 200); })) {
            // (a hotkey's name takes the room, its key at the far end)
            if (!/hotkey/i.test(it.t)) { p.style.flex = "0 0 auto"; p.style.width = Math.min(it.w + 4, 260) + "px"; }
          }
          if (it.k === "label" && row.items.some(function (o) { return o.k === "slider" && o.x < it.x; })) p.style.flex = "0 0 auto";
          // a tick or a choice with something right after it takes only its own room
          if ((it.k === "check" || it.k === "radio") && it.w < card.w / 2) p.style.flex = "0 0 auto";
          r.appendChild(p);
        });
      }
      if (prev && prev.items.length === 1 && prev.items[0].k === "check" && row.items.length === 1 && row.items[0].on === "hint") r.classList.add("ob-chkhint");
      var sec = row.items.filter(function (it) { return it.on === "section"; })[0];
      var next = sec && row.items[row.items.indexOf(sec) + 1];
      if (next && next.x - sec.x - sec.w < 24 && sec.x + sec.w < card.w * 0.6) r.classList.add("ob-hnear");   // its button sits right by the title
      if (r.childNodes.length) el.appendChild(r);
      Array.prototype.forEach.call(r.childNodes, function (c) { if (c.words) el.appendChild(c.words); });
    });
    if (card.title === "A note from me") el.appendChild(alienNote());
    if (card.title === "Sound driver") {   // the mic it's on (setup/audiorecovery.py RecoveryCard)
      el.insertBefore(h("div", { class: "r" }, [h("span", { class: "lb", text: "Microphone (USB Audio Device)" }), h("span", { class: "ob-pill2", text: "Ready" }),
        btn("small", "Clean reinstall", null, function () { tryIt("Setting up your mic"); }), btn("small", "Remove mic effect", null, function () { tryIt("Setting up your mic"); })]), el.children[2] || null);
    }
    return el;
  }
  // "A note from me" (bun/onionalien.py AlienNote): the Onion Alien and his pixel speech bubble
  function alienNote() {
    return h("div", { class: "ob-note" }, [h("img", { src: "demo/alien.webp", alt: "", width: "80", height: "96" }),
      h("div", { class: "bub", text: "No ads, no account, no spying, free forever. Found a bug? Tell me. Have fun.\n\nOnionAlien" })]);
  }
  // Appearance's look box, as the app has it: two tabs, Themes (Textured or Plain, then
  // the theme cards, the app's own previews with Bun dressed for each) and Look
  function themesCard() {
    var wrap = h("div", { class: "ob-scard2" });
    var tabs = h("div", { class: "ob-vtabs ob-looktabs" }), page = h("div", { class: "ob-lookpage" });
    function slugOf(n) { return n.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""); }
    function today() {   // the visitor's own date, "YYYY-MM-DD", as the app goes by the PC's
      var d = new Date();
      return d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2);
    }
    function drawThemes() {
      page.replaceChildren();
      var style = h("div", { class: "r" }, [h("div", { class: "head" }, [icon("image", "s"), h("span", { class: "t", text: "Theme style" })])]);
      var radios = h("div", { class: "r ob-radios" });
      [[true, "Textured"], [false, "Plain"]].forEach(function (o) {
        var r = h("input", { type: "radio", name: "ob-texture", checked: S.textured === o[0] });
        r.addEventListener("change", function () { S.textured = o[0]; theme(S.theme); did("texture"); drawThemes(); });
        radios.appendChild(h("label", { class: "chk" }, [r, h("span", { text: o[1] })]));
      });
      page.append(style, h("div", { class: "h", text: "Textured gives each theme its own pattern on the panels: scanlines, carbon fibre, waves and more. Plain keeps them flat." }), radios);
      var gicons = { Classic: "star", Colourful: "palette", Wild: "shuffle", Meme: "like" };
      var hints = { Classic: "Changes the whole app instantly.", Meme: "For when you want your soundboard to be a bit." };
      D.groups.forEach(function (g) {
        page.appendChild(h("div", { class: "r", style: "margin-top:10px" }, [h("div", { class: "head" }, [icon(gicons[g[0]] || "palette", "s"), h("span", { class: "t", text: g[0] })])]));
        if (hints[g[0]]) page.appendChild(h("div", { class: "h", text: hints[g[0]] }));
        var grid = h("div", { class: "ob-themes" });
        g[1].forEach(function (name) {
          var t = D.themes[name]; if (!t) return;
          var last = (D.limited || {})[name];   // a limited edition's last day, "YYYY-MM-DD"
          if (last && last < today()) return;     // its run is over: the app stops showing it too
          if (((D.limited_from || {})[name] || "") > today()) return;   // not out yet, as in the app
          grid.appendChild(h("button", {
            type: "button", class: "ob-theme", "data-name": name, "aria-pressed": S.theme === name ? "true" : "false",
            title: last ? "Limited edition: use it by " + new Date(last + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "long" }) +
              " and it's yours to keep. After that it's gone for good." : name,
            onclick: function () { theme(name); did("theme"); drawThemes(); }
          }, [h("img", { class: "pv2", src: "demo/themes/" + slugOf(name) + (S.textured ? "" : "-plain") + ".webp", alt: "", loading: "lazy", width: "154", height: "74" }),
              h("span", { text: name, style: t.font ? "font-family:" + t.font : null })]));
        });
        page.appendChild(grid);
      });
    }
    function drawLook() {
      page.replaceChildren();
      var group = null, box;   // (appearance.py _group: a muted name over a soft box of its parts)
      (D.settings.appearance_look || []).forEach(function (c) {
        if (c.group !== group) {
          group = c.group;
          box = h("div", { class: "ob-lookgroup" });
          page.append(h("div", { class: "h ob-lookname", text: group }), box);
        }
        var el = cardEl(c);
        el.classList.add("flat");
        box.appendChild(el);
      });
    }
    function drawTabs() {
      tabs.replaceChildren();
      [["themes", "Themes", "palette"], ["look", "Look", "sliders"]].forEach(function (x) {
        tabs.appendChild(btn("", x[1], x[2], function () { S.lookTab = x[0]; drawTabs(); }, { "aria-pressed": (S.lookTab || "themes") === x[0] ? "true" : "false" }));
      });
      if ((S.lookTab || "themes") === "look") drawLook(); else drawThemes();
    }
    drawTabs();
    wrap.append(tabs, page);
    return wrap;
  }
  function settingsPage() {
    var body = h("div", { class: "ob-spage ob-scroll" });
    var nav = h("div", { class: "ob-snav" });
    var find = h("input", { type: "search", placeholder: "Search", "aria-label": "Search settings" });
    var title = h("span", { class: "tt" });
    // jumps to a heading on a page that scrolls (pagelayout.py SectionsButton)
    var sections = dd(btn("small flat", "Sections", "list", function () {
      menuAt(sections, Array.prototype.map.call(body.querySelectorAll(".ob-scard2:not(.flat) > .r:first-child > .head .t"), function (t) {
        return { t: t.textContent, plain: true, fn: function () { body.scrollTop += t.closest(".ob-scard2").getBoundingClientRect().top - body.getBoundingClientRect().top; } };
      }));
    }, { title: "Sections" }));
    function show(key) {
      S.setPage = key;
      body.replaceChildren();
      SET_PAGES.concat(SET_ADV).forEach(function (p) { if (p[1] === key) title.textContent = p[0]; });
      if (title.parentNode) title.parentNode.hidden = false;
      if (SET_OVER[key]) body.appendChild(h("div", { class: "ob-snote", text: SET_OVER[key] }));
      var cards = D.settings[key] || [];
      // Audio's own tabs (settings/audio.py AudioTabs): a row of chips over one group of cards
      if (key === "audio" && D.audio_tabs && D.audio_tabs.length) {
        var at = S.audioTab || D.audio_tabs[0][0];
        if (!cards.some(function (c) { return c.tab === at && (!c.adv || S.advanced); })) at = S.audioTab = D.audio_tabs[0][0];   // (Hide advanced)
        body.appendChild(h("div", { class: "ob-vtabs ob-audiotabs" }, D.audio_tabs.filter(function (t) {
          return cards.some(function (c) { return c.tab === t[0] && (!c.adv || S.advanced); });
        }).map(function (t) {
          return btn("", t[1], { mic: "mic", listening: "ear", voices: "voice", driver: "cable", advanced: "sliders" }[t[0]] || null, function () { S.audioTab = t[0]; show("audio"); }, { "aria-pressed": at === t[0] ? "true" : "false" });
        })));
        cards = cards.filter(function (c) { return c.tab === at; });
      }
      cards.forEach(function (c) {
        if (key === "appearance" && c.title !== "Language") return;
        if (c.adv && !S.advanced) return;
        body.appendChild(cardEl(c));
      });
      if (key === "appearance") body.appendChild(themesCard());
      if (key === "audio" && !S.advanced && (S.audioTab || "mic") === "mic") body.appendChild(h("div", null, [btn("", "More audio settings", "sliders", function () {
        S.audioTab = "advanced";
        var m = nav.querySelector("[aria-expanded]"); if (m) m.click();
      }, { title: "Speech voices, buffering and your mic switch (Show advanced)" })]));
      if (SET_UNDER[key]) body.appendChild(h("div", { class: "ob-snote", text: SET_UNDER[key] }));
      sections.hidden = key === "audio" || body.scrollHeight <= body.clientHeight + 4;
      body.scrollTop = 0;
      Array.prototype.forEach.call(nav.querySelectorAll("button.pg[data-k]"), function (b) { b.setAttribute("aria-current", b.dataset.k === key ? "page" : "false"); });
    }
    function search(q) {
      q = q.trim().toLowerCase();
      if (!q) return show(S.setPage);
      body.replaceChildren();
      title.parentNode.hidden = true;   // (what it finds is from every page)
      var hits = 0;
      Object.keys(D.settings).forEach(function (k) {
        D.settings[k].forEach(function (c) {
          if (k === "appearance" && c.title !== "Language") return;   // (the theme cards' box: its parts are in Look)
          var txt = c.items.map(function (i) { return (i.t || "") + " " + (i.fold || "") + " " + (i.items || []).join(" "); }).join(" ").toLowerCase();
          if (txt.indexOf(q) >= 0 || c.title.toLowerCase().indexOf(q) >= 0) { body.appendChild(cardEl(c)); hits++; }
        });
      });
      // folded explanations are looked through too, so they show, without their buttons (open_folds)
      body.querySelectorAll(".ob-fold").forEach(function (w) { w.hidden = false; });
      body.querySelectorAll(".ob-info, .ob-details").forEach(function (b) { b.hidden = true; });
      if (!hits) body.appendChild(h("div", { class: "ob-none", text: "No settings match “" + q + "”." }));
    }
    // a narrow Settings (the icon column): the search sits over the page, as in the app
    var find2 = h("input", { type: "search", placeholder: "Search", "aria-label": "Search settings" });
    find.addEventListener("input", function () { find2.value = find.value; search(find.value); });
    find2.addEventListener("input", function () { find.value = find2.value; search(find2.value); });
    nav.appendChild(h("button", { type: "button", class: "back", onclick: function () { go("sounds"); } }, [icon("nav_back", "g"), h("span", { class: "t", text: "Settings" }), icon("settings", "cog")]));
    nav.appendChild(h("label", { class: "field" }, [icon("search", "s"), find]));
    function navBtn(p) {
      return h("button", { type: "button", class: "pg", "data-k": p[1], title: p[0], onclick: function () { find.value = find2.value = ""; show(p[1]); } }, [icon(p[2], "s"), h("span", { class: "t", text: p[0] })]);
    }
    SET_PAGES.forEach(function (p) { nav.appendChild(navBtn(p)); });
    nav.appendChild(h("hr"));
    var adv = h("div", { style: "display:contents" });
    var more = h("button", { type: "button", class: "pg", "aria-expanded": S.advanced ? "true" : "false", onclick: function () {
      S.advanced = !S.advanced; more.setAttribute("aria-expanded", S.advanced ? "true" : "false"); adv.hidden = !S.advanced;
      more.querySelector(".t").textContent = S.advanced ? "Hide advanced" : "Show advanced"; more.querySelector(".arr").textContent = S.advanced ? "▾" : "▸";
      show(S.setPage);
    } }, [icon("sliders", "s"), h("span", { class: "t", text: S.advanced ? "Hide advanced" : "Show advanced" }), h("span", { class: "arr", text: S.advanced ? "▾" : "▸" })]);
    nav.appendChild(more);
    SET_ADV.forEach(function (p) { adv.appendChild(navBtn(p)); });
    adv.hidden = !S.advanced;
    nav.appendChild(adv);
    show(S.setPage);
    return h("div", { class: "ob-page" }, [h("div", { class: "ob-settings" }, [nav,
      h("div", { class: "ob-scol" }, [h("label", { class: "field ob-sfind" }, [icon("search", "s"), find2]), h("div", { class: "ob-shd" }, [title, sections]), body])])]);
  }

  // ------------------------------------------------------------------ frame and pages
  function go(page) {
    closeMenu(); closeLive();
    R.repaint = R.autoTick = null;
    S.page = page;
    did("page-" + page);
    if (page === "store") {   // (tabcontrol.py mark_store_new) its "New" goes once it's opened
      var nw = R.nav && R.nav.querySelector(".ob-new");
      if (nw) nw.remove();
    }
    var p = page === "sounds" ? soundsPage() : page === "voice" ? voicePage() : page === "settings" ? settingsPage() : page === "radio" ? radioPage() : page === "apps" ? appsPage() : page === "autoplay" ? autoplayPage() :
            page === "triggers" ? triggersPage() : page === "store" ? storePage() : page === "pocket" ? pocketPage() : setupPage();
    R.page.replaceWith(p);
    R.page = p;
    Array.prototype.forEach.call(R.nav.querySelectorAll("button"), function (b) { b.setAttribute("aria-current", b.dataset.p === page ? "page" : "false"); });
    R.setBtn.setAttribute("aria-pressed", page === "settings" ? "true" : "false");
    R.player.hidden = R.lcpill.hidden = page !== "sounds";        // like the app: the player belongs to Sounds
  }
  function build(version) {
    S.version = version;
    root = h("div", { class: "ob", tabindex: "-1", role: "application", "aria-label": "A working copy of Onion Board" });
    R.lc = {};
    theme(S.theme);
    var brand = h("button", { type: "button", class: "ob-brand", title: "Onion Board", onclick: function () {
      brand.classList.remove("wob"); void brand.offsetWidth; brand.classList.add("wob");
      if (site.play) site.play("squeak");
    } }, [logoMark(), h("div", null, [h("b", { text: "Onion Board" }), h("small", { text: "by Onion Alien · v" + version })])]);
    R.nav = h("nav", { class: "ob-nav" });
    // (railtabs.py) a line under Voice, "New" as plain accent words at the row's end
    [["sounds", "Sounds"], ["radio", "Radio"], ["apps", "Apps"], ["autoplay", "Autoplay"], ["triggers", "Triggers"], ["voice", "Voice"], ["store", "Community"], ["pocket", "Pocket"], ["setup", "Setup"]].forEach(function (n) {
      R.nav.appendChild(h("button", { type: "button", "data-p": n[0], title: n[1], "aria-current": n[0] === "sounds" ? "page" : "false", onclick: function () { go(n[0]); } },
        [icon(n[0] === "pocket" ? "phone" : n[0]), h("span", { class: "t", text: n[1] }), n[0] === "store" ? h("span", { class: "ob-new", text: "New" }) : null]));
      if (n[0] === "voice") R.nav.appendChild(h("i", { class: "ob-navline" }));
    });
    R.live = h("button", { type: "button", class: "ob-live", title: "Others hear your sounds and mic: click to mute both", "aria-label": "Others hear me", onclick: function () { setLive(!S.live); } }, [icon("live"), h("span", { class: "t", text: "On" }), h("span", { class: "ob-odot" }), h("span", { class: "ob-osw" })]);
    var stopB = h("button", { type: "button", class: "ob-stopall", title: "Stop all sounds", "aria-label": "Stop all sounds", onclick: function () { apStopAll(); stopAll(); if (S.page === "autoplay") go("autoplay"); } }, [h("span", { class: "sq" }), h("span", { class: "t", text: "Stop all" })]);
    R.setBtn = h("button", { type: "button", title: "Settings", "aria-label": "Settings", "aria-pressed": "false", onclick: function () { go(S.page === "settings" ? "sounds" : "settings"); } }, [icon("settings")]);
    var fold = h("button", { type: "button", title: "Fold the sidebar", "aria-label": "Fold the sidebar", onclick: function () {
      S.rail = !S.rail; root.classList.toggle("rail", S.rail);
      fold.replaceChildren(icon(S.rail ? "panel_open" : "panel_close"));
    } }, [icon("panel_close")]);
    var side = h("aside", { class: "ob-side" }, [brand, R.nav,
      h("div", { class: "ob-dock" }, [h("div", { class: "ob-pair" }, [R.live, stopB]), R.air = h("div", { class: "ob-air", hidden: true })]),
      h("div", { class: "ob-bottom" }, [R.setBtn, h("button", { type: "button", title: "Bun's setup check", "aria-label": "Bun's setup check", onclick: function () { go("setup"); } }, [icon("bun")]), fold])]);
    R.toast = h("div", { class: "ob-toast", role: "status", "aria-live": "polite" });
    R.page = h("div", { class: "ob-page" });
    var main = R.main = h("div", { class: "ob-main" }, [R.page].concat(bars()));
    root.appendChild(side);
    root.appendChild(main);
    root.appendChild(R.toast);
    go("sounds");

    // its own hotkeys, while it has focus (in the app they work everywhere)
    root.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { if (R.pop && !R.menu && !root.querySelector(".ob-veil")) { var a = R.pop.anchor; closeLive(); a.focus({ preventScroll: true }); e.stopPropagation(); } else if (R.menu) { closeMenu(); e.stopPropagation(); } return; }
      var tag = (e.target.tagName || "").toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea" || e.repeat || root.querySelector(".ob-veil")) return;
      var k = (e.ctrlKey ? "Ctrl+" : "") + (e.altKey ? "Alt+" : "") + (e.shiftKey ? "Shift+" : "") + (e.key.length === 1 ? e.key.toUpperCase() : e.key);
      var p = PADS.filter(function (x) { return x.key && x.key === k; })[0];
      if (p) { e.preventDefault(); start(p); }
    });
    document.addEventListener("pointerdown", function (e) {
      if (R.menu && !R.menu.contains(e.target) && !(R.menu.classList.contains("ob-szmenu") && e.target.closest(".ob-szb"))) closeMenu();   // (that button shuts its own)
      // Live controls: a click outside closes it (its own button toggles it)
      if (R.pop && !R.pop.el.contains(e.target) && !(R.pop.anchors || [R.pop.anchor]).some(function (a) { return a.contains(e.target); }) && !(R.toast && R.toast.contains(e.target))) closeLive();
    }, true);
    root.addEventListener("scroll", closeMenu, true);
    // Escape with the focus outside the board (a button Live controls just redrew): still closes it
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && R.pop && !R.menu && !root.querySelector(".ob-veil")) closeLive(); });
    if ("ResizeObserver" in window) new ResizeObserver(function () {
      root.classList.toggle("narrow", root.offsetWidth <= 600);
    }).observe(root);
    return root;
  }
  // The site's look switcher picks the same theme in the demo.
  var lookToTheme = { dark: "Dark", light: "Light", ocean: "Ocean", hacker: "Hacker", synthwave: "Synthwave", "blood-moon": "Blood Moon", halloween: "Halloween" };
  window.OnionBoardDemo = {
    look: function (name) {
      var t = lookToTheme[name] || "Dark";
      if (root) theme(t); else S.theme = t;
    },
    mount: function (box) {
      var frame = box.querySelector(".frame");
      if (!frame || frame.classList.contains("live")) return;
      S.theme = lookToTheme[document.documentElement.dataset.look] || "Dark";
      fetch("release.json", { cache: "no-cache" }).then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; }).then(function (r) {
        var v = /^[\w.\-]+$/.test(r.version || "") ? r.version : "2";
        var el = build(v);
        var chrome = h("div", { class: "ob-chrome" }, [
          h("span", { text: "A working copy of the app, right here. Click, right-click, drop in your own sounds." })
        ]);
        frame.classList.add("live");
        box.classList.add("live");
        frame.insertBefore(el, frame.firstChild);
        box.insertBefore(chrome, frame);
        var sub = box.parentNode.querySelector(".sub");
        if (sub) sub.textContent = "Click a pad, or hit its key. The bits that need Windows tell you so.";
      });
    }
  };
})();
