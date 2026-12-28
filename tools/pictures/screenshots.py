"""Render the README screenshots into site/screenshots/.

    .venv\\Scripts\\python tools/pictures/screenshots.py [--theme "Dark"] [--plain]

tools/docs.py runs this along with the README / site version line.

Runs on Qt's offscreen platform: no window appears, no audio device is opened, no
hotkey is registered. Everything shown is made up here -- demo sounds synthesized
with numpy, generic device names, a fake list of programs -- so nothing from the
machine it runs on (its sound library, headset, open windows) ends up in a picture.
The Radio tab isn't captured: its globe is a web view, which renders blank offscreen.

The Triggers tab is the Onion Watch add-on. Set ONIONBOARD_ONION_WATCH_ZIP to an
OnionWatch-module.zip (Onion Watch's scripts/build_module.py) to capture it: it's
installed into the made-up profile, with one made-up screen. Without it the
triggers picture is left as it is.
"""
import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["ONIONBOARD_INSTANCE"] = "screenshots"
os.environ.setdefault("QT_QPA_FONTDIR", str(Path(os.environ.get("WINDIR", r"C:\Windows"))
                                            / "Fonts"))   # offscreen has no fonts otherwise
os.environ.setdefault("QT_SCALE_FACTOR", "1.5")           # crisper pictures

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.chdir(ROOT)

import conftest  # noqa: E402,F401 - swaps sounddevice's output stream for a silent one
import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
from PySide6.QtCore import QEventLoop  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from engine.capture import appaudio  # noqa: E402
from engine.playback import engine  # noqa: E402
from soundboard.core.startup import autostart  # noqa: E402
from soundboard.sounds import library  # noqa: E402
from soundboard.control.hotkeys import winkeys  # noqa: E402

winkeys.key_char = conftest.us_key_char   # hotkeys drawn as on a US keyboard

THEME = "Dark"   # the README and site pictures all use this theme, Textured (--plain for Plain)
OUTS = ["CABLE Input (VB-Audio Virtual Cable)", "Headphones (USB Audio Device)",
        "Speakers (Realtek(R) Audio)"]
INS = ["CABLE Output (VB-Audio Virtual Cable)", "Microphone (USB Audio Device)"]
PROGRAMS = [("spotify.exe", "Spotify Premium", True),
            ("chrome.exe", "Lo-fi beats to relax to - YouTube - Google Chrome", True),
            ("vlc.exe", "movie-night.mkv - VLC media player", False)]
SOUNDS = [("Airhorn", "F1", "Memes"), ("Vine Boom", "F2", "Memes"),
          ("Sad Trombone", "F3", "Reactions"), ("Bruh", "F4", "Reactions"),
          ("Drumroll", "", "Music"), ("Applause", "", "Reactions"),
          ("Rimshot", "ctrl+1", "Music"), ("Wow", "", "Reactions"),
          ("Crickets", "", "Memes"), ("Victory Fanfare", "ctrl+2", "Music"),
          ("Oof", "", "Memes"), ("Record Scratch", "", "Music"),
          ("Dun Dun Dunn", "", "Memes"), ("Laugh Track", "", "Reactions"),
          ("Bonk", "F5", "Memes"), ("Ta-da", "", "Reactions"),
          ("Boing", "", "Memes"), ("Buzzer", "F6", "Reactions"), ("Whoosh", "", "Memes"),
          ("Ding", "", "Reactions"), ("Mystery Theme", "", "Music"),
          ("Level Up", "F7", "Memes"), ("Goat Scream", "", "Memes"),
          ("Cash Register", "", "Reactions"), ("Thunder", "", "Music"),
          ("Ghost", "", "Reactions"), ("Robot Beep", "", "Memes"),
          ("Rocket Launch", "ctrl+3", "Memes"), ("Alarm Clock", "", "Reactions"),
          ("Piano Chord", "", "Music"), ("Guitar Riff", "", "Music"),
          ("Duck", "F8", "Memes"), ("Cat Meow", "", "Reactions"),
          ("Phone Ring", "", "Reactions"), ("Doorbell", "", "Memes"),
          ("Police Siren", "", "Memes"), ("Heartbeat", "", "Reactions"),
          ("Evil Laugh", "", "Reactions"), ("Slow Clap", "", "Reactions"),
          ("Confetti", "", "Music")]   # 40: five full rows
