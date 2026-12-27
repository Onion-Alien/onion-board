"""A small start-up panel in a soft glow of the theme's colours: Bun playing one of
his acts (ui/bun/brand/splashacts.py, a different one picked at random each launch), the app name
and three chasing dots; as the window comes up he waves goodbye. The theme is read
straight from config.json; the rest of the settings load later.

A cold start (first launch after a reboot, files not yet cached) can spend several
seconds importing and building the window, all on the UI thread. On Windows the
splash therefore isn't a Qt window: a thread of its own draws each frame into a
QImage at the monitor's real resolution (QPainter on a QImage is fine off the UI
thread) and hands it to a native layered window, so the dots keep moving
however busy the UI thread is. Elsewhere (the offscreen platform the tests use)
it's a Qt widget that `pump()` repaints: `show()` hooks the import system so every
module loaded meanwhile pumps it, and MainWindow calls `pump()` between its slower
steps. Without a Qt splash on screen `pump()` does nothing, so it's safe to call
anywhere.
"""
from __future__ import annotations

import atexit
import json
import logging
import math
import sys
import threading
import time

from PySide6.QtCore import QEventLoop, QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QCursor, QFont, QGuiApplication, QImage, QPainter,
                           QPainterPath, QPen, QRadialGradient)
from PySide6.QtWidgets import QApplication, QWidget

from soundboard import __version__
from soundboard.core import profile
from soundboard.core.diagnostics import hangwatch
from soundboard.ui.kit.appearance import theme
from soundboard.ui.bun.draw.bunny import sparkle
from soundboard.i18n import _
from soundboard.ui.bun.brand import splashacts
from soundboard.ui.kit.visuals.pixels import snap_to_pixels

log = logging.getLogger(__name__)

CARD_W, CARD_H = 240, 248   # logical px, including 8 px around the rounded panel
RARE_H = 26   # a rare launch's card is this much taller: its tier and drop rate under the dots
DOTS_Y = CARD_H - 35   # the dots' resting centre (the bar sits there too)
BUN_W, BUN_H = 80, 96
PULSE_S = 1.35   # one complete left-to-right wave
FRAME = 1 / 30   # seconds between repaints while pumping (the Qt fallback)
NATIVE_FPS = 30
NATIVE_SHARE = 0.1   # at most this much of the time goes to drawing it (frame_wait)
# while it's up, Python hands the GIL over every 1 ms instead of every 5: each frame
# takes the GIL dozens of times, and a busy UI thread would otherwise hold it 5 ms each.
# Never under 1 ms: Windows waits for it in whole milliseconds, so every waiting thread
# (this one, the stall watch) then spins a core until it's let go. At 0.5 ms, with one
# core to share, a loop of Python (the app being loaded) got 25 times less done beside it
SWITCH_S = 0.001
# with less than this for the app to ask Windows for, no frame is drawn (enough_memory):
# a frame needs well under 1 MB, the rest is for what else asks meanwhile
MEMORY_MIN = 64 << 20
# library.CONFIG_PATH, without importing library (numpy, soundfile...) this early
CONFIG = profile.base() / "config.json"

_splash: Splash | NativeSplash | None = None
_last = 0.0
_surfaces: dict[tuple, QImage] = {}   # the panel and its text, drawn once (the newest only)
_animate = True
_show = splashacts.Show()   # this launch's act (splashacts.pick, in show())
# what it says under the name ("" = Starting…) and a bar 0..1 instead of the dots
# (None = the dots): set_status, read by every frame (also on the native thread)
_status = ""
_progress: float | None = None


def card_h() -> int:
    """This launch's card height: taller on a rare launch, for its tier line."""
    return CARD_H + RARE_H if _show.odds else CARD_H


def rare() -> str | None:
    """This launch's rare Bun (a key of splashacts.RARES), or None."""
    return _show.rare


def tier_name(rare: str) -> str:
    """A rare launch's tier, as the splash names it (RARES' keys, rarest first)."""
    return {"rainbow": _("Super Rare"), "galaxy": _("Legendary"), "ice": _("Rare"),
            "gold": _("Uncommon")}[rare]


def set_status(text: str = "", progress: float | None = None):
    """Say what start-up is doing (the update as it starts: UpdateControl.update_at_start),
    with a bar when `progress` (0..1) is given; set_status() goes back to Starting…."""
    global _status, _progress
    _status, _progress = text, progress
    pump()


