"""Settings → Overlay with a gamepad: its card, and a tile's own button in the builder."""
import pytest

from conftest import process_events
from soundboard.control.hotkeys.pads import PadIn
from soundboard.features.settings import keys as keyspage
from soundboard.features.sounds.overlays import presetedit, viewkeys
from soundboard.ui.kit.controls import hotkeypick
from tests.control.test_pads import FakePads
from test_mainwindow import window  # noqa: F401 - the fixture

PRESET = {"id": "p", "name": "P", "cols": 3, "rows": 3, "slots": [None] * 9}


@pytest.fixture
def dlg(window):  # noqa: F811
    from soundboard.features.settings.settings import SettingsDialog
    window.overlay.apply({**window.overlay.s.to_dict(), "presets": [PRESET], "preset": "p"})
    d = SettingsDialog(window, "overlay")
    yield d
    d.accept()


@pytest.fixture
def answer(monkeypatch):
    """The capture dialog answers with these buttons ("" = cancelled)."""
    asked = []

    def set_to(combo):
        class Fake:
            result_combo = combo

            def __init__(self, _hotkeys, _parent, gamepad_only=False):
                asked.append(gamepad_only)

            def exec(self):
                return bool(combo)

            def deleteLater(self):
                pass
        monkeypatch.setattr(hotkeypick, "HotkeyDialog", Fake)
        monkeypatch.setattr(keyspage, "HotkeyDialog", Fake)
        monkeypatch.setattr(viewkeys, "HotkeyDialog", Fake)
    set_to.asked = asked
    return set_to


def test_the_card_sets_shows_and_clears_the_opening_button(window, dlg, answer):  # noqa: F811
    b = dlg.hk_buttons["overlay_pad_hotkey"][0]
    answer("pad:view+rb")
    b.click()
    assert answer.asked == [True]                       # asks for a gamepad, not a key
    assert window.cfg.overlay_pad_hotkey == "pad:view+rb" and b.text() == "View + RB"
    assert window.cfg.overlay_hotkey != "pad:view+rb"   # the keyboard's key stays its own
    answer("")
    b.click()
    assert window.cfg.overlay_pad_hotkey == "pad:view+rb"   # cancelled


def test_each_view_has_a_row_for_its_button(window, dlg, answer):  # noqa: F811
    assert dlg.pad_views.isHidden()                     # only the main view so far
    view = {"id": "v", "name": "Tiles", "key": "f6"}
    dlg.keys._ov_save({**window.overlay.s.to_dict(), "views": [view]})
    b = dlg.pad_views.keys["v"]
    assert not dlg.pad_views.isHidden() and dlg.pad_views.new.isHidden()
    assert dlg.keys.main_pad[0].text() == "Main view" and b.text() == "Click to set"
    answer("pad:rt")
    b.click()
    v = window.overlay.s.views[0]
    assert (v.key, v.pad, b.text()) == ("f6", "pad:rt", "RT")
    assert dlg.ov_views.keys["v"].text() == "F6"
    assert window.cfg.overlay["views"][0]["pad"] == "pad:rt"
    dlg.hk_buttons["overlay_pad_hotkey"][0].click()     # given to the main view instead
    assert window.cfg.overlay_pad_hotkey == "pad:rt" and not window.overlay.s.views[0].pad
    assert b.text() == "Click to set"


def test_play_and_close_swap_and_go_back_to_their_defaults(window, dlg, answer):  # noqa: F811
    s = lambda: window.overlay.s                        # noqa: E731 - replaced on each save
    play, reset = dlg.hk_buttons["pad_play"][0], dlg.pad_resets["pad_play"]
    assert play.text() == "A" and reset.isHidden()
    answer("pad:b")
    play.click()
    assert (s().pad_play, s().pad_close) == ("pad:b", "pad:a")
    assert play.text() == "B" and not reset.isHidden()
    assert window.cfg.overlay["pad_play"] == "pad:b"    # saved
    reset.click()
    assert (s().pad_play, s().pad_close) == ("pad:a", "pad:b")
    assert reset.isHidden() and dlg.pad_resets["pad_close"].isHidden()


