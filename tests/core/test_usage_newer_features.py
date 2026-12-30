"""What the newer features count: the overlay's editor and presets, Edit sound's cuts and
lock, Community's other sites, the Twitch card, App size. Fixed names only."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from soundboard.core.reports import usage
from soundboard.features.sounds.overlays import overlaylayout
from soundboard.features.sounds.overlays.overlaysettings import OverlaySettings, View
from soundboard.online.services import sites
from soundboard.sounds.config import Config, SoundMeta
from soundboard.ui.window.appearance import windowsizes
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


@pytest.fixture
def seen(monkeypatch) -> list[str]:
    got: list[str] = []

    def record(name: str):
        assert name in usage.FEATURES, f"{name!r} is not in usage.FEATURES"
        got.append(name)
    monkeypatch.setattr(usage, "used", record)
    monkeypatch.setattr(usage, "_once", set())
    return got


def test_the_name_lists_match_what_they_name():
    assert {f"do:{k}" for k in usage.OVERLAY_BUTTONS} == set(overlaylayout.EXTRAS)
    assert set(usage.STORE_SITES) == set(sites.NAMES)
    assert set(usage.WINDOW_SIZES) == {windowsizes.FULL, "normal", *windowsizes.SIZES}
    assert len(set(usage.FEATURES)) == len(usage.FEATURES)


def test_features_now_says_how_the_overlay_is_set_up():
    names = {"overlay-has-presets", "overlay-has-views", "overlay-has-layout", "overlay-hold",
             "gamepad-hotkeys"}
    assert not names & set(usage.features_now(Config()))
    assert not names & set(usage.features_now(Config(overlay=OverlaySettings().to_dict())))
    s = OverlaySettings(mode="hold", views=[View(id="v1", name="My secret view", layout=[])])
    s.views[0].layout = [{"id": "do:random", "x": 0, "y": 0}]
    s.presets = [{"id": "p1", "name": "My secret preset"}]
    now = set(usage.features_now(Config(
        overlay=s.to_dict(),
        sounds=[SoundMeta(id="s1", name="One", file="one.wav", hotkey="pad:a")])))
    assert names <= now <= set(usage.FEATURES)
    assert "midi-hotkeys" not in now
    assert "gamepad-hotkeys" in usage.features_now(Config(overlay_pad_hotkey="pad:a"))


def _overlay_names(s: OverlaySettings | dict) -> set[str]:
    raw = s if isinstance(s, dict) else s.to_dict()
    return {n for n in usage.features_now(Config(overlay=raw)) if n.startswith("overlay-")}


@pytest.mark.parametrize("raw", [
    {}, OverlaySettings().to_dict(), OverlaySettings.from_dict({}).to_dict(),
    # left over from a drag, back on a normal position since
    OverlaySettings(x=0.2, y=0.7, spot=["top-left", 0.1, 0.1]).to_dict()])
def test_an_untouched_overlay_counts_as_nothing(raw):
    assert _overlay_names(raw) == set()


def test_a_first_run_overlay_counts_as_nothing(window):  # noqa: F811
    assert _overlay_names(window.cfg.overlay) == set()
    assert _overlay_names(window.overlay.s) == set()


LOOKS = [("overlay-position", {"position": "custom"}),
         ("overlay-monitor", {"monitor": "My secret screen@0,0"}),
         ("overlay-size", {"scale": 140}), ("overlay-opacity", {"opacity": 50}),
         ("overlay-hidden-parts", {"hidden": ["badges"]})]


@pytest.mark.parametrize("name, change", [
    *LOOKS, ("overlay-colours", {"bg": "#123456"}), ("overlay-colours", {"tile": "#123456"}),
    ("overlay-keys", {"keys": "numpad"}), ("overlay-stays-open", {"close_after_play": False}),
    ("overlay-autohide", {"autohide": 0}), ("overlay-hold", {"mode": "hold"})])
def test_each_changed_overlay_setting_sends_its_name(name, change):
    assert _overlay_names(OverlaySettings(**change)) == {name, "overlay-customised"}
    assert {name, "overlay-customised"} <= set(usage.FEATURES)


@pytest.mark.parametrize("name, change", LOOKS)
def test_another_views_look_counts_too(name, change):
    s = OverlaySettings(views=[View(id="v1", name="Mine"), View(id="v2", name="Two", **change)])
    assert _overlay_names(s) == {name, "overlay-has-views", "overlay-customised"}


@pytest.mark.parametrize("name, change", [("overlay-size", {"scale": 140}),
                                          ("overlay-opacity", {"opacity": 50}),
                                          ("overlay-colours", {"tile": "#123456"})])
def test_a_presets_own_look_counts_too(name, change):
    """The sliders and colours change the preset showing, not the whole overlay."""
    preset = {"id": "p1", "name": "Mine"}
    assert _overlay_names(OverlaySettings(presets=[preset])) == {
        "overlay-has-presets", "overlay-customised"}
    assert _overlay_names(OverlaySettings(presets=[{**preset, **change}])) == {
        name, "overlay-has-presets", "overlay-customised"}


@pytest.mark.parametrize("junk", [[], "x", None, {"views": "xy", "presets": 3},
                                  {"views": [None, 4]}, {"views": 4},
                                  {"position": [], "keys": {}, "mode": []},
                                  {"bg": 7, "tile": [], "scale": "big", "opacity": None,
                                   "hidden": 3, "monitor": 4, "autohide": float("nan")},
                                  {"views": [{"id": "v", "name": "n", "position": {}}]}])
def test_a_damaged_overlay_setting_never_stops_the_count(junk):
    assert set(usage.features_now(Config(overlay=junk))) <= set(usage.FEATURES)


def test_app_size_is_counted_and_logged(seen, caplog):
    from soundboard.ui.window.aboutcontrol import AboutControl
    done = []
    me = SimpleNamespace(sizes=SimpleNamespace(use=done.append))
    with caplog.at_level(logging.INFO):
        for key in usage.WINDOW_SIZES:
            AboutControl._use_size(me, key)
    assert done == list(usage.WINDOW_SIZES)
    assert seen == [f"window-size-{k}" for k in usage.WINDOW_SIZES]
    assert "App size: mini" in caplog.text


def test_only_a_message_that_failed_is_counted(seen, qapp, monkeypatch):
    """Feedback says it isn't linked to this PC: sent, it leaves no mark in the count."""
    from soundboard.online.services import messages
    from soundboard.ui.kit.dialogs.reportdialog import ReportDialog
    monkeypatch.setattr(messages, "log_text", lambda *a: "")
    d = ReportDialog(Config(), about="x")
    d._release = lambda: None
    d._on_answer(OSError("no way through"))
    assert seen == ["message-send-failed"]
    seen.clear()
    d._on_answer(None)
    assert seen == []
    d.deleteLater()


