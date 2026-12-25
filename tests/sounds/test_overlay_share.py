"""Sharing how the overlay is laid out: its share codes, what the store may send, and one
taken as a new view (overlayshare.py). No test goes online."""
import json

import pytest

from soundboard.features.sounds.overlays import overlayshare as share
from soundboard.features.sounds.overlays.overlaysettings import (
    MAX_VIEWS, ONLY_TILES, Look, OverlaySettings, View)
from soundboard.online.services import store
from soundboard.voices.savedvoices import CodeError, pack_code
from test_mainwindow import window  # noqa: F401

LAYOUT = [{"id": "tiles", "x": 0, "y": 0, "w": 120, "h": 90, "cols": 4, "rows": 1},
          {"id": "stop", "x": 0, "y": 100, "w": 104, "h": 22}]


def _look(**kw) -> Look:
    look = Look()
    look.read_look({"hidden": ["pause"], "layout": LAYOUT, "scale": 130, "opacity": 60, **kw})
    return look


def _listed(**kw) -> dict:
    return {"id": "0123456789ab", "kind": "overlay", "name": "Bar", "about": "wide",
            "data": share.pack(_look()), "up": 3, "down": 1, "mine": 1, "created": 5, **kw}


def test_only_a_look_that_was_changed_can_be_shared():
    assert not share.changed(Look()) and not share.changed(_look(hidden=[], layout=None))
    assert share.changed(_look(hidden=[])) and share.changed(_look(layout=None))


def test_a_code_brings_the_look_back_and_nothing_else():
    look = _look(position="custom", x=0.2, y=0.3, monitor="primary")
    assert set(share.pack(look)) == {"hidden", "layout", "scale", "opacity"}
    code = share.share_code("  My\nbar ", look)
    assert code.startswith("OBL1-")
    got = share.read_code(f" {code[:20]}\n{code[20:]} ")   # pasted over two lines
    assert got.name == "My bar" and share.pack(got.look) == share.pack(look)
    assert (got.look.x, got.look.monitor) == (Look().x, Look().monitor)


@pytest.mark.parametrize("text", [
    "", "hello", "OB1-abc", "OBL1-", "OBL1-abc", "OBL9-abc", None,
    pack_code({"n": "a voice", "e": {}}, 1),
    "OBL1-" + pack_code({"n": "x", "d": {"hidden": ["nope"]}}, 1).partition("-")[2],
    "OBL1-" + pack_code({"n": "x", "d": "junk"}, 1).partition("-")[2]])
def test_what_isnt_a_layout_code_says_so(text):
    with pytest.raises(CodeError) as e:
        share.read_code(text)
    assert str(e.value)


def test_the_stores_list_is_checked():
    good = share.shared_from(_listed())
    assert (good.name, good.about, good.up, good.down, good.mine) == ("Bar", "wide", 3, 1, 1)
    for bad in (None, _listed(kind="fx"), _listed(id="../x"), _listed(name=" "),
                _listed(data={}), _listed(data={"layout": "x"}), _listed(data=None)):
        assert share.shared_from(bad) is None
    odd = share.shared_from(_listed(up="x", down=-4, mine=9, data={
        "hidden": ["pause", "nope"], "scale": 99999, "opacity": -1, "key": "f6"}))
    assert (odd.up, odd.down, odd.mine) == (0, 0, 0) and odd.look.hidden == ["pause"]
    assert 60 <= odd.look.scale <= 300 and 30 <= odd.look.opacity <= 100


def test_browse_and_share_ask_the_store(monkeypatch):
    asked = []

    def request(method, path, install="", body=None, *_a, **_kw):
        asked.append((method, path, body and json.loads(body)))
        return json.dumps({"voices": [_listed(), {"junk": 1}], "more": True}
                          if method == "GET" else {"id": "abcdefabcdef"}).encode()
    monkeypatch.setattr(store, "_request", request)
    found, more = share.browse("me", "new", "bar", 20)
    assert [s.name for s in found] == ["Bar"] and more
    assert "kind=overlay" in asked[0][1] and "sort=new" in asked[0][1]
    assert share.share("me", "Bar", "wide", _look()) == "abcdefabcdef"
    assert asked[1][2] == {"kind": "overlay", "name": "Bar", "about": "wide",
                           "data": share.pack(_look())}


