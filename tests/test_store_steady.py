"""The Community tab holds still while you click through it: the filters, the order,
the categories and Sounds / Voices change the list, never where the rest sits."""
import json

import pytest
from conftest import process_events
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)
from test_store import FakeStore, _sound
from test_storevoices_ui import FakeVoices, _voice

from soundboard.online import store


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
    # (the list's own right edge moves with its scroll bar; the cards must not)
    got["card width"] = {r.width() for r in t._rows if type(r).__name__ == "SoundRow"} or None
    got["card x"] = sorted({r.mapTo(win, r.rect().topLeft()).x() for r in t._rows
                            if type(r).__name__ == "SoundRow"})[:4] or None
    return got


@pytest.mark.parametrize("width", [1700, 1100, 760, 520, 470])
def test_clicking_through_the_community_tab_moves_nothing(main_window, qapp, monkeypatch,  # noqa: F811
                                                          width):
    from soundboard.ui.window.tabcontrol import TAB_INDEX
    win = main_window
    monkeypatch.setattr(store, "_request", _Store())
    win.show()
    win.resize(width, 900)
    win.tabctl.load_tab("store")
    win.tabs.setCurrentIndex(TAB_INDEX["store"])
    t = win.store

    def settle():
        process_events(qapp, lambda: False, timeout=0.4)

    def cat(key):
        return lambda: t.cat_pick.activated.emit(t.cat_pick.findData(key))

    assert process_events(qapp, lambda: len(t._rows) == 30, timeout=10)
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
              ("Sounds", lambda: t.mode_btns["sounds"].click()),
              ("Community uploads again", lambda: t.sources["members"].click()),
              ("All sounds again", lambda: t.sources[""].click())]
    sound_cards = set()
    for name, click in clicks:
        click()
        settle()
        now = _fixed(win, t)
        for part in first:
            if part in ("card width", "card x"):
                continue
            assert now[part] == first[part], f"{width} px, {name}: {part} moved"
        if now["card width"] is not None:
            sound_cards.add((tuple(now["card width"]), tuple(now["card x"][:1])))
        assert t.filters.isVisible()   # (Voices keeps the row: only its sound chips go)
    # every list's cards as wide, and starting at the same place, with or without the
    # scroll bar, and a short row as wide as a full one
    assert len({w for w, _x in sound_cards}) == 1 and all(len(w) == 1 for w, _x in sound_cards)
    assert len({x for _w, x in sound_cards}) == 1
