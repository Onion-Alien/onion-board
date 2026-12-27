"""The start-up splash (ui/bun/brand/splash.py): up while starting, pumped by imports, gone
after."""
import sys
import time

import pytest

from soundboard.ui.bun.brand import splash


def test_pump_without_splash_does_nothing(qapp):
    assert splash._splash is None
    splash.pump()   # must not raise or show anything


def test_show_pump_close(qapp):
    s = splash.show()
    try:
        assert s.isVisible()
        assert splash._PumpOnImport in sys.meta_path
        splash._last = 0.0
        splash.pump()
        assert splash._PumpOnImport.find_spec("no_such_module_xyz") is None
        img = s.grab().toImage()
        assert not img.isNull() and img.width() == splash.CARD_W
    finally:
        splash.close()
    assert splash._splash is None
    assert splash._PumpOnImport not in sys.meta_path
    splash.close()   # twice is fine (start-up failure path, then the normal one)


def test_splash_follows_the_saved_theme(qapp, tmp_path, monkeypatch):
    from soundboard.ui.kit.appearance import theme
    cfg = tmp_path / "config.json"
    cfg.write_text('{"theme": "Toxic"}', encoding="utf-8")
    monkeypatch.setattr(splash, "CONFIG", cfg)
    try:
        s = splash.show()
        assert theme.current_name == "Toxic"
        img = s.grab().toImage()
        assert img.pixelColor(0, 0).alpha() == 0   # transparent outside the rounded panel
        # bottom left: past both of the theme glow's blobs, the plain panel colour
        assert img.pixelColor(20, splash.CARD_H - 20).name() == theme.T["panel"]
    finally:
        splash.close()
        theme.set_current(theme.DEFAULT)


def test_frames_draw_at_any_scale(qapp):
    """The native splash paints paint_frame() at the monitor's own scale."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    for k in (1.0, 1.25, 2.0):
        img = QImage(round(splash.CARD_W * k), round(splash.CARD_H * k),
                     QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.scale(k, k)
        splash.paint_frame(p, 0.3, splash.CARD_W, splash.CARD_H, k)
        p.end()
        assert img.pixelColor(0, 0).alpha() == 0
        assert any(img.pixelColor(x, img.height() // 2).alpha() == 255
                   for x in range(img.width()))   # the panel is solid


def _panel(x, y):
    """The bare panel's colour at (x, y): its theme glow, with nothing drawn over it."""
    return splash._surface(splash.CARD_W, splash.card_h(), 1.0).pixelColor(x, y).name()