def test_a_tiles_button_is_set_moved_and_removed(window, dlg, answer):  # noqa: F811
    card, saved = dlg.ov_presets, lambda: window.overlay.s.presets[0].get("pads", {})
    answer("pad:rt")
    card.ask_button(2)
    assert saved() == {"1": "pad:rt"} and card.slots[2].button == "pad:rt"
    card.ask_button(5)                                  # the same button: it moves
    assert saved() == {"4": "pad:rt"} and card.slots[2].button == ""
    answer("")
    card.ask_button(5)                                  # cancelled: kept
    assert saved() == {"4": "pad:rt"}
    card.set_button(5, "")
    assert not saved()


@pytest.mark.parametrize("combo", ["pad:a", "pad:b", "pad:up"])
def test_a_button_the_overlay_uses_is_refused_with_a_reason(window, dlg, answer, combo,  # noqa: F811
                                                            monkeypatch):
    said = []
    monkeypatch.setattr(presetedit.busy, "toast", lambda _w, text, *a, **k: said.append(text))
    answer(combo)
    dlg.ov_presets.ask_button(1)
    assert len(said) == 1 and not window.overlay.s.presets[0].get("pads")


def _card(d):
    """Is the Gamepad card there?"""
    w = d.hk_buttons["pad_play"][0].parentWidget()
    while w.objectName() != "setcard":
        w = w.parentWidget()
    return not w.isHidden()


def test_nothing_about_gamepads_without_one(window, dlg, qapp):  # noqa: F811
    fake, reader = FakePads(), window.hotkeys.pads
    reader.backend = fake
    window.show()
    dlg.show()
    assert process_events(qapp, lambda: fake.scans, timeout=3)
    card = dlg.ov_presets
    assert not _card(dlg) and "gamepad" not in card.hint.text() and not card.pad_in_use()
    # plugged in while Settings is open: it all comes up by itself
    fake.hold()
    process_events(qapp, lambda: _card(dlg), timeout=8)
    assert _card(dlg) and "gamepad" in card.hint.text() and card.pad_in_use()
    # it falls asleep: nothing is pulled away until Settings is opened again
    fake.now.clear()
    process_events(qapp, lambda: reader.count == 0, timeout=8)
    assert reader.count == 0 and _card(dlg)
    dlg.hide()
    assert not reader.running                            # not looked for with Settings shut
    dlg.show()
    process_events(qapp, lambda: not _card(dlg), timeout=3)
    assert not _card(dlg)


def test_a_button_already_set_shows_them_and_so_does_searching(window, dlg, answer):  # noqa: F811
    assert not _card(dlg)
    dlg._apply_search("overlay")
    assert not _card(dlg)                                # mentions it, but isn't asked for
    dlg._apply_search("gamepad")
    assert _card(dlg)
    dlg._apply_search("")
    assert not _card(dlg)
    answer("pad:view")
    dlg.hk_buttons["overlay_pad_hotkey"][0].click()
    assert _card(dlg)


def test_watching_for_a_gamepad_reads_no_buttons(qapp):
    fake = FakePads("x0")
    pad, heard = PadIn(fake), []
    pad.pressed.connect(heard.append)
    try:
        pad.watch(True)
        process_events(qapp, lambda: pad.count == 1, timeout=3)
        fake.hold("a")
        process_events(qapp, lambda: heard, timeout=0.3)
        assert pad.count == 1 and not heard and fake.reads < 5
        fake.hold()
        pad.want(True)                                   # a hotkey: read at once, not in 3 s
        process_events(qapp, lambda: fake.reads > 5, timeout=2)
        fake.hold("a")
        process_events(qapp, lambda: heard, timeout=2)
        assert heard == ["a"]
        pad.want(False)
        assert pad.running
    finally:
        pad.close_all()
    assert not pad.running