def _surface(w: float, h: float, scale: float, still: bool = False) -> QImage:
    """Cache the stationary panel at the monitor's resolution, including its text.
    `still`: with Bun at rest on it too (Animation effects off), so a frame only
    draws the dots instead of him again 30 times a second."""
    status = _status or _("Starting…")
    family = theme.T.get("font", theme.FONT)
    key = (w, h, scale, theme.current_name, tuple(theme.T.items()), family, status,
           _show.rare, id(_show) if still else None)
    img = _surfaces.get(key)
    if img is None:
        img = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        try:
            p.scale(scale, scale)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.T["panel"]))
            p.drawRoundedRect(QRectF(8, 8, w - 16, h - 16), 16, 16)
            _paint_glow(p, QRectF(8, 8, w - 16, h - 16))
            font = QFont(family)
            font.setPixelSize(18)
            font.setWeight(QFont.Weight.DemiBold)
            p.setFont(font)
            p.setPen(QColor(theme.T["text_hi"]))
            p.drawText(QRectF(20, 142, w - 40, 26), Qt.AlignmentFlag.AlignCenter, "Onion Board")
            # the version small in the top right corner: the name stays dead centre
            vfont = QFont(family)
            vfont.setPixelSize(10)
            p.setFont(vfont)
            p.setPen(QColor(theme.T["muted"]))
            p.drawText(QRectF(20, 16, w - 40, 14),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"v{__version__}")
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.Normal)
            p.setFont(font)
            p.setPen(QColor(theme.T["muted"]))
            p.drawText(QRectF(20, 171, w - 40, 22), Qt.AlignmentFlag.AlignCenter, status)
            if _show.odds:   # a rare launch: tier and drop rate under the dots, in sparkles
                glow = QColor(splashacts.RARES[str(_show.rare)][2])
                font.setPixelSize(12)
                font.setWeight(QFont.Weight.Bold)
                p.setFont(font)
                p.setPen(glow)
                line = f"{tier_name(str(_show.rare))} · 1/{_show.odds}"
                y = DOTS_Y + 18   # clear of the dots' hop, as far again from the panel's edge
                p.drawText(QRectF(20, y, w - 40, 18), Qt.AlignmentFlag.AlignCenter, line)
                half = p.fontMetrics().horizontalAdvance(line) / 2
                for side in (-1, 1):
                    sparkle(p, w / 2 + side * (half + 10), y + 9, 4.5, glow)
            if still:
                _clip_to_stage(p, w, h)
                splashacts.still(p, _show, _bun_rect(w))
        finally:
            p.end()
        # an update's every percent is a panel of its own: a hundred kept took 24 MB
        # (four times that at a display scale of 200 %)
        _surfaces.clear()
        _surfaces[key] = img
    return img


# the card's soft wash of the theme's colours: (centre x, centre y, radius) as fractions
# of the panel, which colour, how strong on a dark theme (light themes get 60 % of it)
GLOW = (((0.5, 0.05, 0.75), "accent", 0.22), ((1.0, 1.0, 0.7), "accent2", 0.12))


def _paint_glow(p: QPainter, panel: QRectF):
    """A soft glow of the theme's two accent colours over the panel: the accent behind
    Bun, the second one rising from a bottom corner. High Contrast keeps its flat panel."""
    if not theme.polished():
        return
    light = theme.is_light_colour(theme.T["panel"])
    path = QPainterPath()
    path.addRoundedRect(panel, 16, 16)
    for (cx, cy, r), key, strength in GLOW:
        g = QRadialGradient(QPointF(panel.x() + cx * panel.width(),
                                    panel.y() + cy * panel.height()), r * panel.height())
        c = QColor(theme.T.get(key, theme.T["accent"]))
        c.setAlphaF(strength * (0.6 if light else 1.0))
        g.setColorAt(0, c)
        c.setAlphaF(0)
        g.setColorAt(1, c)
        p.fillPath(path, g)


def _bun_rect(w: float) -> QRectF:
    return QRectF((w - BUN_W) / 2, 30, BUN_W, BUN_H)


def _clip_to_stage(p: QPainter, w: float, h: float):
    """His act stays on the panel, above the name."""
    room = QPainterPath()
    room.addRoundedRect(QRectF(8, 8, w - 16, h - 16), 16, 16)
    above = QPainterPath()
    above.addRect(QRectF(0, 0, w, 140))
    p.setClipPath(room.intersected(above))


def fade(leaving: float | None) -> float:
    """How solid the splash is `leaving` 0..1 through his goodbye: the whole window
    fades in its last part (fading Bun's shapes one by one shows them through each
    other)."""
    return 1.0 if leaving is None else min(1.0, max(0.0, (1 - leaving) / 0.45))


