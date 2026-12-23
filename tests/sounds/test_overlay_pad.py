"""The overlay driven with a gamepad: its outline, buttons, tile buttons, and the warning
when it can't show. The fake host of test_overlay, with a pretend pad opening it."""
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QColor, QFontMetrics

from soundboard.control.hotkeys import winkeys
from soundboard.features.sounds.overlays.overlaylayout import EXTRAS, clean_layout
from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.features.sounds.overlays.overlaysettings import ONLY_TILES, PARTS, OverlaySettings
from soundboard.ui.kit.appearance import theme
from tests.sounds.test_overlay import Host, make  # noqa: F401 - the fixture


@pytest.fixture
def pad(make):  # noqa: F811
    def build(settings=None, opener="pad:view+rb", **kw):
        ov = make(settings, **kw)
        ov.host.cfg.overlay_pad_hotkey = opener
        ov.host.hotkeys = SimpleNamespace(from_pad=True)
        ov.trigger()
        ov.host.hotkeys.from_pad = False
        return ov
    return build


def press(ov, combo):
    assert ov.handle(ov.layer()[combo])


def tap(ov, combo):
    act = ov.layer()[combo]
    ov.handle(act)
    ov.released(act)


def test_move_play_and_close(pad):
    ov = pad({"close_after_play": False})
    assert ov.pad.where() == "slot:0"
    tap(ov, "pad:right")
    tap(ov, "pad:ldown")                 # the stick moves it too
    assert ov.pad.where() == "slot:4"
    press(ov, "pad:a")
    assert ov.host.played == ["s4"] and ov.is_open
    press(ov, "pad:b")
    assert not ov.is_open and ov.layer() == {}


def test_every_tile_button_and_arrow_can_be_reached(pad):
    slots = [f"s{i}" for i in range(9)]
    ov = pad({"presets": [{"id": "p", "name": "P", "cols": 3, "rows": 3, "slots": slots}],
              "preset": "p"})
    seen, todo = {ov.pad.where()}, [ov.pad.where()]
    while todo:
        ov.pad.at = todo.pop()
        here = ov.pad.at
        for way in ("up", "down", "left", "right"):
            ov.pad.at = here
            tap(ov, f"pad:{way}")
            if ov.pad.at not in seen:
                seen.add(ov.pad.at)
                todo.append(ov.pad.at)
    assert seen == set(ov.pad.targets())
    assert {"preset", "preset-back", "pause", "stop", "live", "mic", "voice"} <= seen


def test_bumpers_turn_pages_but_never_leave_a_preset(pad):
    ov = pad(n=12)
    press(ov, "pad:rb")
    assert ov.page == 1 and ov.pad.where() == "slot:0"
    ov.close()
    ov = pad({"presets": [{"id": "p", "name": "P", "slots": ["s0"]}], "preset": "p"})
    assert "pad:rb" not in ov.layer()


def test_the_arrows_switch_preset_and_the_outline_stays_on_them(pad):
    ov = pad({"presets": [{"id": "p", "name": "P", "slots": ["s3"]}]})
    ov.pad.at = "preset"
    press(ov, "pad:a")
    assert ov.s.preset == "p" and ov.pad.where() == "preset"


def test_opened_with_a_key_the_pad_stays_the_games(make):  # noqa: F811
    ov = make({"presets": [{"id": "p", "name": "P", "slots": ["s0", "s1"],
                            "pads": {"1": "pad:rt"}}], "preset": "p"})
    ov.trigger()
    assert [c for c in ov.layer() if c.startswith("pad:")] == ["pad:rt"]
    press(ov, "pad:rt")                  # a tile's own button always works
    assert ov.host.played == ["s1"]


def test_the_opener_closes_it_again(pad):
    ov = pad(opener="pad:a")
    assert "pad:a" not in ov.layer()
    ov.trigger()
    assert not ov.is_open


def test_a_button_of_its_own_beats_nothing_reserved(pad):
    ov = pad()
    assert ov.pad.reserved("pad:a") and ov.pad.reserved("pad:view+rb")
    assert ov.pad.reserved("pad:up") and not ov.pad.reserved("pad:rt")


def test_hold_mode_closes_when_the_button_is_let_go(pad):
    ov = pad({"mode": "hold"})
    assert ov.is_open and not ov._hold.isActive()   # (no key to watch)
    ov.released(ov.ACTION)
    assert not ov.is_open


def test_holding_a_direction_repeats_until_let_go(pad):
    ov = pad()
    act = ov.layer()["pad:right"]
    ov.handle(act)
    ov.pad._again()
    assert ov.pad.where() == "slot:2"
    ov.released(act)
    assert not ov.pad._repeat.isActive()


def test_an_unknown_pads_buttons_play_and_close(pad):
    layer = pad().layer()
    assert layer["pad:b2"] == "__ov:go" and layer["pad:b3"] == "__ov:close"
    layer = pad({"pad_play": "pad:b7"}).layer()
    assert layer["pad:b7"] == "__ov:go" and "pad:b2" not in layer and "pad:a" not in layer