def _frame(t):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    img = QImage(splash.CARD_W, splash.card_h(), QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    splash.paint_frame(p, t, splash.CARD_W, splash.card_h())
    p.end()
    return img


def test_bun_acts_while_the_text_stays_put(qapp, monkeypatch):
    """Bun moves (his act), the name and status don't, and nothing he does reaches
    the text below him."""
    from soundboard.ui.bun.brand import splashacts
    monkeypatch.setattr(splash, "_animate", True)
    for act in splashacts.ACTS:
        monkeypatch.setattr(splash, "_show", splashacts.Show(act=act))
        frames = [_frame(t) for t in (0.0, 0.31, 0.77, 1.4)]
        assert any(a.copy(0, 0, a.width(), 140) != b.copy(0, 0, b.width(), 140)
                   for a, b in zip(frames, frames[1:])), act   # he moves
        for img in frames[1:]:
            assert img.copy(0, 141, img.width(), 50) == frames[0].copy(0, 141, img.width(), 50), act
    assert splash.CARD_W <= 240 and splash.CARD_H <= 248


def test_pick_rare_and_seasonal():
    import datetime
    import random

    from soundboard.style import bunnyfit
    from soundboard.ui.bun.brand import splashacts
    day = datetime.datetime(2026, 6, 1, 14)
    seen = {splashacts.pick(day, random.Random(i)).act for i in range(400)}
    assert seen == set(splashacts.ACTS)   # every act turns up
    rares = [splashacts.pick(day, random.Random(i)) for i in range(4000)]
    golds = sum(r.rare == "gold" for r in rares)
    assert 40 < golds < 130   # about 1 in 50
    assert all(r.act != "robo" for r in rares if r.rare)   # (Robo-Bun keeps his metal)
    assert [odds for odds, *_ in splashacts.RARES.values()] == [50000, 5000, 500, 50]
    assert all(splashacts.pick(day, random.Random(i)).outfit is None for i in range(20))
    xmas = splashacts.pick(datetime.datetime(2026, 12, 20, 14), random.Random(1))
    assert xmas.outfit is not None and "santa" in xmas.outfit
    assert not (set(xmas.outfit) - {"santa"}) & bunnyfit.HATS   # his own hat off
    october = splashacts.pick(datetime.datetime(2026, 10, 31, 14), random.Random(1))
    assert october.outfit is not None and "fangs" in october.outfit
    if "witch_hat" in bunnyfit.PIECES:   # (the Halloween theme's hat)
        assert "witch_hat" in october.outfit
    night = [splashacts.pick(datetime.datetime(2026, 6, 1, 23), random.Random(i)).act
             for i in range(300)]
    assert night.count("sleepy") > 100   # sleepy is the favourite at night


def test_goodbye_fades_out(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    monkeypatch.setattr(splash, "_animate", True)

    def leaving(u):
        img = QImage(splash.CARD_W, splash.CARD_H, QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        p = QPainter(img)
        splash.paint_frame(p, 0, splash.CARD_W, splash.CARD_H, 1.0, u)
        p.end()
        return img
    start, mid = leaving(0.0), leaving(0.4)
    assert start.pixelColor(20, 20).alpha() == 255
    assert start.copy(0, 0, start.width(), 140) != mid.copy(0, 0, mid.width(), 140)  # waving
    assert splash.fade(None) == splash.fade(0.5) == 1.0
    assert 0 < splash.fade(0.8) < 1 and splash.fade(1.0) == 0.0   # the window fades out


def test_reduced_motion_keeps_bun_still(qapp, monkeypatch):
    monkeypatch.setattr(splash, "_animate", False)
    a, b = _frame(0), _frame(0.77)
    assert a.copy(0, 0, a.width(), 140) == b.copy(0, 0, b.width(), 140)


def test_highlight_and_hop_travel_left_to_right(qapp, monkeypatch):
    from PySide6.QtGui import QColor

    from soundboard.ui.kit.appearance import theme

    monkeypatch.setattr(splash, "_animate", True)
    accent = QColor(theme.T["accent"])
    resting = QColor(theme.T["muted"])
    for active in range(3):
        img = _frame(active * splash.PULSE_S / 3)
        for dot in range(3):
            x = splash.CARD_W // 2 + (dot - 1) * 16
            if dot == active:
                assert img.pixelColor(x, 208) == accent
                assert img.pixelColor(x + 4, 208) == accent   # visibly larger
            else:
                assert img.pixelColor(x, 213) == resting
                assert img.pixelColor(x, 205).name() == _panel(x, 205)
    a, b = _frame(0), _frame(splash.PULSE_S)
    assert a.copy(0, 200, a.width(), 48) == b.copy(0, 200, b.width(), 48)   # seamless repeat


def test_reduced_motion_moves_only_the_colour(qapp, monkeypatch):
    """Animation effects off: the highlight still walks, but no dot grows or hops."""
    from PySide6.QtGui import QColor

    from soundboard.ui.kit.appearance import theme

    monkeypatch.setattr(splash, "_animate", False)
    accent = QColor(theme.T["accent"])
    resting = QColor(theme.T["muted"])
    for active in range(3):
        img = _frame(active * splash.PULSE_S / 3)
        for dot in range(3):
            x = splash.CARD_W // 2 + (dot - 1) * 16
            assert img.pixelColor(x, 213) == (accent if dot == active else resting)
            assert img.pixelColor(x + 4, 213).name() == _panel(x + 4, 213)   # same size
            assert img.pixelColor(x, 208).name() == _panel(x, 208)   # no hop
    assert _frame(0) != _frame(splash.PULSE_S / 3)


def test_windows_animation_preference(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    monkeypatch.setattr(splash.sys, "platform", "win32")

    def preference(action, param, result, flags):
        assert action == 0x1042
        result._obj.value = 0
        return 1

    user = SimpleNamespace(SystemParametersInfoW=preference)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user), raising=False)
    assert not splash._animations_enabled()
    user.SystemParametersInfoW = lambda *args: 0   # unavailable: retain the default
    assert splash._animations_enabled()


def test_rare_launch_glows_and_shows_its_drop_rate(qapp, monkeypatch):
    """A rare launch: a glow round the panel (in the margin a plain one leaves clear)
    and its tier and drop rate under the dots, on a taller card; each tier its own look."""
    from soundboard.ui.bun.brand import splashacts
    monkeypatch.setattr(splash, "_animate", True)
    plain = _frame(0.3)
    assert plain.pixelColor(4, splash.CARD_H // 2).alpha() == 0
    looks = set()
    for rare in splashacts.RARES:
        monkeypatch.setattr(splash, "_show", splashacts.Show(act="hop", rare=rare))
        splash._surfaces.clear()
        img = _frame(0.3)
        assert img.pixelColor(5, splash.CARD_H // 2).alpha() > 0, rare   # the glow
        assert img.height() == splash.CARD_H + splash.RARE_H, rare   # room for its line
        assert img.copy(0, 228, img.width(), 22) != plain.copy(0, 228, img.width(), 22), rare
        looks.add(img.copy(80, 30, 80, 96).bits().tobytes())
    assert len(looks) == len(splashacts.RARES)
    assert len({splash.tier_name(r) for r in splashacts.RARES}) == len(splashacts.RARES)
    splash._surfaces.clear()


def test_rare_tiers_sit_end_to_end():
    """Each tier is exactly 1/odds of the roll: its edges, and nothing past the last."""
    from soundboard.ui.bun.brand import splashacts
    edge = 0.0
    for name, (odds, *_) in splashacts.RARES.items():
        start, edge = edge, edge + 1 / odds
        assert splashacts.rare_for(start) == name
        assert splashacts.rare_for(edge - 1e-12) == name
    assert splashacts.rare_for(edge) is None
    assert splashacts.rare_for(0.5) is None and splashacts.rare_for(0.999999) is None
    assert abs(edge - (1 / 50 + 1 / 500 + 1 / 5000 + 1 / 50000)) < 1e-15   # ~2.2 % in all


def test_rare_odds_hold_over_millions_of_launches():
    """Rolled the way pick() rolls: each tier within 6 standard deviations of 1/odds
    (2 million launches: gold 40000 +- 1200, ice 4000 +- 380, galaxy 400 +- 120,
    rainbow 40 +- 38), so a 1/500 can't really be a 1/10."""
    import math
    import random

    from soundboard.ui.bun.brand import splashacts
    n = 2_000_000
    rng = random.Random(20261018)
    counts = dict.fromkeys(splashacts.RARES, 0)
    for _ in range(n):
        rare = splashacts.rare_for(rng.random())
        if rare:
            counts[rare] += 1
    for name, (odds, *_) in splashacts.RARES.items():
        expected = n / odds
        assert abs(counts[name] - expected) <= 6 * math.sqrt(expected), (name, counts[name])


def test_panel_has_the_themes_soft_glow(qapp, monkeypatch):
    """The panel isn't one flat colour: the theme's accent glows behind Bun and fades
    out lower down. High Contrast keeps its flat panel."""
    from soundboard.ui.kit.appearance import theme
    from soundboard.ui.bun.brand import splashacts
    monkeypatch.setattr(splash, "_show", splashacts.Show(act="hop"))
    try:
        for name, glows in (("Dark", True), ("High Contrast", False)):
            theme.set_current(name)
            splash._surfaces.clear()
            img = splash._surface(splash.CARD_W, splash.CARD_H, 1.0)
            top, bottom = img.pixelColor(30, 20), img.pixelColor(30, splash.CARD_H - 20)
            assert (top != bottom) == glows, name
    finally:
        theme.set_current("")
        splash._surfaces.clear()


class _SlowNative:
    """A NativeSplash whose thread is still on its first frame after the 1 s wait."""
    def __init__(self, alive=True):
        self.ok, self._alive, self.closed = False, alive, False

    def starting(self):
        return self._alive

    def close(self, goodbye=False):
        self.closed = True


def test_a_slow_first_frame_keeps_the_native_splash(qapp, monkeypatch):
    # a first launch right after installing drew its first frame late: the native one
    # stays (it shows when drawn) instead of the Qt one, which only drew while the UI
    # thread had time -- a start that slow showed nothing at all
    monkeypatch.setattr(splash.QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    monkeypatch.setattr(splash, "NativeSplash", _SlowNative)
    try:
        s = splash.show()
        assert isinstance(s, _SlowNative) and not s.closed
    finally:
        monkeypatch.setattr(splash, "_splash", None)


def test_a_native_splash_that_failed_falls_back_to_qt(qapp, monkeypatch):
    monkeypatch.setattr(splash.QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    class _Failed(_SlowNative):
        def __init__(self):
            super().__init__(alive=False)
    monkeypatch.setattr(splash, "NativeSplash", _Failed)
    try:
        s = splash.show()
        assert isinstance(s, splash.Splash)
    finally:
        splash.close()


def test_frame_wait_keeps_30_a_second_on_a_fast_pc():
    # a 1 ms frame: the rest of its 1/30 s, as before
    assert abs(splash.frame_wait(0.001) - (1 / splash.NATIVE_FPS - 0.001)) < 1e-9


def test_frame_wait_draws_fewer_when_a_frame_is_slow():
    # a 10 ms frame on a slow PC: it rests long enough to take at most NATIVE_SHARE
    spent = 0.010
    wait = splash.frame_wait(spent)
    assert spent / (spent + wait) <= splash.NATIVE_SHARE + 1e-9
    assert splash.frame_wait(0.5) > 0   # a frame over its whole budget still rests


def test_frame_wait_counts_the_drawing_not_the_wait_for_pythons_lock():
    # 30 ms for a 1 ms frame: the rest was a wait for the thread loading the app. Counted
    # as drawing, he moved 4 times a second beside it instead of 20
    assert abs(splash.frame_wait(0.030, 0.001) - (1 / splash.NATIVE_FPS - 0.030)) < 1e-9
    assert 0 < splash.frame_wait(0.080, 0.001) < 0.01
    wait = splash.frame_wait(0.040, 0.010)   # a slow PC, whatever it waited
    assert 0.010 / (0.040 + wait) <= splash.NATIVE_SHARE + 1e-9


def test_no_thread_spins_for_pythons_lock_while_the_app_loads():
    """Windows waits for the lock in whole milliseconds: handed over every 0.5 ms, each
    thread waiting for it spun a core. With one core to share, that was the core the app
    loads on."""
    assert splash.SWITCH_S >= 0.001


def test_still_bun_is_drawn_once_not_every_frame(qapp, monkeypatch):
    # Animation effects off: Bun at rest goes into the cached panel, so the frames
    # after the first only draw the dots (not him again, 30 times a second)
    from PySide6.QtGui import QImage, QPainter
    from soundboard.ui.bun.brand import splashacts
    calls = []
    real = splashacts.still
    monkeypatch.setattr(splashacts, "still", lambda *a: (calls.append(1), real(*a)))
    monkeypatch.setattr(splash, "_animate", False)
    monkeypatch.setattr(splash, "_show", splashacts.Show(act=next(iter(splashacts.ACTS))))
    splash._surfaces.clear()
    img = QImage(splash.CARD_W, splash.card_h(), QImage.Format.Format_ARGB32_Premultiplied)
    try:
        for i in range(5):
            p = QPainter(img)
            splash.paint_frame(p, i / 30, splash.CARD_W, splash.card_h())
            p.end()
        assert len(calls) == 1
    finally:
        splash._surfaces.clear()


SCREEN = (0, 0, 1920, 1080)


def test_a_game_fills_the_screen_and_a_maximised_window_does_not():
    assert splash.fills_screen(SCREEN, SCREEN, 0x80000000)   # borderless: a bare pop-up
    assert splash.fills_screen((-1, -1, 1921, 1081), SCREEN, 0x80000000)
    assert not splash.fills_screen((100, 100, 900, 700), SCREEN, 0x80000000)   # windowed
    assert not splash.fills_screen((0, 0, 1920, 1040), SCREEN, 0x00CF0000)   # above the taskbar
    # maximised over a taskbar that hides itself: it covers the monitor, with a title bar
    assert not splash.fills_screen((-8, -8, 1928, 1088), SCREEN, 0x01CF0000)
    # the second monitor's game isn't on the splash's monitor
    assert not splash.fills_screen((1920, 0, 3840, 1080), SCREEN, 0x80000000)


class _User:
    """user32 with one window in front."""

    def __init__(self, front, rect=SCREEN, style=0x80000000, cls="UnrealWindow", shell=7):
        self.front, self.rect, self.style, self.cls, self.shell = front, rect, style, cls, shell

    def GetForegroundWindow(self):
        return self.front

    def GetShellWindow(self):
        return self.shell

    def GetClassNameW(self, hwnd, buf, n):
        buf.value = self.cls

    def GetWindowRect(self, hwnd, ref):
        r = ref._obj
        r.left, r.top, r.right, r.bottom = self.rect
        return 1

    def GetWindowLongW(self, hwnd, index):
        return self.style


def test_the_splash_goes_behind_a_full_screen_game_only():
    # a reported start "in game": the always-on-top splash sat mid-screen over the game
    assert splash.full_screen_in_front(_User(42), SCREEN, own=1) == 42
    assert splash.full_screen_in_front(_User(42, rect=(200, 100, 1200, 800)), SCREEN, own=1) == 0
    assert splash.full_screen_in_front(_User(42, rect=(-8, -8, 1928, 1088), style=0x01CF0000),
                                       SCREEN, own=1) == 0
    assert splash.full_screen_in_front(_User(None), SCREEN, own=1) == 0   # nothing in front
    # the desktop covers the monitor too: the splash stays on top of it
    assert splash.full_screen_in_front(_User(7), SCREEN, own=1) == 0
    assert splash.full_screen_in_front(_User(42, cls="WorkerW"), SCREEN, own=1) == 0


class _Stack:
    """user32 with windows stacked top to bottom, the mouse over `under`."""

    def __init__(self, order, under, ex=0, cls="Chrome_WidgetWin_1", shell=7):
        self.order, self.under, self.ex, self.cls, self.shell = order, under, ex, cls, shell

    def GetCursorPos(self, ref):
        return 1

    def WindowFromPoint(self, pt):
        return self.under

    def GetAncestor(self, hwnd, how):
        return hwnd

    def GetShellWindow(self):
        return self.shell

    def GetWindowLongW(self, hwnd, index):
        return self.ex

    def GetClassNameW(self, hwnd, buf, n):
        buf.value = self.cls

    def GetWindow(self, hwnd, how):   # GW_HWNDPREV: the one above it
        i = self.order.index(hwnd)
        return self.order[i - 1] if i else None


def test_a_click_on_the_window_under_the_card_puts_the_card_behind_it():
    # reported: started from a chat app, the card came up over it and stayed there
    # however often they clicked the app (it had the focus already, so Windows didn't
    # bring it in front again)
    assert splash.clicked_window(_Stack([1, 42], under=42), own=1) == 42
    assert splash.clicked_window(_Stack([42, 1], under=42), own=1) == 0   # already above
    assert splash.clicked_window(_Stack([1, 42], under=1), own=1) == 0   # a drag of the card
    assert splash.clicked_window(_Stack([1, 7], under=7), own=1) == 0   # the desktop
    assert splash.clicked_window(_Stack([1, 42], under=42, cls="WorkerW"), own=1) == 0
    # the taskbar is always on top: going behind it would pin the card on top too
    assert splash.clicked_window(_Stack([42, 1], under=42, ex=0x8), own=1) == 0
    assert splash.clicked_window(_Stack([1], under=None), own=1) == 0


def test_the_window_only_jumps_in_front_while_the_user_is_on_the_loading_screen():
    on = dict(covered=False, front=5, own=5, front0=3, ours=False, input_since=True)
    assert not splash.moved_on(**on)   # they clicked the loading screen itself
    assert not splash.moved_on(**{**on, "front": 3})   # still where they started it from
    assert not splash.moved_on(**{**on, "front": 9, "ours": True})   # another of our windows
    assert not splash.moved_on(**{**on, "front": 0})   # nothing in front
    # Windows moved the focus by itself (the installer closed): no click or key since
    assert not splash.moved_on(**{**on, "front": 9, "input_since": False})
    assert splash.moved_on(**{**on, "front": 9})   # went to the browser and used it
    assert splash.moved_on(**{**on, "covered": True})   # brought a window over the card


def test_with_no_native_loading_screen_the_window_comes_to_the_front(monkeypatch):
    monkeypatch.setattr(splash, "_splash", None)
    assert splash.in_front()


def test_an_updates_percentages_keep_one_panel(qapp, monkeypatch):
    # each "Updating to X... 37%" is a panel of its own: all of them stayed in memory
    # until the window was up, on PCs that had none left
    monkeypatch.setattr(splash, "_status", "")
    splash._surfaces.clear()
    try:
        for pct in range(20):
            monkeypatch.setattr(splash, "_status", f"Updating {pct}%")
            _frame(0.0)
        assert len(splash._surfaces) == 1
    finally:
        splash._surfaces.clear()


def test_the_qt_loading_screen_draws_nothing_when_out_of_memory(qapp, monkeypatch):
    """The one for where Windows' own can't come up."""
    from soundboard.core.diagnostics import hangwatch
    drawn = []
    left = [1 << 20]
    real = splash.paint_frame
    monkeypatch.setattr(splash, "paint_frame", lambda *a: (drawn.append(1), real(*a)))
    monkeypatch.setattr(hangwatch, "memory_left", lambda: left[0])
    s = splash.show()
    try:
        assert isinstance(s, splash.Splash) and s.isVisible()
        for _ in range(3):
            splash._last = 0.0
            splash.pump()
        assert not drawn
        left[0] = 1 << 30
        splash._last = 0.0
        splash.pump()
        assert drawn
    finally:
        splash.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own loading screen")
def test_no_frame_is_drawn_when_windows_is_out_of_memory(qapp, monkeypatch):
    """Qt can't draw without memory and ends the whole app (C++'s abort, in the middle of
    an update): the loading screen stands still until there's some again."""
    from soundboard.core.diagnostics import hangwatch
    drawn, icons = [], []
    left: list[int | None] = [1 << 20]
    monkeypatch.setattr(splash, "paint_frame", lambda *a: drawn.append(1))   # (see-through)
    monkeypatch.setattr(splash, "_set_icon", lambda *a: icons.append(1))
    monkeypatch.setattr(hangwatch, "memory_left", lambda: left[0])
    s = splash.NativeSplash()
    try:
        assert s.ok   # up all the same: the start goes on
        time.sleep(0.2)
        assert not drawn and not icons
        left[0] = 1 << 30
        end = time.monotonic() + 5
        while not drawn and time.monotonic() < end:
            time.sleep(0.02)
        assert drawn
        left[0] = None   # Windows doesn't say: drawn as ever
        assert splash.enough_memory()
        left[0] = 0
        s._leave = time.monotonic()   # his goodbye ends without a frame of it too
        s._thread.join(5)
        assert not s._thread.is_alive()
    finally:
        s.close()
