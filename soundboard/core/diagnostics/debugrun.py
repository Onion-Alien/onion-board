"""A debug run: ONIONBOARD_DEBUG=1 logs everything the app's own code says, at DEBUG,
plus every click, key and tab switch in the window and every play / stop / pause / seek,
into onionboard-debug.log beside the normal log (3 x 20 MB, rotated). The normal log
stays as it is. Without the variable nothing here runs: no handler, no event filter,
nothing extra on any path (`ON` stays False).

An installed copy (sys.frozen) ignores the variable unless ONIONBOARD_DEBUG_FROZEN=1 is
set too, so a stray variable on someone's PC can't turn it on.

Nothing here is ever called from an audio callback: those only note what they did on
the voice (engineparts.Voice.seek_took), read later from a normal thread. The lines go
through a queue to their own writer thread, so no caller waits for the disk."""
from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

LOG_NAME = "onionboard-debug.log"
MAX_BYTES = 20_000_000
BACKUPS = 2   # + the current one: 3 files at most
ENV = "ONIONBOARD_DEBUG"
ENV_FROZEN = "ONIONBOARD_DEBUG_FROZEN"
# the app's own loggers: DEBUG; other libraries stay at INFO
APP_LOGGERS = ("soundboard", "engine")

ON = False
log = logging.getLogger("soundboard.debugrun")
_state: dict = {"handler": None, "filter": None}


def wanted(environ=None) -> bool:
    """Is this a debug run? ONIONBOARD_DEBUG=1, and in an installed copy
    ONIONBOARD_DEBUG_FROZEN=1 as well."""
    env = os.environ if environ is None else environ
    if env.get(ENV) != "1":
        return False
    return not getattr(sys, "frozen", False) or env.get(ENV_FROZEN) == "1"


def setup(app_dir: Path) -> Path | None:
    """After applog.setup: in a debug run, add the debug log and turn the app's loggers
    up to DEBUG. Returns its path, or None (not a debug run: nothing changed)."""
    global ON
    if not wanted():
        return None
    from soundboard.core.diagnostics import applog
    stop()
    path = Path(app_dir) / LOG_NAME
    h = applog._Background(path, max_bytes=MAX_BYTES, backups=BACKUPS)
    h.setFormatter(logging.Formatter(applog.FORMAT))
    h.setLevel(logging.DEBUG)
    h.debug_run = True   # pyright: ignore[reportAttributeAccessIssue]  # applog.keep skips it
    logging.getLogger().addHandler(h)
    for name in APP_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG)
    _state["handler"] = h
    ON = True
    log.info("debug run: everything is logged to %s", LOG_NAME)
    return path


def stop() -> None:
    """Back to a normal run (tests, or setup again)."""
    global ON
    ON = False
    h = _state["handler"]
    if h is not None:
        logging.getLogger().removeHandler(h)
        h.close()
        _state["handler"] = None
        for name in APP_LOGGERS:
            logging.getLogger(name).setLevel(logging.NOTSET)
    f = _state["filter"]
    if f is not None:
        try:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(f)
        except Exception:  # noqa: BLE001 - only ever a debug aid
            pass
        _state["filter"] = None
    t = _state.pop("ram", None)
    if t is not None:
        try:
            t.stop()
        except Exception:  # noqa: BLE001 - only ever a debug aid
            pass


def later(seconds: float, fn, *args) -> None:
    """Run fn(*args) on its own short thread `seconds` from now (a debug run only):
    a follow-up look, from any thread, that never waits on the UI thread."""
    if not ON:
        return

    def run():
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - only ever a debug aid
            log.debug("follow-up look failed", exc_info=True)

    t = threading.Timer(seconds, run)
    t.daemon = True
    t.name = "debug-look"
    t.start()


# -- what the app holds in RAM ------------------------------------------------------

RAM_EVERY_S = 60


def _mb(n) -> str:
    return "?" if n is None else f"{n / 2**20:.1f} MB"


def watch_ram(window) -> None:
    """A debug run: a RAM line now and every minute (`ram_line`), so a log shows what
    grew and when. Not a debug run: nothing."""
    if not ON or _state.get("ram") is not None:
        return
    from PySide6.QtCore import QTimer
    t = QTimer(window)
    t.setInterval(RAM_EVERY_S * 1000)
    t.timeout.connect(lambda: ram_line("every minute", window))
    t.start()
    _state["ram"] = t
    ram_line("start", window)


def ram_line(why: str, window) -> None:
    """A debug run: log what the app holds in RAM. The board's sounds are listed here
    (the UI thread: the dict changes on it); Windows is asked on a short thread."""
    if not ON:
        return
    try:
        from engine.playback import mapped
        from soundboard.ui.window.resources.resourcemonitor import _audio_spans
        audio = list(window.audio.values())
        spans = _audio_spans(audio)
        streams = [a for a in audio if mapped.is_stream(a)]
        decoded = sum(a.nbytes for a in streams)
        open_streams = sum(1 for a in streams if a.nbytes)
        device_copies = int(window.engine._cache_bytes)
    except Exception:  # noqa: BLE001 - only ever a debug aid
        log.debug("RAM line skipped", exc_info=True)
        return

    def measure():
        from soundboard.core.diagnostics import hangwatch
        from soundboard.ui.window.resources.resourcemonitor import _sounds_in_ram
        counters = hangwatch._read_process_counters()
        log.debug("RAM (%s): app %s (Task Manager), committed %s, sounds in RAM %s; "
                  "%d sounds, %d long songs with %s decoded, device copies %s; "
                  "python blocks %d, threads %d", why,
                  _mb(hangwatch.private_working_set()),
                  _mb(counters.pagefile if counters is not None else None),
                  _mb(_sounds_in_ram(spans, device_copies)), len(audio), open_streams,
                  _mb(decoded), _mb(device_copies), sys.getallocatedblocks(),
                  threading.active_count())

    later(0, measure)