def test_the_overlays_editor_and_presets_are_counted(seen, window, monkeypatch, caplog):  # noqa: F811
    from soundboard.features.sounds.overlays import overlayeditor
    from soundboard.ui.kit.dialogs import modalframe
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **kw: "My secret name")
    with caplog.at_level(logging.INFO):
        page = overlayeditor.open_editor(window)
        overlayeditor.open_editor(window)   # already open: once
        page.toggle("pause")
        page.toggle("pause")                # a second change: still once a run
        assert page.add()
        page.delete()
        card = page.presets
        card.add()
        card.duplicate()
        card.delete()
        page.close_editor()
    assert seen == ["overlay-editor-opened", "overlay-laid-out", "overlay-view-added",
                    "overlay-view-deleted", "overlay-preset-added", "overlay-preset-duplicated",
                    "overlay-preset-deleted"]
    ours = [r.getMessage() for r in caplog.records if "overlay" in r.name]
    assert ours and not any("secret" in m for m in ours)   # ids, never what it's called


def test_the_overlays_own_size_is_counted_without_the_numbers(seen, window):  # noqa: F811
    from soundboard.core.reports import usage, usagenames
    from soundboard.features.sounds.overlays import overlayeditor
    page = overlayeditor.open_editor(window)
    page.numbers.box["w"].setValue(777)
    page.numbers.box["w"].setValue(780)   # once a run
    page.numbers.box["scale"].setValue(130)
    page.canvas.pick("tiles")
    page.numbers.slider.setValue(150)
    page.numbers.slider.setValue(160)
    assert seen == ["overlay-editor-opened", "overlay-numbers-typed", "overlay-window-sized",
                    "overlay-laid-out", "overlay-scaled", "overlay-card-size"]
    now = usage._overlay_now(window.cfg.overlay)
    assert {"overlay-has-window", "overlay-has-layout", "overlay-size"} <= set(now)
    assert set(now) | set(seen) <= set(usagenames.FEATURES)
    page._only_tiles()
    page.all.click()
    assert "overlay-has-window" not in usage._overlay_now(window.cfg.overlay)
    page.close_editor()


def test_edit_sounds_lock_and_versions_are_counted(seen, window, monkeypatch):  # noqa: F811
    from soundboard.features.sounds.editor.dialogs import EditDialog
    d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: "playing", window)
    d._lock_clicked()
    d.take_back("before", d.pad_state())   # locked: nothing happens, nothing's counted
    d._lock_clicked()
    assert seen == ["edit-locked", "edit-unlocked"]
    seen.clear()
    d.take_back("before", {"fade_in": 0.0, "fade_out": 0.0, "volume_line": [], "fx": {},
                           **d.pad_state()})
    assert "edit-history-restored" in seen
    d.deleteLater()


def test_clean_mics_hotkey_isnt_counted_for_the_overlays_button(seen, window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(window, "clean_mic", SimpleNamespace(
        ok=True, is_on=lambda: False, set_on=lambda on: None))
    window.overlay.do("do:clean")
    assert seen == ["overlay-do-clean"]
    seen.clear()
    window.hotkeys.fired.emit("__clean__")
    assert seen == ["clean-mic-hotkey"]


def test_community_sites_are_counted_when_picked(seen, window, monkeypatch):  # noqa: F811
    tab = window.store
    monkeypatch.setattr(tab, "set_source", lambda key: None)
    for key in usage.STORE_SITES:
        tab.sources[key].click()
    assert seen == [f"store-site-{k}" for k in usage.STORE_SITES]