def paint_frame(p: QPainter, t: float, w: float, h: float, scale: float = 1.0,
                leaving: float | None = None):
    """The panel, Bun's act `t` seconds in and an accent, growing hop travelling across
    the dots. `leaving` 0..1: his goodbye instead (the window fades it out: `fade`)."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    # Bun at rest is in the cached panel then (not Rainbow Bun: his fur changes colour)
    bun_cached = leaving is None and not _animate and _show.rare != "rainbow"
    p.drawImage(QRectF(0, 0, w, h), _surface(w, h, scale, still=bun_cached))
    _show.t = t
    glow = _show.glow
    if glow is not None:   # a rare launch: a soft glow round the panel, pulsing
        pulse = 0.75 + 0.25 * math.sin(2 * math.pi * t / 1.2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(8):
            c = QColor(glow)
            c.setAlphaF(pulse * (0.9 if i == 0 else 0.42 * (1 - i / 8) ** 2))
            p.setPen(QPen(c, 2.0 if i == 0 else 1.2))
            p.drawRoundedRect(QRectF(8 - i * 0.9, 8 - i * 0.9, w - 16 + i * 1.8,
                                     h - 16 + i * 1.8), 16 + i * 0.9, 16 + i * 0.9)
        p.setPen(Qt.PenStyle.NoPen)
    if not bun_cached:
        p.save()
        _clip_to_stage(p, w, h)
        if leaving is not None:
            splashacts.goodbye(p, _show, leaving, _bun_rect(w))
        elif _animate:
            splashacts.draw(p, _show, t, _bun_rect(w))
        else:
            splashacts.still(p, _show, _bun_rect(w))
        p.restore()
    p.setPen(Qt.PenStyle.NoPen)
    accent = QColor(theme.T["accent"])
    resting = QColor(theme.T["muted"])
    progress = _progress
    if progress is not None:   # a bar where the dots were
        bar = QRectF(40, DOTS_Y - 3, w - 80, 6)
        p.setBrush(QColor(theme.T.get("border", theme.T["muted"])))
        p.drawRoundedRect(bar, 3, 3)
        p.setBrush(accent)
        p.drawRoundedRect(QRectF(bar.x(), bar.y(), bar.width() * min(max(progress, 0.0), 1.0),
                                 bar.height()), 3, 3)
        return
    for i in range(3):
        # A raised cosine confined to one step gives a clear 1 -> 2 -> 3 chase,
        # with a smooth handoff and the first dot highlighted from the first frame.
        distance = ((t / PULSE_S * 3 - i + 1.5) % 3) - 1.5
        pulse = (1 + math.cos(math.pi * distance)) / 2 if abs(distance) < 1 else 0.0
        # Windows' Animation effects off: the colour still walks 1 -> 2 -> 3 so the
        # app visibly isn't stuck, but nothing grows or hops
        move = pulse if _animate else 0.0
        c = QColor.fromRgbF(*(resting.redF() + (accent.redF() - resting.redF()) * pulse,
                              resting.greenF() + (accent.greenF() - resting.greenF()) * pulse,
                              resting.blueF() + (accent.blueF() - resting.blueF()) * pulse))
        p.setBrush(c)
        radius = 3 + 2.5 * move
        p.drawEllipse(QPointF(w / 2 + (i - 1) * 16, DOTS_Y - 5 * move), radius, radius)


def frame_wait(spent: float, cost: float | None = None) -> float:
    """How long the native splash rests after a frame that took `spent` seconds, `cost` of
    them the processor's (the rest it waited for Python's lock, which costs the start
    nothing; None: all of it): the rest of its 1/NATIVE_FPS, but never less than keeps it
    to NATIVE_SHARE of the time. A frame takes ~1 ms on a fast PC (30 a second,
    unchanged); on a PC slow enough that one takes 10 ms, 30 a second would take a third
    of the time the start itself needs, so it draws fewer instead."""
    cost = spent if cost is None else cost
    return max(0.002, 1 / NATIVE_FPS - spent, cost / NATIVE_SHARE - spent)


def enough_memory() -> bool:
    """Whether Windows has room for a frame (unknown counts as yes). Without it Qt can't
    draw and ends the whole app, in the middle of a start or an update, and no `except`
    here catches that: the picture stands still instead."""
    left = hangwatch.memory_left()
    return left is None or left >= MEMORY_MIN


def _animations_enabled() -> bool:
    """Read Windows' Animation effects preference without changing any settings."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        try:
            enabled = wintypes.BOOL(1)
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
                return bool(enabled.value)
        except (AttributeError, OSError):
            pass
    return True


def fills_screen(win: tuple[int, int, int, int], screen: tuple[int, int, int, int],
                 style: int) -> bool:
    """Whether a window at `win` (left, top, right, bottom) with that window style is
    full screen on the monitor at `screen`: a game, a full-screen video. A maximised
    window with a title bar isn't, even where it covers the monitor (a taskbar that
    hides itself)."""
    covers = (win[0] <= screen[0] and win[1] <= screen[1]
              and win[2] >= screen[2] and win[3] >= screen[3])
    # WS_MAXIMIZE with WS_CAPTION
    maximised = bool(style & 0x01000000) and style & 0x00C00000 == 0x00C00000
    return covers and not maximised


def full_screen_in_front(user, screen: tuple[int, int, int, int], own) -> int:
    """The window the user is in, when it's full screen on the splash's monitor (see
    fills_screen), else 0. The desktop itself doesn't count."""
    import ctypes
    from ctypes import wintypes as wt

    front = user.GetForegroundWindow()
    if not front or front == own or front == user.GetShellWindow():
        return 0
    name = ctypes.create_unicode_buffer(64)
    user.GetClassNameW(front, name, 64)
    if name.value in ("Progman", "WorkerW"):   # the desktop, with or without a slideshow
        return 0
    rect = wt.RECT()
    if not user.GetWindowRect(front, ctypes.byref(rect)):
        return 0
    style = user.GetWindowLongW(front, -16)   # GWL_STYLE
    win = (rect.left, rect.top, rect.right, rect.bottom)
    return front if fills_screen(win, screen, style) else 0