# -- what the user does in the window ----------------------------------------------

def watch_ui(app) -> None:
    """A debug run: log every click, key and slider move in the app (an event filter
    on the QApplication). Not a debug run: nothing."""
    if not ON or _state["filter"] is not None:
        return
    f = _make_filter(app)
    app.installEventFilter(f)
    _state["filter"] = f


def watch_window(window) -> None:
    """A debug run: log every tab switch in `window`'s tab pages."""
    if not ON:
        return
    from PySide6.QtWidgets import QTabWidget
    for tabs in window.findChildren(QTabWidget):
        name = _name(tabs)
        tabs.currentChanged.connect(
            lambda i, t=tabs, n=name: log.debug("tab %s -> %d %r", n, i, t.tabText(i)))


def _name(w) -> str:
    """The widget's class and objectName, and the nearest named parent's."""
    own = f"{type(w).__name__}#{w.objectName()}" if w.objectName() else type(w).__name__
    p = w.parentWidget() if hasattr(w, "parentWidget") else None
    while p is not None and not p.objectName():
        p = p.parentWidget()
    return own + (f" in {p.objectName()}" if p is not None else "")


def _what(w, pos=None) -> str:
    """A short description of the widget clicked: its name, text, the sound a pad
    plays, the tab under the mouse, a slider's value."""
    from PySide6.QtWidgets import QAbstractButton, QAbstractSlider, QTabBar
    bits = [_name(w)]
    meta = getattr(w, "meta", None)
    if meta is not None and getattr(meta, "id", None):
        bits.append(f"sound={meta.id}")
    pad_at = getattr(w, "pad_at", None)
    if pos is not None and callable(pad_at):
        try:
            pad = pad_at(pos)
        except Exception:  # noqa: BLE001 - only ever a debug aid
            pad = None
        sid = getattr(getattr(pad, "meta", None), "id", None)
        if sid:
            bits.append(f"pad sound={sid}")
    if isinstance(w, QAbstractButton) and w.text():
        bits.append(repr(w.text()[:40]))
    elif w.accessibleName():
        bits.append(repr(w.accessibleName()[:40]))
    if isinstance(w, QTabBar) and pos is not None:
        i = w.tabAt(pos)
        bits.append(f"tab {i} {w.tabText(i)!r}")
    if isinstance(w, QAbstractSlider):
        bits.append(f"value={w.value()} down={w.isSliderDown()}")
    return " ".join(bits)


def _watch_slider(s) -> None:
    """The first time a slider is touched: log its press, release and where it ends up."""
    if s.property("debugRunWatched"):
        return
    s.setProperty("debugRunWatched", True)
    name = _name(s)
    s.sliderPressed.connect(lambda: log.debug("slider pressed %s value=%d", name, s.value()))
    s.sliderReleased.connect(lambda: log.debug("slider released %s value=%d", name, s.value()))


def _make_filter(parent):
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import (QAbstractSlider, QAbstractSpinBox, QLineEdit,
                                   QPlainTextEdit, QTextEdit, QWidget)

    typing = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
    mouse = {QEvent.Type.MouseButtonPress: "press", QEvent.Type.MouseButtonRelease: "release",
             QEvent.Type.MouseButtonDblClick: "double-click"}

    class _Input(QObject):
        """Logs input once, on the widget it's first given to (an event a widget
        doesn't take goes on to its parents: those are skipped)."""

        def __init__(self, p):
            super().__init__(p)
            self.last = None

        def eventFilter(self, obj, ev):
            try:
                t = ev.type()
                if t in mouse or t == QEvent.Type.KeyPress:
                    if not isinstance(obj, QWidget):
                        return False
                    seen = (t, ev.timestamp())
                    if seen == self.last:
                        return False
                    self.last = seen
                    if t == QEvent.Type.KeyPress:
                        key = QKeySequence(ev.keyCombination()).toString()
                        if isinstance(obj, typing) and ev.text().isprintable() and ev.text():
                            key = "(a typed character)"   # never what was typed
                        log.debug("key %s%s on %s", key,
                                  " (repeat)" if ev.isAutoRepeat() else "", _name(obj))
                        return False
                    pos = ev.position().toPoint()
                    if isinstance(obj, QAbstractSlider):
                        _watch_slider(obj)
                    log.debug("mouse %s %s at %d,%d: %s", mouse[t], ev.button().name,
                              pos.x(), pos.y(), _what(obj, pos))
            except Exception:  # noqa: BLE001 - only ever a debug aid, never in the way
                pass
            return False

    return _Input(parent)