def test_one_taken_is_a_new_view_and_the_others_stay(window):  # noqa: F811
    from soundboard.features.sounds.overlays.overlaystore import OverlayHooks
    ov, told = window.overlay, []
    ov.apply({"monitor": "primary", "hidden": ["mic"],
              "views": [{"id": "v", "name": "Bar", "key": "f6"}]})
    before = ov.s.to_dict()
    ov.listeners.append(lambda: told.append(1))
    hooks, shared = OverlayHooks(window), share.SharedLook("Bar", _look())
    made = hooks.take(shared)
    after = ov.s.to_dict()
    assert made and told and window.cfg.overlay == after
    assert {k: v for k, v in after.items() if k != "views"} == \
        {k: v for k, v in before.items() if k != "views"}
    assert after["views"][0] == before["views"][0]
    new = ov.s.views[1]
    assert isinstance(new, View) and new.name != "Bar" and new.name.startswith("Bar")
    assert not new.key and share.pack(new) == share.pack(shared.look)
    assert new.monitor == "primary"   # opens where the first one does
    while len(ov.s.views) < MAX_VIEWS:
        assert hooks.take(shared)
    full = ov.s.to_dict()
    assert hooks.take(shared) == "" and ov.s.to_dict() == full


def test_what_the_window_offers_is_whats_changed(window):  # noqa: F811
    from soundboard.features.sounds.overlays.overlaystore import OverlayHooks
    hooks = OverlayHooks(window)
    window.overlay.apply({"views": [{"id": "v", "name": "Same", "key": ""}]})
    assert hooks.shareable() == [] and hooks.share(window) is None
    window.overlay.apply({"views": [{"id": "v", "name": "Tiles", "hidden": list(ONLY_TILES)}]})
    assert [v[:2] for v in hooks.shareable()] == [("v", "Tiles")]


def test_a_look_survives_the_settings_file():
    s = OverlaySettings.from_dict({"views": [{"id": "v", "name": "x", **share.pack(_look())}]})
    assert share.pack(s.views[0]) == share.pack(_look())


# ---------------------------------------------------------------- the editor
def test_share_is_there_only_once_the_layout_is_changed(window, qapp):  # noqa: F811
    from soundboard.features.sounds.overlays.overlayeditor import open_editor
    window.resize(1200, 900)
    window.show()
    page = open_editor(window)
    qapp.processEvents()
    assert not page.share_btn.isVisible()
    at = page.back_btn.pos()
    page.toggle("pause")
    qapp.processEvents()
    assert page.share_btn.isVisible() and page.share_btn.accessibleName()
    assert page.back_btn.pos() == at   # nothing moves for it
    page.step(1)
    qapp.processEvents()
    assert not page.share_btn.isVisible()
    page.toggle("pause")
    page.tabs.set_view("place")
    page.refresh()
    qapp.processEvents()
    assert not page.share_btn.isVisible()
    page.close_editor()


def test_a_code_imported_in_the_editor_is_picked(window, monkeypatch):  # noqa: F811
    from soundboard.core.reports import usage
    from soundboard.features.sounds.overlays import overlayeditor
    from soundboard.ui.kit.dialogs import modalframe
    seen, answer = [], [None]
    monkeypatch.setattr(usage, "used", seen.append)
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **kw: answer[0])
    page = overlayeditor.open_editor(window)
    seen.clear()
    assert not page.import_code() and not seen          # cancelled
    answer[0] = "OBL1-broken"
    assert not page.import_code() and seen == ["overlay-code-failed"]
    assert not window.overlay.s.views
    answer[0] = share.share_code("Bar", _look())
    assert page.import_code()
    assert page.view == window.overlay.s.views[0].id and page.share_btn.isVisibleTo(page)
    assert seen[1:] == ["overlay-code-imported"]
    page.close_editor()
