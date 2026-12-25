"""The Store tab's Overlays and the Share a layout window, against a fake store: no test goes
online."""
import json

import pytest
from conftest import process_events
from PySide6.QtGui import QGuiApplication
from test_mainwindow import window  # noqa: F401

from soundboard.core.reports import usage
from soundboard.features.sounds.overlays import overlayshare
from soundboard.features.sounds.overlays.overlaysettings import ONLY_TILES
from soundboard.features.sounds.overlays.overlaystore import (OverlayHooks, OverlayRow,
                                                              ShareLayoutDialog)
from soundboard.online.services import store


def _item(i, **kw):
    return {"id": f"{i:012x}", "kind": "overlay", "name": f"Layout {i}", "about": "",
            "data": {"hidden": list(ONLY_TILES), "scale": 100, "opacity": 90},
            "up": 4, "down": 0, "mine": 0, "created": i, **kw}


class Fake:
    def __init__(self):
        self.items, self.asked, self.error = [_item(1), _item(2)], [], None

    def __call__(self, method, path, install="", body=None, *_a, **_kw):
        self.asked.append((method, path, body and json.loads(body)))
        if self.error:
            raise store.StoreError(self.error)
        if path.startswith("/v1/voices?"):
            return json.dumps({"voices": self.items if "kind=overlay" in path else [],
                               "more": False}).encode()
        if path == "/v1/voices":
            return b'{"id": "abcdefabcdef"}'
        if path.endswith("/vote"):
            return b'{"up": 5, "down": 0, "mine": 1}'
        return b'{"reported": true, "sounds": [], "categories": [], "total": 0}'


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(store, "_request", f)
    return f


@pytest.fixture
def seen(monkeypatch):
    out = []
    monkeypatch.setattr(usage, "used", out.append)
    return out


@pytest.fixture
def listed(window, qapp, fake):  # noqa: F811
    window.resize(1200, 900)
    window.show()
    window.tabctl.show_store("overlays")
    tab = window.store
    assert process_events(qapp, lambda: len(tab._rows) == 2)
    return tab


def _rows(tab):
    return [r for r in tab.findChildren(OverlayRow) if r.isVisibleTo(tab)]


def test_the_list_votes_reports_and_adds(listed, window, qapp, fake, seen):  # noqa: F811
    tab = listed
    assert window.tabs.currentWidget().isAncestorOf(tab) or window.tabs.currentWidget() is tab
    row = next(r for r in _rows(tab) if r.sound.name == "Layout 1")
    assert not row.btn_play.isVisibleTo(tab) and not row.tile.grab().isNull()
    row.btn_up.click()
    assert process_events(qapp, lambda: row.sound.up == 5)
    tab.report(row, "offensive")
    assert process_events(qapp, lambda: any(p.endswith("/report") for _m, p, _b in fake.asked))
    asked = [p for _m, p, _b in fake.asked if p.endswith(("/vote", "/report"))]
    assert all(p.startswith("/v1/voices/") for p in asked)
    row.btn_add.click()
    assert [v.name for v in window.overlay.s.views] == ["Layout 1"]
    assert window.overlay.s.views[0].hidden == list(ONLY_TILES)
    assert "store-overlay-added" in seen
    tab.overlays.open(window.overlay.s.views[0].id)   # the card's Open, before a repaint
    page = window._overlay_editor
    assert page.view == window.overlay.s.views[0].id
    assert page.which.width() >= page.which.sizeHint().width()


def test_a_card_shows_as_many_tiles_as_youd_get(listed, window):  # noqa: F811
    tile = _rows(listed)[0].tile
    three = tile.grab().toImage()
    window.overlay.apply({**window.overlay.s.to_dict(), "preset": "a", "presets": [
        {"id": "a", "name": "Wide", "cols": 6, "rows": 1, "slots": [None] * 6}]})
    assert tile.grab().toImage() != three


def test_the_other_lists_come_back_as_they_were(listed, qapp):
    tab = listed
    assert not tab.history.isVisible() and tab.search.placeholderText() == "Search the layouts"
    tab.set_mode("sounds")
    assert tab.history.isVisible() and tab.search.placeholderText() == "Search sounds"
    assert all(chip.isVisibleTo(tab) for chip in tab.sources.values())


def _dialog(window, view=""):  # noqa: F811
    window.overlay.apply({"hidden": ["pause"], "views": [
        {"id": "v", "name": "Tiles", "hidden": list(ONLY_TILES)}]})
    d = OverlayHooks(window).share(window, view)
    assert isinstance(d, ShareLayoutDialog)
    return d


def test_the_window_shares_the_view_picked(window, qapp, fake, seen):  # noqa: F811
    d, done = _dialog(window, "v"), []
    d.accepted.connect(lambda: done.append(1))
    assert d.pick.currentText() == "Tiles" and d.name.text() == "Tiles"
    d.name.setText("  ")
    assert not d.btn_send.isEnabled() and not d.btn_code.isEnabled()
    d.name.setText("Just tiles")
    fake.error = "Too many"
    d.send()
    assert process_events(qapp, lambda: not d.error.isHidden())
    assert not done and seen == ["store-overlay-failed"] and d.error.text() == "Too many"
    fake.error = None
    d.send()
    d.send()   # a double click: once
    assert process_events(qapp, lambda: bool(done))
    sent = [b for m, p, b in fake.asked if (m, p) == ("POST", "/v1/voices")]
    assert len(sent) == 2 and sent[-1]["name"] == "Just tiles"   # (the first one failed)
    assert set(sent[-1]["data"]) <= {"hidden", "layout", "scale", "opacity"}
    assert seen == ["store-overlay-failed", "store-overlay-shared"]


def test_a_code_works_with_the_store_off(window, fake, seen, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ShareLayoutDialog, "_why_not", lambda self: "Offline mode is on")
    d = _dialog(window)
    assert not d.btn_send.isEnabled() and d.btn_send.toolTip() and d.btn_code.isEnabled()
    d.copy_code()
    got = overlayshare.read_code(QGuiApplication.clipboard().text())
    assert got.look.hidden == ["pause"] and seen == ["overlay-code-shared"]
    assert not fake.asked
    d.reject()