# Pad pictures, drawn in code: sound name -> (emoji, top colour, bottom colour)
PICTURES = {"Airhorn": ("📯", "#ffb347", "#ff6a3d"),
            "Sad Trombone": ("🎺", "#5b8def", "#2c3e91"),
            "Drumroll": ("🥁", "#ff6b81", "#b5179e"),
            "Applause": ("👏", "#ffd166", "#f4a261"),
            "Crickets": ("🦗", "#7bd389", "#2d6a4f"),
            "Victory Fanfare": ("🏆", "#ffe066", "#e09f3e"),
            "Laugh Track": ("😂", "#a0e7e5", "#4ea8de"),
            "Bonk": ("🔨", "#c77dff", "#7b2cbf"),
            "Ta-da": ("🎉", "#ff9ecd", "#d6336c"),
            "Mystery Theme": ("🕵️", "#6c757d", "#212529"),
            "Level Up": ("🎮", "#80ed99", "#22577a"),
            "Goat Scream": ("🐐", "#e9c46a", "#7f5539"),
            "Cash Register": ("💰", "#95d5b2", "#1b4332"),
            "Thunder": ("⚡", "#4895ef", "#240046"),
            "Ghost": ("👻", "#b8c0ff", "#3c096c"),
            "Rocket Launch": ("🚀", "#ff8fa3", "#3a0ca3"),
            "Piano Chord": ("🎹", "#adb5bd", "#343a40"),
            "Guitar Riff": ("🎸", "#f77f00", "#9d0208"),
            "Duck": ("🦆", "#90e0ef", "#0077b6"),
            "Cat Meow": ("🐱", "#ffd6a5", "#e76f51"),
            "Police Siren": ("🚨", "#ef476f", "#1d3557"),
            "Evil Laugh": ("😈", "#c77dff", "#3c096c"),
            "Confetti": ("🎊", "#ffc8dd", "#8338ec")}
# Triggers tab: (name, picture (see trigger_picture), sound index, wait, live match %)
TRIGGERS = [("Died", "died", 2, 1.5, 12),
            ("Boss beaten", "victory", 9, 0.0, 91),
            ("Headshot", "headshot", 13, 0.0, 34)]


class _Stream:
    """Stands in for an open device stream so the setup check reads "working"."""
    active = True

    def __getattr__(self, _name):
        return lambda *a, **k: None


def fake_machine(tmp: Path):
    for name, path in dict(APP_DIR=tmp, SOUNDS_DIR=tmp / "sounds", CACHE_DIR=tmp / "cache",
                           THUMBS_DIR=tmp / "thumbs", CONFIG_PATH=tmp / "config.json").items():
        setattr(library, name, path)
    library.USE_RECYCLE_BIN = False
    autostart.winreg = None
    winkeys.Hotkeys.register = lambda self, m: None
    winkeys.exclusive_fullscreen = lambda: False
    engine.list_devices = lambda kind: [{"index": i, "name": n} for i, n in
                                        enumerate(INS if kind == "input" else OUTS)]
    engine.default_device_name = lambda kind: INS[1] if kind == "input" else OUTS[1]
    for setter, attr in (("set_main_device", "main_stream"), ("set_mon_device", "mon_stream"),
                         ("set_mic_device", "mic_stream")):
        setattr(engine.Engine, setter, lambda self, n, _a=attr: setattr(self, _a, _Stream()))
    # straight into the mic, set up and live (the website shows it working, not this
    # PC's own state): on the made-up mic, its effect running, nothing to fix
    from engine.mic import directmic
    directmic.status = lambda mic_name=None: "ready"
    directmic.installed_on = lambda: ["{demo}"]
    directmic.endpoint_for = lambda name: "{demo}"
    engine.Engine.effect_alive = lambda self: True
    # this PC's own Discord settings stay out too (a warning bar would show them)
    from soundboard.features.setup import discordcfg
    discordcfg.read = lambda appdata=None: []
    discordcfg.signature = lambda appdata=None: ()
    engine.Engine.direct_apps = lambda self: 2
    engine.Engine.set_tap_device = lambda self, n: setattr(self, "tap_name", n)
    appaudio.list_apps = lambda *a, **k: [
        appaudio.App(pid=1000 + i, exe=exe, title=title, active=on, peak=0.4 if on else 0.0,
                     devices=[OUTS[1]], session_pids={1000 + i})
        for i, (exe, title, on) in enumerate(PROGRAMS)]