def clicked_window(user, own) -> int:
    """The window a mouse press just went to, when the loading screen should go behind
    it, else 0. Clicking the window that already has the focus doesn't bring it in
    front again in Windows (it's active already), so without this the card stayed over
    the window the user started it from (the browser, a chat app) however often they
    clicked it. Not for the card itself (a drag), the desktop, the taskbar or anything
    always-on-top (going behind one of those would pin the card on top), nor a window
    that's already above the card."""
    import ctypes
    from ctypes import wintypes as wt

    pt = wt.POINT()
    if not user.GetCursorPos(ctypes.byref(pt)):
        return 0
    hit = user.WindowFromPoint(pt)
    root = user.GetAncestor(hit, 2) if hit else 0   # GA_ROOT
    if not root or root == own or root == user.GetShellWindow():
        return 0
    if user.GetWindowLongW(root, -20) & 0x8:   # WS_EX_TOPMOST: the taskbar, an overlay
        return 0
    name = ctypes.create_unicode_buffer(64)
    user.GetClassNameW(root, name, 64)
    if name.value in ("Progman", "WorkerW"):   # the desktop
        return 0
    h = user.GetWindow(root, 3)   # GW_HWNDPREV: is the card somewhere above it?
    while h:
        if h == own:
            return root
        h = user.GetWindow(h, 3)
    return 0


def moved_on(covered: bool, front: int, own: int, front0: int, ours: bool,
             input_since: bool) -> bool:
    """Whether the user has gone on to something else while it loaded: a window they
    brought up `covered` the card, or `front` (the window they're in) is another
    program's, not the one in front when the card came up (`front0`: where they
    started it from, or the installer's window), and they've clicked or typed since.
    Then the main window doesn't jump in front of them when it's ready."""
    if covered:
        return True
    if not front or front in (own, front0) or ours:
        return False
    return input_since


def _where_the_user_is(own: int, front0: int, shown_tick: int) -> dict:
    """moved_on's facts, read from Windows."""
    import ctypes
    from ctypes import wintypes as wt

    user = ctypes.windll.user32
    H = ctypes.c_void_p
    user.GetWindow.restype = H
    user.GetWindow.argtypes = [H, wt.UINT]
    user.GetForegroundWindow.restype = H
    user.GetWindowRect.argtypes = [H, H]
    user.IsWindowVisible.argtypes = [H]
    user.IsIconic.argtypes = [H]
    user.GetWindowLongW.argtypes = [H, ctypes.c_int]
    user.GetWindowThreadProcessId.argtypes = [H, H]
    mine = wt.RECT()
    user.GetWindowRect(H(own), ctypes.byref(mine))
    covered = False
    h = user.GetWindow(H(own), 3)   # GW_HWNDPREV: every window above it, nearest first
    while h and not covered:
        r = wt.RECT()
        cloaked = wt.DWORD(0)
        try:   # a hidden UWP window (Settings, Calculator) is "visible" but cloaked
            ctypes.windll.dwmapi.DwmGetWindowAttribute(H(h), 14, ctypes.byref(cloaked), 4)
        except OSError:
            pass
        covered = bool(user.IsWindowVisible(H(h)) and not user.IsIconic(H(h))
                       and not cloaked.value
                       and not user.GetWindowLongW(H(h), -20) & 0x8   # not always-on-top
                       and user.GetWindowRect(H(h), ctypes.byref(r))
                       and r.left < mine.right and mine.left < r.right
                       and r.top < mine.bottom and mine.top < r.bottom)
        h = user.GetWindow(H(h), 3)
    front = user.GetForegroundWindow() or 0
    pid = wt.DWORD(0)
    if front:
        user.GetWindowThreadProcessId(H(front), ctypes.byref(pid))

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

    last = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    user.GetLastInputInfo(ctypes.byref(last))
    since = (last.dwTime - shown_tick) & 0xFFFFFFFF   # tick counts wrap after 49 days
    return {"covered": covered, "front": front, "own": own, "front0": front0,
            "ours": pid.value == ctypes.windll.kernel32.GetCurrentProcessId(),
            "input_since": 0 < since < 0x80000000}


