"""The Community tab holds still while you click through it: the filters, the order,
the categories and Sounds / Voices change the list, never where the rest sits."""
import json
import time

import pytest
from conftest import process_events
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)
from test_store import FakeStore, _sound
from test_storevoices_ui import FakeVoices, _voice

from soundboard.online.services import store


class _Store(FakeStore):
    """A long list for All, short ones for the filters (the scroll bar comes and goes),
    one empty category, the store's real category names, and the voices."""

    def __init__(self):
        super().__init__([])
        self.cats = [("memes", 1500), ("reactions", 900), ("games", 2), ("music", 120),
                     ("streamer", 40)]
        self.featured = [_sound(900 + i, name=f"Fresh {i}", author="m") for i in range(3)]
        self.voices = FakeVoices([_voice(1, up=4), _voice(2, "ai"), _voice(3, "setup")])

    def __call__(self, method, path, *a, **k):
        if path.startswith("/v1/voices"):
            return self.voices(method, path, *a, **k)
        if path.startswith("/v1/sounds?"):
            q = path.split("?")[1]
            n = {"source=members": 4, "source=links": 2, "cat=games": 0,
                 "cat=music": 6}.get(next((p for p in q.split("&")
                                           if p.startswith(("source=", "cat="))), ""), 30)
            if "source=links" in q:
                found = [_sound(i + 1, name=f"Link {i}", ext="link",
                                link="https://www.youtube.com/watch?v=abcdefghijk")
                         for i in range(n)]
            else:
                found = [_sound(i + 1, name=f"Sound number {i + 1}") for i in range(n)]
            return json.dumps({"sounds": found, "more": n >= 30}).encode()
        return super().__call__(method, path, *a, **k)


def _where(w, root):
    p = w.mapTo(root, w.rect().topLeft())
    return (p.x(), p.y(), w.width(), w.height())


def _fixed(win, t) -> dict:
    """Everything that must not move: the banner, its toolbar and filter row, the list's
    top edge, and the cards' width."""
    parts = {"banner": t.banner, "toolbar": t.toolbar, "filters": t.filters, "list": t.stack,
             "search": t.search, "category": t.cat_pick, "share": t.btn_share,
             "refresh": t.btn_reload, "order": t.sort_pick,
             **{f"mode {k}": b for k, b in t.mode_btns.items()}}
    got = {k: _where(w, win) for k, w in parts.items()}
    # (the members' strip scrolls with the list: where it is in the list)
    x, y, w, h = _where(t.highlights, win)
    got["members"] = (x, y + t.list_area.verticalScrollBar().value(), w, h,
                      t.highlights.isVisible())
    # (the list's own right edge moves with its scroll bar; the cards must not)
    rows = [r for r in t._rows if r.isVisible()]
    # (where the list starts: its first card, or the message in its place)
    top = rows[0] if rows else t.message
    got["list starts"] = top.mapTo(win, QPoint(0, 0)).y() + t.list_area.verticalScrollBar().value()
    got["card width"] = {r.width() for r in t._rows if type(r).__name__ == "SoundRow"} or None
    got["card x"] = sorted({r.mapTo(win, r.rect().topLeft()).x() for r in t._rows
                            if type(r).__name__ == "SoundRow"})[:4] or None
    return got