def install_onion_watch() -> bool:
    """Install the Onion Watch add-on (the Triggers tab) into the made-up profile from
    ONIONBOARD_ONION_WATCH_ZIP and load it with one made-up screen and a watcher that
    never reads the real one. False when there's no zip to install."""
    import importlib

    from soundboard.addons import modules, watchaddon
    z = watchaddon.local_zip()
    if z is None:
        return False
    info = watchaddon.install(z)
    modules.load_package(info)
    sw = importlib.import_module(f"{info.package}.engine.screenwatch")
    sw.monitors = lambda: [sw.Monitor(0, 0, 1920, 1080, True)]
    sw.Watcher.start = lambda self: None
    return True


def demo_config(tmp: Path, theme: str, texture: bool):
    rng = np.random.default_rng(1)
    sounds = []
    for i, (name, key, tag) in enumerate(SOUNDS):
        path = tmp / f"{i}.wav"
        t = np.arange(int(library.SR * (0.6 + rng.random() * 3))) / library.SR
        y = np.sin(2 * np.pi * (180 + 60 * i) * t) * np.exp(-t * 1.5) * 0.4
        sf.write(path, np.stack([y, y], 1), library.SR)
        sounds.append(library.SoundMeta(id=f"s{i}", name=name, file=str(path), hotkey=key,
                                        color=library.PAD_COLORS[i % len(library.PAD_COLORS)],
                                        tags=[tag], image=pad_picture(tmp, name)))
    library.Config(sounds=sounds, categories=["Memes", "Reactions", "Music"],
                   setup_done=True, theme=theme, theme_texture=texture,
                   screen={"triggers": demo_triggers(tmp)},
                   route="mic", mic_first=True,
                   # like someone who's used it: no tab how-tos (or their "got it" toast)
                   tips_seen=[]).save()


def pad_picture(tmp: Path, name: str) -> str:
    """A made-up pad picture (see PICTURES): an emoji on a gradient, or "" for none."""
    if name not in PICTURES:
        return ""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter
    emoji, top, bottom = PICTURES[name]
    img = QImage(256, 256, QImage.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, 0, 256)
    g.setColorAt(0, QColor(top))
    g.setColorAt(1, QColor(bottom))
    p.fillRect(img.rect(), g)
    p.setFont(QFont("Segoe UI Emoji", 120))
    p.drawText(QRectF(0, 0, 256, 256), Qt.AlignCenter, emoji)
    p.end()
    path = tmp / "thumbs" / f"{name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path))
    return str(path)