class Splash(QWidget):
    """The Qt splash, for platforms without the native one (the tests' offscreen)."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # don't take focus from a game
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Onion Board")
        self.setFixedSize(CARD_W, card_h())
        self._t0 = time.monotonic()

    def paintEvent(self, ev):
        if not enough_memory():
            return
        p = QPainter(self)
        snap_to_pixels(p)
        paint_frame(p, time.monotonic() - self._t0, self.width(), self.height(),
                    self.devicePixelRatioF())
        p.end()


class NativeSplash:
    """The Windows splash: a layered window owned by a thread that draws and shows
    every frame itself (see the module docstring). It behaves like any other window
    (Discord's and Steam's loading screens do the same): it comes up in front without
    taking the focus (behind a full-screen game the user is in), goes behind whatever
    the user clicks next, has a button on the taskbar to bring it back, and can be
    dragged anywhere by the card. There's no title bar: the card is the whole window."""

    def __init__(self):
        self._stop = threading.Event()
        self._up = threading.Event()
        self.ok = False   # the window came up and showed its first frame
        self._leave: float | None = None   # when his goodbye started (time.monotonic)
        self._switch = sys.getswitchinterval()
        self._born = time.monotonic()
        self._hwnd = 0
        self._front0 = 0   # the window in front when it came up
        self._shown_tick = 0   # GetTickCount then: input after it is the user moving on
        sys.setswitchinterval(min(SWITCH_S, self._switch))   # never coarser than the app's
        self._mine = sys.getswitchinterval()
        self._thread = threading.Thread(target=self._run, name="splash", daemon=True)
        self._thread.start()
        atexit.register(self._halt)   # never mid-frame while Python shuts down
        self._up.wait(1.0)   # the first frame is on screen (or it gave up)

    def isVisible(self) -> bool:
        return self.ok and self._thread.is_alive() and not self._stop.is_set()

    def starting(self) -> bool:
        """Its thread is still drawing the first frame (not shown yet, not given up)."""
        return not self.ok and not self._up.is_set() and self._thread.is_alive()

    def close(self, goodbye: bool = False):
        """Take it down; `goodbye`: after his wave (GOODBYE_S), without waiting for it."""
        if goodbye and _animate and self.isVisible():
            self._leave = time.monotonic()
            return
        self._halt()

    def _halt(self):
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(1.0)
        self._switch_back()

    def _switch_back(self):
        """The switch interval from before, unless it was set again meanwhile: up from
        main.py (core/startup/earlystart.py), it was there before app.py tuned it for the audio."""
        if sys.getswitchinterval() == self._mine:
            sys.setswitchinterval(self._switch)

    def in_front(self) -> bool:
        """Whether the user is still on the loading screen: nothing they clicked since
        it came up covers it, and they haven't gone to another window. The main window
        only takes the focus then (app.py); otherwise it shows behind what they're in."""
        if not self.isVisible() or not self._hwnd:
            return True
        try:
            return not moved_on(**_where_the_user_is(self._hwnd, self._front0,
                                                     self._shown_tick))
        except Exception:  # noqa: BLE001 - can't tell: as before, it comes to the front
            log.debug("splash in_front failed", exc_info=True)
            return True

    def leaving(self) -> bool:
        return self._leave is not None and self._thread.is_alive()

    def off_taskbar(self):
        """Take its taskbar button away, so the main window's comes up alone instead of
        next to it while the window shows and he waves. Not with Explorer hung: Windows
        waits for it there, however long that takes, and the main window with it."""
        if not self._hwnd:
            return
        from soundboard.win import traycalls
        if traycalls.explorer_answers(traycalls.UI_ANSWER_MS):
            drop_taskbar_button(self._hwnd)
        else:
            log.info("Explorer doesn't answer: the loading screen keeps its taskbar button")

    def deleteLater(self):
        pass

    def _run(self):
        import ctypes
        # Windows' 1 ms timer (app.fine_timer asks for it too, later): on the usual 15.6 ms
        # one, a 1 ms wait for the GIL (SWITCH_S) lasts a whole tick
        winmm = ctypes.windll.winmm
        fine = winmm.timeBeginPeriod(1) == 0
        try:
            self._loop()
        except Exception:  # noqa: BLE001 - a splash must never stop the app starting
            log.debug("native splash failed", exc_info=True)
        finally:
            if fine:
                winmm.timeEndPeriod(1)
            self._up.set()
            if self._leave is not None:   # it said goodbye on its own: tidy up after
                self._switch_back()
                if _splash is None:
                    _surfaces.clear()

    def _loop(self):
        import ctypes
        from ctypes import wintypes as wt

        user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
        H = ctypes.c_void_p
        user.CreateWindowExW.restype = H
        user.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, H, H, H, H]
        user.MonitorFromPoint.restype = H
        user.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
        user.GetMonitorInfoW.argtypes = [H, H]
        user.ShowWindow.argtypes = [H, ctypes.c_int]
        user.DestroyWindow.argtypes = [H]
        user.PeekMessageW.argtypes = [H, H, wt.UINT, wt.UINT, wt.UINT]
        user.TranslateMessage.argtypes = [H]
        user.DispatchMessageW.argtypes = [H]
        user.UpdateLayeredWindow.argtypes = [H, H, H, H, H, H, wt.DWORD, H, wt.DWORD]
        user.GetForegroundWindow.restype = H
        user.GetShellWindow.restype = H
        user.GetClassNameW.argtypes = [H, wt.LPWSTR, ctypes.c_int]
        user.GetWindowRect.argtypes = [H, H]
        user.GetWindowLongW.argtypes = [H, ctypes.c_int]
        user.SetWindowPos.argtypes = [H, H, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, wt.UINT]
        user.WindowFromPoint.restype = H
        user.WindowFromPoint.argtypes = [wt.POINT]
        user.GetAncestor.restype = H
        user.GetAncestor.argtypes = [H, wt.UINT]
        user.GetWindow.restype = H
        user.GetWindow.argtypes = [H, wt.UINT]
        user.GetAsyncKeyState.restype = ctypes.c_short
        ctypes.windll.kernel32.GetTickCount.restype = wt.DWORD
        gdi.CreateCompatibleDC.restype = H
        gdi.CreateCompatibleDC.argtypes = [H]
        gdi.CreateDIBSection.restype = H
        gdi.CreateDIBSection.argtypes = [H, H, wt.UINT, ctypes.POINTER(H), H, wt.DWORD]
        gdi.SelectObject.restype = H
        gdi.SelectObject.argtypes = [H, H]
        gdi.DeleteObject.argtypes = [H]
        gdi.DeleteDC.argtypes = [H]

        # centred on the work area of the monitor the mouse is on, at that monitor's
        # scale (the process is per-monitor DPI aware by now: Qt set that up)
        pt = wt.POINT()
        user.GetCursorPos(ctypes.byref(pt))
        mon = user.MonitorFromPoint(pt, 2)   # MONITOR_DEFAULTTONEAREST

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                        ("dwFlags", wt.DWORD)]

        mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        user.GetMonitorInfoW(mon, ctypes.byref(mi))
        dpi_x, dpi_y = wt.UINT(96), wt.UINT(96)
        try:
            ctypes.windll.shcore.GetDpiForMonitor(H(mon), 0, ctypes.byref(dpi_x),
                                                  ctypes.byref(dpi_y))
        except Exception:  # noqa: BLE001 - no per-monitor DPI: 100 %
            pass
        k = dpi_x.value / 96
        w, h = round(CARD_W * k), round(card_h() * k)
        wa = mi.rcWork
        mon_rect = mi.rcMonitor
        screen = (mon_rect.left, mon_rect.top, mon_rect.right, mon_rect.bottom)
        x = (wa.left + wa.right) // 2 - w // 2
        y = (wa.top + wa.bottom) // 2 - h // 2

        # WS_EX_LAYERED | APPWINDOW (a taskbar button, though it's a bare pop-up)
        ex = 0x80000 | 0x40000
        hwnd = user.CreateWindowExW(ex, "Static", "Onion Board", 0x80000000,   # WS_POPUP
                                    x, y, w, h, None, None, None, None)
        if not hwnd:
            return
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, H, wt.UINT, wt.WPARAM, wt.LPARAM)
        user.SetWindowLongPtrW.restype = H
        user.SetWindowLongPtrW.argtypes = [H, ctypes.c_int, H]
        user.CallWindowProcW.restype = ctypes.c_ssize_t
        user.CallWindowProcW.argtypes = [H, H, wt.UINT, wt.WPARAM, wt.LPARAM]
        user.SetCapture.argtypes = [H]
        user.GetMessagePos.restype = wt.DWORD
        base: list = [None]
        # dragging the card: where the mouse grabbed it, from its top left (None: not held).
        # Done here rather than as a title bar (HTCAPTION): Windows' own drag runs a loop
        # of its own that stops the frames, and didn't move a layered window in testing
        grab: list = [None]

        def proc(hw, m, wp, lp):
            if m == 0x84:   # WM_NCHITTEST: all of it is the card (a Static is "transparent")
                return 1   # HTCLIENT
            if m == 0x10:   # WM_CLOSE (Alt+F4 on it): it goes when the app is up
                return 0
            if m in (0x201, 0x200, 0x202, 0x215):
                at = user.GetMessagePos()   # where the mouse was then, not by now
                cur = wt.POINT(ctypes.c_short(at & 0xFFFF).value,
                               ctypes.c_short(at >> 16 & 0xFFFF).value)
                if m == 0x201:   # WM_LBUTTONDOWN
                    r = wt.RECT()
                    user.GetWindowRect(hw, ctypes.byref(r))
                    grab[0] = (cur.x - r.left, cur.y - r.top)
                    user.SetCapture(hw)
                elif m in (0x200, 0x202) and grab[0] is not None:   # moved / let go, held
                    # SWP_NOSIZE | NOZORDER | NOACTIVATE
                    user.SetWindowPos(hw, None, cur.x - grab[0][0], cur.y - grab[0][1],
                                      0, 0, 0x15)
                    if m == 0x202:   # WM_LBUTTONUP
                        grab[0] = None
                        user.ReleaseCapture()
                elif m == 0x215:   # WM_CAPTURECHANGED: something else took the mouse
                    grab[0] = None
                return 0
            return user.CallWindowProcW(base[0], hw, m, wp, lp)

        wndproc = WNDPROC(proc)   # kept alive by this frame until the window's gone
        base[0] = user.SetWindowLongPtrW(hwnd, -4, ctypes.cast(wndproc, H))   # GWLP_WNDPROC
        self._hwnd = hwnd

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                        ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                        ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte),
                        ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_ubyte)]

        bih = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w,
                               biHeight=-h, biPlanes=1, biBitCount=32)   # top-down BGRA
        dc = gdi.CreateCompatibleDC(None)
        bits = H()
        dib = gdi.CreateDIBSection(dc, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
        old = gdi.SelectObject(dc, dib)
        # premultiplied BGRA, as GDI wants
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        nbytes = w * h * 4
        size, src = wt.SIZE(w, h), wt.POINT(0, 0)
        blend = BLENDFUNCTION(0, 0, 255, 1)   # AC_SRC_OVER, per-pixel alpha
        msg = wt.MSG()
        t0 = time.monotonic()
        short = [False]   # it stood still for want of memory

        def draw() -> bool:
            """One frame; False once it's done (stopped, or his goodbye is over)."""
            start = time.monotonic()
            if self._stop.is_set():
                return False
            leaving = None
            if self._leave is not None:
                leaving = (start - self._leave) / splashacts.GOODBYE_S
                if leaving >= 1:
                    return False
            if not enough_memory():   # the last frame stays up
                if not short[0]:
                    short[0] = True
                    log.warning("loading screen: standing still, Windows is out of memory")
                return True
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            try:
                p.scale(k, k)   # drawn at the monitor's real resolution, never stretched
                paint_frame(p, start - t0, CARD_W, card_h(), k, leaving)
            finally:
                p.end()   # never leave img mid-paint: Qt aborts when it's freed
            ctypes.memmove(bits, bytes(img.constBits()), nbytes)
            blend.alpha = round(255 * fade(leaving))
            # where it is now: no position, or a frame would put a dragged card back
            user.UpdateLayeredWindow(hwnd, None, None, ctypes.byref(size),
                                     dc, ctypes.byref(src), 0, ctypes.byref(blend), 2)
            return True

        pressed = [False]   # a mouse button was down at the last look
        cost = None   # a frame's processor time: averaged, as Windows counts it in 15.6 ms steps
        try:
            while True:
                start, used = time.monotonic(), time.thread_time()
                if not draw():
                    break
                used = time.thread_time() - used
                cost = min(used, 0.005) if cost is None else cost + (used - cost) * 0.1
                if not self._up.is_set():
                    self._front0 = user.GetForegroundWindow() or 0
                    self._shown_tick = ctypes.windll.kernel32.GetTickCount()
                    user.ShowWindow(hwnd, 4)   # SW_SHOWNOACTIVATE: never takes the focus
                    # never over a game or a full-screen video the user is in: right
                    # behind it (SWP_NOSIZE | NOMOVE | NOACTIVATE)
                    if front := full_screen_in_front(user, screen, hwnd):
                        user.SetWindowPos(hwnd, H(front), 0, 0, 0, 0, 0x13)
                    else:   # in front: Windows shows a window that doesn't take the focus
                        # under the one that has it, so lift it to the top of the
                        # ordinary windows (on top, then not: it isn't kept there)
                        user.SetWindowPos(hwnd, H(-1), 0, 0, 0, 0, 0x13)   # HWND_TOPMOST
                        user.SetWindowPos(hwnd, H(-2), 0, 0, 0, 0, 0x13)   # HWND_NOTOPMOST
                    if enough_memory():
                        _set_icon(user, hwnd, k)
                    self.ok = True
                    self._up.set()
                    if (took := time.monotonic() - self._born) > 1:
                        log.info("loading screen: first frame took %.1f s", took)
                until = time.monotonic() + frame_wait(time.monotonic() - start, cost)
                while True:
                    # a mouse button just went down on another window: the card goes
                    # behind it, as any window does when you click the one under it
                    down = bool(user.GetAsyncKeyState(1) & 0x8000
                                or user.GetAsyncKeyState(2) & 0x8000)   # left, right
                    if down and not pressed[0] and (to := clicked_window(user, hwnd)):
                        user.SetWindowPos(hwnd, H(to), 0, 0, 0, 0, 0x13)   # just behind
                    pressed[0] = down
                    while user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):   # PM_REMOVE
                        user.TranslateMessage(ctypes.byref(msg))
                        user.DispatchMessageW(ctypes.byref(msg))
                    left = until - time.monotonic()
                    # held: the card follows the mouse between frames too; else a
                    # look at the buttons every 15 ms (a click is held longer than that)
                    if left <= 0 or self._stop.wait(min(left, 0.008 if grab[0] else 0.015)):
                        break
        finally:
            self._hwnd = 0
            user.DestroyWindow(hwnd)
            gdi.SelectObject(dc, old)
            gdi.DeleteObject(dib)
            gdi.DeleteDC(dc)