@pytest.mark.parametrize("width", [1920, 1700, 1100, 760, 520, 470])
def test_clicking_through_the_community_tab_moves_nothing(main_window, qapp, monkeypatch,  # noqa: F811
                                                          width):
    from soundboard.ui.rail.tabinfo import TAB_INDEX
    win = main_window
    monkeypatch.setattr(store, "_request", _Store())
    win.show()
    win.resize(width, 900)
    win.tabctl.load_tab("store")
    win.tabs.setCurrentIndex(TAB_INDEX["store"])
    t = win.store
    came, made = [], t._cards_made   # the lists that are in, by the number each was asked with
    monkeypatch.setattr(t, "_cards_made", lambda new: (made(new), came.append(new.serial)))

    def settle():
        process_events(qapp, lambda: False, timeout=0.4)

    def cat(key):
        return lambda: t.cat_pick.activated.emit(t.cat_pick.findData(key))

    assert process_events(qapp, lambda: len(t._rows) == 30 and t.highlights.rows, timeout=30)
    settle()
    first = _fixed(win, t)
    clicks = [("Community uploads", lambda: t.sources["members"].click()),
              ("Links", lambda: t.sources["links"].click()),
              ("All sounds", lambda: t.sources[""].click()),
              ("Most liked", lambda: t.sort_pick.activated.emit(1)),
              ("Newest", lambda: t.sort_pick.activated.emit(2)),
              ("Trending", lambda: t.sort_pick.activated.emit(0)),
              ("Memes", cat("memes")), ("Games (none)", cat("games")),
              ("Music", cat("music")), ("All categories", cat("")),
              ("Voices", lambda: t.mode_btns["voices"].click()),
              ("AI voices", cat("ai")), ("All voices", cat("")),
              ("Overlays", lambda: t.mode_btns["overlays"].click()),
              ("Sounds", lambda: t.mode_btns["sounds"].click()),
              ("Community uploads again", lambda: t.sources["members"].click()),
              ("All sounds again", lambda: t.sources[""].click())]
    sound_cards = set()
    for name, click in clicks:
        had = t._serial
        click()
        # (the members' strip comes and goes with the list: a busy PC takes over 0.4 s for one)
        assert process_events(qapp, lambda had=had: t._serial > had and t._serial in came,
                              timeout=30), name
        settle()
        now = _fixed(win, t)
        voices = name in ("Voices", "AI voices", "All voices", "Overlays")
        assert t.highlights.isVisible() != voices   # (it holds sounds)
        for part in first:
            if part in ("card width", "card x") or voices and part in ("members", "list starts"):
                continue
            assert now[part] == first[part], f"{width} px, {name}: {part} moved"
        if now["card width"] is not None:
            sound_cards.add((tuple(now["card width"]), tuple(now["card x"][:1])))
        assert t.filters.isVisible()   # (Voices keeps the row: only its sound chips go)
    # every list's cards as wide, and starting at the same place, with or without the
    # scroll bar, and a short row as wide as a full one
    assert len({w for w, _x in sound_cards}) == 1 and all(len(w) == 1 for w, _x in sound_cards)
    assert len({x for _w, x in sound_cards}) == 1


class _SlowStore(_Store):
    """The store as it is online: the list takes a moment, the members' strip longer."""

    def __call__(self, method, path, *a, **k):
        if path == "/v1/featured":
            time.sleep(0.8)
        elif path.startswith(("/v1/sounds?", "/v1/voices?")):
            time.sleep(0.3)
        return super().__call__(method, path, *a, **k)