def trigger_picture(kind: str):
    """A made-up trigger picture, as if cut from a game's screenshot: the souls-like
    death / boss banners over promo.py's game scene, or a shooter's kill callout."""
    import promo
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
    full = QRectF(0, 0, 800, 400)            # cut close around it, as people do
    img = QImage(int(full.width()), int(full.height()), QImage.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    if kind == "headshot":
        g = QLinearGradient(full.topLeft(), full.bottomLeft())
        g.setColorAt(0, QColor("#3b4a55"))
        g.setColorAt(0.55, QColor("#6d6a5e"))
        g.setColorAt(0.56, QColor("#403a31"))
        g.setColorAt(1, QColor("#221f1b"))
        p.fillRect(full, g)
        p.setPen(QColor(0, 0, 0, 0))
        for x, wd, ht, shade in ((0.05, 0.18, 0.30, "#2e3439"), (0.30, 0.10, 0.22, "#353b40"),
                                 (0.62, 0.22, 0.36, "#2a3035"), (0.88, 0.14, 0.26, "#32383d")):
            p.fillRect(QRectF(full.width() * x, full.height() * (0.56 - ht),
                              full.width() * wd, full.height() * ht), QColor(shade))
        promo.draw_callout(p, full, "HEADSHOT", fill=0.56)
    else:
        promo.draw_scene(p, full, 6.0)
        p.fillRect(full, QColor(0, 0, 0, 70))
        if kind == "died":
            promo.draw_banner(p, full, "YOU DIED", promo.SOUL_RED, size=0.24, fill=0.8)
        else:
            promo.draw_banner(p, full, "VICTORY ACHIEVED", promo.SOUL_GOLD, size=0.24,
                              fill=0.92)
    p.end()
    return img


def demo_triggers(tmp: Path) -> list[dict]:
    out = []
    (tmp / "triggers").mkdir(exist_ok=True)
    for i, (name, kind, sound, wait, _live) in enumerate(TRIGGERS):
        path = tmp / "triggers" / f"t{i}.png"
        trigger_picture(kind).save(str(path))
        out.append({"id": f"t{i}", "name": name, "image": str(path), "sound": f"s{sound}",
                    "delay": wait, "cooldown": 5.0})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme", default=THEME)
    ap.add_argument("--plain", action="store_true", help="Plain instead of Textured")
    ap.add_argument("--out", type=Path, default=ROOT / "site" / "screenshots")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    app = QApplication([])
    app.setStyle("Fusion")
    tmp = Path(tempfile.mkdtemp())
    fake_machine(tmp)
    demo_config(tmp, args.theme, not args.plain)
    watch = install_onion_watch()

    def spin(seconds=0.8):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents(QEventLoop.AllEvents, 20)
            time.sleep(0.01)

    def save(widget, name):
        widget.grab().save(str(args.out / f"{name}.png"))
        print("saved", name)

    from soundboard import __version__
    from soundboard.ui.kit import version
    version.version_text = lambda: __version__   # as the installed app shows it (set before
    # the window's modules, which take it by name, are imported)
    from soundboard.ui.window import mainwindow
    from soundboard.ui.window.taboff import TabLoading
    from soundboard.features.setup.wizard.setupwizard import SetupWizard

    w = mainwindow.MainWindow()
    w.soundctl._load_thread.join(15)
    w.resize(1180, 720)
    w.show()
    w.statusctl._update_status()
    spin(1.5)
    # wide enough that nothing folds away (the tagline with the version, the buttons'
    # words): the top row grows as features are added, and 1180 stopped being enough.
    # At least 1400, and 20 px over the old shape, so the Voice tab's voice grid ends
    # between two rows instead of cutting through the last row's names
    w.fitctl._fit.reset()
    need = max(w.fitctl._fit.need().width(), 1400)
    if need > w.width():
        w.resize(need, round(need * 720 / 1180) + 20)
        spin(1.5)
    print("window", w.width(), "x", w.height(), "- needs", need)
    for page, name in ((w.sounds_page, "sounds"), (w.apps, "apps"), (w.voice, "voice"),
                       (w.setup_page, "setup")):
        w.tabs.setCurrentWidget(page)
        spin()
        # a tab is made the first time it's opened: wait for it, never picture its circle
        end = time.monotonic() + 60
        while isinstance(w.tabs.currentWidget(), TabLoading):
            if time.monotonic() > end:
                raise SystemExit(f"the {name} tab never finished loading")
            spin()
        spin()
        save(w, name)
    if watch:
        w.triggers.ensure_loaded()        # the add-on loads when its tab is first shown
        tr = w.triggers.panel.panel       # the add-on's triggers page
        tr.set_watching(True)             # Watcher.start is a no-op (install_onion_watch)
        tr.poll.stop()                    # show made-up live matches instead
        w.tabs.setCurrentWidget(w.triggers)
        for i, row in enumerate(tr.rows.values()):
            row.show_score(TRIGGERS[i][4] / 100)
        if hasattr(tr.rows["t0"], "set_open"):
            tr.rows["t0"].set_open(True)  # one card open, to show what's in one
        tr.rows["t1"].flash("Played!", 60000)
        spin()
        save(w, "triggers")
    else:
        print("triggers not captured: set ONIONBOARD_ONION_WATCH_ZIP to an OnionWatch-module.zip")
    w.tabs.setCurrentWidget(w.sounds_page)

    d = w.setctl.open_settings("hotkeys")   # a page in the window, not a window of its own
    spin()
    save(w, "settings-hotkeys")
    d.accept()
    spin()

    wz = SetupWizard(w)
    wz.show()
    spin(1.5)
    save(wz, "setup-guide")
    wz.close()

    w.overlay.open()
    spin()
    save(w.overlay.window, "overlay")
    os._exit(0)   # skip teardown: the fake streams and threads needn't shut down cleanly


if __name__ == "__main__":
    main()