def _set_icon(user, hwnd, k: float):
    """The taskbar button's and Alt+Tab's picture: the logo in the theme's colours,
    as the main window's is (drawn on a QImage: this runs on the splash's thread)."""
    from soundboard.ui.kit.visuals.logo import ICON_INSET, paint_logo
    try:
        for which, px in ((1, 32), (0, 16)):   # ICON_BIG, ICON_SMALL
            sz = max(16, round(px * k))
            img = QImage(sz, sz, QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            try:
                paint_logo(p, QRectF(0, 0, sz, sz), theme.T["accent"],
                           theme.T.get("accent2", theme.T["accent"]), ICON_INSET)
            finally:
                p.end()
            user.SendMessageW(hwnd, 0x80, which, int(img.toHICON()))   # WM_SETICON
    except Exception:  # noqa: BLE001 - Windows' default picture then
        log.debug("splash icon failed", exc_info=True)


def drop_taskbar_button(hwnd: int):
    """Remove a window's taskbar button (ITaskbarList::DeleteTab); the window stays."""
    import ctypes
    from ctypes import wintypes as wt

    class GUID(ctypes.Structure):
        _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", ctypes.c_ubyte * 8)]

    def guid(a, b, c, d):
        return GUID(a, b, c, (ctypes.c_ubyte * 8)(*d))

    tail = (0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90)
    clsid = guid(0x56FDF344, 0xFD6D, 0x11D0, tail)   # CLSID_TaskbarList
    iid = guid(0x56FDF342, 0xFD6D, 0x11D0, tail)     # IID_ITaskbarList
    ole = ctypes.windll.ole32
    ole.CoInitializeEx(None, 2)   # COINIT_APARTMENTTHREADED; Qt's thread already is
    obj = ctypes.c_void_p()
    if ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid),
                            ctypes.byref(obj)) or not obj:   # CLSCTX_INPROC_SERVER
        return
    vtbl = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0],
                       ctypes.POINTER(ctypes.c_void_p))

    def call(i, *args):
        f = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p,
                               *[ctypes.c_void_p] * len(args))(vtbl[i])
        return f(obj, *args)

    try:
        call(3)                                # HrInit
        call(5, ctypes.c_void_p(hwnd))         # DeleteTab
    finally:
        call(2)                                # Release