def test_nothing_jumps_while_lists_load_or_when_scrolled(main_window, qapp,  # noqa: F811
                                                         monkeypatch):
    """Every frame, as a slow store answers: opening (loading, then the cards, then the
    strip's cards), quick clicks, clicks while scrolled down, an empty category. The
    banner, the strip and where the list starts never move (over the voices the strip is
    gone, with the sounds' cards and not before); scrolled down, the list stays put until
    the new one comes, then starts at its top."""
    from soundboard.ui.rail.tabinfo import TAB_INDEX
    win = main_window
    monkeypatch.setattr(store, "_request", _SlowStore())
    win.show()
    win.resize(1920, 1040)
    win.tabctl.load_tab("store")
    win.tabs.setCurrentIndex(TAB_INDEX["store"])
    t = win.store
    bar = t.list_area.verticalScrollBar()
    first: dict = {}
    seen = []

    def watch(label: str, secs: float, scrolled: int = 0):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.015)
            now = _fixed(win, t)
            seen.append(label)
            if not first:
                first.update(now)
            voices = any(type(r).__name__ == "VoiceRow" for r in t._rows)
            assert t.highlights.isVisible() != voices, label
            for part in ("banner", "toolbar", "filters", "list",
                         *(() if voices else ("members", "list starts"))):
                assert now[part] == first[part], f"{label}: {part} moved"
            # scrolled down: where it was, or (the new list come) at the top; never
            # anywhere else, nor back at the top before the new list is there
            assert bar.value() in ({0, scrolled} if scrolled else {0}), label

    watch("opening", 2.0)
    assert t._rows and t.highlights.rows
    cat = lambda k: (lambda: t.cat_pick.activated.emit(t.cat_pick.findData(k)))  # noqa: E731
    clicks = [("members", lambda: t.sources["members"].click()),
              ("links", lambda: t.sources["links"].click()),
              ("all", lambda: t.sources[""].click()),
              ("most liked", lambda: t.sort_pick.activated.emit(1)),
              ("memes", cat("memes")), ("games (none)", cat("games")), ("all cats", cat("")),
              ("voices", lambda: t.mode_btns["voices"].click()),
              ("sounds", lambda: t.mode_btns["sounds"].click())]
    for name, click in clicks:
        click()
        watch(name, 0.7)
    for name, click in clicks:   # quick, one after another
        click()
        watch("quick " + name, 0.1)
    watch("settled", 1.5)
    t.sort_pick.activated.emit(0)   # (a fresh list, not one kept)
    watch("trending", 1.0)
    for name, click in [*clicks[:2], clicks[3], clicks[4], clicks[7]]:
        t.mode_btns["sounds"].click()   # (back to the long list, to scroll it)
        t.sources[""].click()
        t.cat_pick.activated.emit(0)
        t.sort_pick.activated.emit(0)
        watch("back to all", 1.0)
        bar.setValue(300)
        QApplication.processEvents()
        at = bar.value()
        assert at > 0
        click()
        watch("scrolled " + name, 0.9, at)
        end = time.monotonic() + 10   # (a busy PC: the new list may take longer)
        while bar.value() and time.monotonic() < end:
            watch("scrolled " + name, 0.1, at)
        assert bar.value() == 0, f"scrolled {name}: the new list starts at its top"