def test_nothing_to_pick_doesnt_break_it(pad):
    ov = pad(n=0)
    tap(ov, "pad:down")
    press(ov, "pad:a")
    ov.window.grab()


@pytest.mark.parametrize("name", list(theme.THEMES))
def test_the_outline_shows_on_every_theme(pad, name):
    ov = pad()
    with theme.previewing(name):
        ink, panel = QColor(ov.pad.ring()), look(ov)["panel"]
        assert theme._contrast(ink.name(), panel) >= 3
        w = ov.window
        with_it = w.grab().toImage()
        ov.pad.active = False
        assert with_it != w.grab().toImage()


def test_exclusive_fullscreen_warns_once_and_still_works(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: True)
    ov = make()
    told = []
    ov.host.tell = lambda title, text, kind, ms, **kw: told.append((text, kind, ms))
    ov.host.hotkeys = SimpleNamespace(from_pad=True)
    for _i in range(2):
        ov.trigger()
        assert ov.blind and "pad:a" in ov.layer()
        assert ov.window.isVisible() and ov.pad.drives   # some of those games let it show
        ov.close()
    assert len(told) == 1 and "Borderless" in told[0][0] and told[0][1:] == ("warn", 0)


# ---------------------------------------------------------------- views and layouts
VIEW = {"id": "v", "name": "Tiles", "key": "f6", "pad": "pad:rt", "hidden": list(ONLY_TILES)}


def _pad_action(ov, action):
    ov.host.hotkeys.from_pad = True
    ov.handle(action)
    ov.host.hotkeys.from_pad = False


def test_each_view_has_a_button_and_they_switch_and_close(pad):
    ov = pad({"views": [VIEW]})
    assert "pad:rt" not in ov.layer() and ov.pad.reserved("pad:rt")
    _pad_action(ov, ov.view_action("v"))
    assert ov.is_open and ov.view == "v" and ov.pad.active
    _pad_action(ov, ov.view_action("v"))
    assert not ov.is_open


def test_hold_mode_follows_the_view_button_pressed_last(pad):
    ov = pad({"mode": "hold", "views": [VIEW]})
    _pad_action(ov, ov.view_action("v"))
    ov.released(ov.ACTION)            # the first button: the second one holds it now
    assert ov.is_open and ov.view == "v"
    ov.released(ov.view_action("v"))
    assert not ov.is_open


def test_a_views_button_is_kept_and_junk_is_dropped():
    s = OverlaySettings.from_dict({"views": [VIEW, {**VIEW, "id": "w", "pad": "f6"}]})
    assert [v.pad for v in s.views] == ["pad:rt", ""]
    assert OverlaySettings.from_dict(s.to_dict()).to_dict() == s.to_dict()


def test_the_outline_skips_whats_hidden(pad):
    ov = pad({"hidden": ["stop", "live", "mic", "voice"]})
    assert set(ov.pad.targets()) == {*(f"slot:{i}" for i in range(9)), "pause"}
    ov.close()
    ov = pad({"hidden": [p for p in PARTS if p not in ("mic", "background")]})   # no tiles
    assert ov.pad.where() == "mic"
    tap(ov, "pad:down")
    assert ov.pad.where() == "mic"


def test_an_added_button_can_be_reached_and_pressed(pad):
    layout = [{"id": "tiles", "x": 0, "y": 0, "w": 120, "h": 120, "cols": 3, "rows": 3},
              {"id": "do:random", "x": 440, "y": 500, "w": 104, "h": 22}]
    assert len(clean_layout(layout) or []) == 2
    ov = pad({"layout": layout, "hidden": list(ONLY_TILES)})
    added = [t for t in ov.pad.targets() if t in EXTRAS]
    assert added
    seen, todo = {ov.pad.where()}, [ov.pad.where()]
    while todo:
        here = todo.pop()
        for way in ("up", "down", "left", "right"):
            ov.pad.at = here
            tap(ov, f"pad:{way}")
            if ov.pad.at not in seen:
                seen.add(ov.pad.at)
                todo.append(ov.pad.at)
    assert seen == set(ov.pad.targets())
    ov.pad.at = added[0]
    press(ov, "pad:a")
    assert ov.host.actions[-1] == EXTRAS[added[0]][2]


def test_only_tiles_says_nothing_about_the_gamepad(pad):
    """Its words go with "How to close it", a tile's button with "Key numbers"."""
    preset = {"id": "p", "name": "P", "slots": ["s0", "s1"], "pads": {"1": "pad:rt"}}
    ov = pad({"presets": [preset], "preset": "p", "hidden": list(ONLY_TILES)})
    w = ov.window
    assert w._footer_words(w.font()) == {} and not w._pad_key(1)
    ov.apply({**ov.s.to_dict(), "hidden": []})
    assert "close" in w._footer_words(w.font()) and w._pad_key(1) == "RT"


def test_the_words_play_and_close_only_where_both_fit(pad):
    w = pad().window
    fm = QFontMetrics(w.font())
    assert "play" in w._close_words(900, fm) and "close" in w._close_words(900, fm)
    assert "play" not in w._close_words(40, fm)