def off_taskbar():
    """Take the loading screen's taskbar button away (just before the main window
    shows: two "Onion Board" buttons for a moment otherwise)."""
    if isinstance(_splash, NativeSplash):
        try:
            _splash.off_taskbar()
        except Exception:  # noqa: BLE001 - only a button for a moment longer
            log.debug("splash off_taskbar failed", exc_info=True)


def in_front() -> bool:
    """Whether the user is still on the loading screen (NativeSplash.in_front); yes
    where it can't tell (no splash, the Qt one)."""
    return not isinstance(_splash, NativeSplash) or _splash.in_front()


class _PumpOnImport:
    """A meta-path finder that finds nothing: it only pumps the splash each time a
    module is imported, which is most of what a cold start spends its time on."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        pump()
        return None


def show() -> Splash | NativeSplash:
    """Put the splash up, centred on the screen the mouse is on."""
    global _splash, _animate, _show
    _animate = _animations_enabled()
    set_status()
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
        theme.set_current(cfg.get("theme", ""))
        _updated(str(cfg.get("update_pending") or ""))
    except Exception:  # noqa: BLE001 - first launch, or unreadable: the default theme
        pass
    _show = splashacts.pick()   # after the theme: his outfit is the theme's
    if QGuiApplication.platformName() == "windows":
        _splash = NativeSplash()   # draws itself on its own thread: nothing to pump
        if _splash.ok or _splash.starting():
            # still on its first frame after a second (a first launch right after
            # installing can be that slow): keep it, it comes up when that's drawn. The
            # Qt one instead only drew while the UI thread had time, which a start that
            # slow doesn't have: nothing at all showed for a minute.
            if not _splash.ok:
                log.info("loading screen: first frame not drawn after 1 s; still coming")
            return _splash
        _splash.close()   # it couldn't (no window): the Qt one instead
    _splash = Splash()
    screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        _splash.move(geo.center().x() - CARD_W // 2, geo.center().y() - card_h() // 2)
    _splash.show()
    _splash.repaint()
    QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    sys.meta_path.insert(0, _PumpOnImport)
    return _splash


def _updated(pending: str):
    """The first start after an update: "Updated to X" instead of Starting…."""
    if pending and pending == __version__:
        set_status(_("Updated to {version}", version=__version__))


def pump():
    """Repaint the Qt splash if a frame's time has passed (UI thread only)."""
    global _last
    if not isinstance(_splash, Splash) or threading.current_thread() is not threading.main_thread():
        return
    now = time.monotonic()
    if now - _last < FRAME:
        return
    _last = now
    if enough_memory():   # (else the last frame stays up)
        _splash.update()
    QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)


def close(goodbye: bool = False):
    """Take the splash down (the window is up, or start-up failed). `goodbye`: the
    window is up, so Bun waves first (on Windows, on the splash's own thread: this
    returns at once)."""
    global _splash
    try:
        sys.meta_path.remove(_PumpOnImport)
    except ValueError:
        pass
    leaving = False
    if isinstance(_splash, NativeSplash):
        _splash.close(goodbye)
        leaving = _splash.leaving()
    elif _splash is not None:
        _splash.close()
        _splash.deleteLater()
    _splash = None
    if not leaving:   # (still drawing his wave: its thread clears them when it's done)
        _surfaces.clear()