@pytest.mark.parametrize("width", [1330, 1920])
def test_clicking_what_is_shown_does_nothing_and_no_card_or_chip_moves(
        main_window, qapp, monkeypatch, width):  # noqa: F811
    """Clicked with the mouse, frame by frame: the chip, Sounds, order or category
    already shown loads nothing and fades nothing; every card (the last row's too)
    sits where the same place in the other lists sits; the chips keep one size and
    place whichever is picked, and each has its picture."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from soundboard.ui.rail.tabinfo import TAB_INDEX
    win = main_window
    fake = _SlowStore()
    monkeypatch.setattr(store, "_request", fake)
    win.show()
    win.resize(width, 620)
    win.tabctl.load_tab("store")
    win.tabs.setCurrentIndex(TAB_INDEX["store"])
    t = win.store
    assert process_events(qapp, lambda: len(t._rows) == 30 and t.highlights.rows, timeout=10)
    process_events(qapp, lambda: False, timeout=0.5)
    assert all(not b.icon().isNull() for b in t.sources.values())

    chips = {}
    places: dict[int, tuple] = {}
    faded = []

    def look(what):
        chips.setdefault(tuple((b.mapTo(win, QPoint(0, 0)).x(), b.width(), b.height())
                               for b in t.sources.values()), what)
        bar = t.list_area.verticalScrollBar().value()
        for i, r in enumerate(t._rows):
            if r.isVisible() and r.parent() is t.list_area.widget():
                p = r.mapTo(win, QPoint(0, 0))
                where = (p.x(), p.y() + bar, r.width(), r.height())
                assert places.setdefault(i, where) == where, (what, i, places[i], where)
        if t.list_area.graphicsEffect() is not None:
            faded.append(what)

    def watch(what, act, s=0.9):
        act()
        end = time.monotonic() + s
        while time.monotonic() < end:
            QApplication.processEvents()
            look(what)
            time.sleep(0.01)

    def click(b):
        return lambda: QTest.mouseClick(b, Qt.MouseButton.LeftButton)

    def same_again(what, act):
        asked = len(fake.calls)
        faded.clear()
        watch(what, act, 0.6)
        assert not faded, f"{what}: the cards faded"
        assert not [c for c in fake.calls[asked:] if "/v1/sounds?" in c[1]
                    or "/v1/voices" in c[1]], f"{what}: the list was loaded again"

    src = t.sources
    same_again("All sounds again", click(src[""]))
    same_again("Sounds again", click(t.mode_btns["sounds"]))
    same_again("the same order", lambda: t.sort_pick.activated.emit(t.sort_pick.currentIndex()))
    same_again("the same category", lambda: t.cat_pick.activated.emit(t.cat_pick.currentIndex()))
    for key in ("members", "links", "", "links", "members", ""):
        watch(f"source {key or 'all'}", click(src[key]))
        assert process_events(qapp, lambda: t._new_cards is None, timeout=5)
        same_again(f"source {key or 'all'} again", click(src[key]))
    for _ in range(3):   # quick clicks
        for key in ("members", "links", ""):
            watch(f"quick {key or 'all'}", click(src[key]), 0.05)
    watch("settled", lambda: None)
    assert len(chips) == 1, chips


def test_no_empty_band_in_the_banner_at_any_width(main_window, qapp, monkeypatch):  # noqa: F811
    """A narrow tab put the order under the chips: Voices (no chips) and the other sites
    (no order) then kept an empty row. One row at every width, each control whole."""
    from soundboard.ui.kit.panels.panel import CONTROL_H
    from soundboard.online.services import sites
    from soundboard.ui.rail.tabinfo import TAB_INDEX
    win = main_window
    monkeypatch.setattr(store, "_request", _Store())
    monkeypatch.setattr(sites, "browse", lambda *a: ([], False))
    win.show()
    win.resize(1700, 900)
    win.tabctl.load_tab("store")
    win.tabs.setCurrentIndex(TAB_INDEX["store"])
    t = win.store
    assert process_events(qapp, lambda: len(t._rows) == 30, timeout=10)
    widths = [1700, 1300, 1000, 900, 800, 720, 640, 560, 520, 480, 440]
    heights: dict[int, set[int]] = {}
    for show in (lambda: t.set_source(""), lambda: t.set_source("soundbible"),
                 lambda: t.set_source("myinstants"), lambda: t.set_mode("voices")):
        show()
        for width in widths + widths[::-1]:
            win.resize(width, 900)
            process_events(qapp, lambda: False, timeout=0.05)
            if width <= 480 and not t.isVisible():
                continue   # (a wider font: this small, it's the mini player)
            assert t.isVisible(), width
            heights.setdefault(width, set()).add(t.banner.height())
            assert t.filters.height() <= CONTROL_H, width
            row = sorted((w for w in (*t.sources.values(), t.cat_pick, t.sort_pick,
                                      t.country_pick)
                          if w.isVisible() and w.parentWidget() is t.filters),
                         key=lambda w: w.x())
            assert row, width   # (never a row with nothing in it)
            for a, b in zip(row, row[1:], strict=False):
                assert a.geometry().right() < b.x(), width
            assert row[0].x() >= 0 and row[-1].geometry().right() < t.filters.width(), width
            assert all(c.width() >= 28 for c in t.sources.values() if c.isVisible()), width
    # (the list starts at the same height whichever is picked)
    assert all(len(h) == 1 for h in heights.values()), heights


def test_a_squeezed_tab_never_asks_for_less_than_nothing(main_window, qapp, monkeypatch):  # noqa: F811
    """A tab squeezed for a moment (the side bar makes room as the window shrinks) had less
    than no room left for the order: Qt got a width of -6 and warned three times a step."""
    from PySide6.QtCore import qInstallMessageHandler
    monkeypatch.setattr(store, "_request", _Store())
    main_window.tabctl.load_tab("store")
    t = main_window.store
    said = []
    before = qInstallMessageHandler(
        lambda _k, _c, msg: said.append(msg) if "Negative sizes" in msg else None)
    try:
        for source in ("", "myinstants"):
            t.set_source(source)
            for width in range(120, 520, 10):
                t.resize(width, 600)
                t._fit_toolbar()
    finally:
        qInstallMessageHandler(before)
    assert said == []
