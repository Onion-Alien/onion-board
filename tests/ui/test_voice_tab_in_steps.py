"""What needs the Voice tab before it's made (or after an idle one was let go) never makes
it in one go: that held the window for over half a second. It's made a piece at a time and
the action done then, or not made at all."""
import time

import pytest
from PySide6.QtWidgets import QApplication

from soundboard.ui.window import taboff
from soundboard.ui.window.tabs.tabcontrol import TabControl
from soundboard.voices import savedvoices, voicesetups
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)
GERMAN = {"language": "de"}
HOLD = "__voicehold__"


def _wait(cond, secs=20.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.002)
    assert cond()


@pytest.fixture
def lazy(window, monkeypatch):  # noqa: F811
    """The window, its Voice tab not made; `window.hurried`: each time it was made in one
    go, in the middle of what asked for it."""
    w, hurried, real = window, [], TabControl.load_tab

    def load_tab(self, key):
        if key == "voice" and isinstance(w.voice, taboff.TabLoading) and key not in self.made:
            hurried.append(key)
        return real(self, key)
    monkeypatch.setattr(TabControl, "load_tab", load_tab)
    assert isinstance(w.voice, taboff.VoiceLoading)
    w.hurried = hurried
    return w


def _in(w):
    """The Voice tab in, a piece at a time, and all that waited for it done."""
    _wait(lambda: w.tabctl.loaded("voice"))
    for _ in range(10):
        QApplication.processEvents()
    assert not w.hurried


def _on(w):
    return w.voice.fx.btn_power.isChecked()


def test_a_held_voice_key_goes_on_once_the_tab_is_in_and_off_when_let_go(lazy):
    w = lazy
    w.hkctl.on_hotkey(HOLD)
    assert isinstance(w.voice, taboff.VoiceLoading) and not w.hurried
    _in(w)
    assert _on(w)
    w.hkctl.on_hotkey_released(HOLD)
    assert not _on(w)


def test_a_held_voice_key_let_go_before_the_tab_is_in_never_goes_on(lazy, monkeypatch):
    w, changes = lazy, []
    monkeypatch.setattr(w, "_voice_fx_changed", changes.append)
    w.hkctl.on_hotkey(HOLD)
    w.hkctl.on_hotkey_released(HOLD)
    _in(w)
    assert not _on(w) and not changes   # not even for a moment


def test_a_voice_key_held_twice_before_the_tab_is_in_counts_once(lazy):
    w = lazy
    w.hkctl.on_hotkey(HOLD)
    w.hkctl.on_hotkey_released(HOLD)
    w.hkctl.on_hotkey(HOLD)
    _in(w)
    assert _on(w)
    w.hkctl.on_hotkey_released(HOLD)   # back to off: the first press left nothing behind
    assert not _on(w)


def test_hotkeys_switched_off_drop_a_held_voice_key_still_waiting(lazy):
    w = lazy
    w.hkctl.on_hotkey(HOLD)
    w.hkctl.set_hotkeys_on(False, remote=True)   # (its release never comes now)
    _in(w)
    assert not _on(w)


def test_the_voice_picker_never_makes_the_voice_tab(lazy):
    w = lazy
    savedvoices.Store().merge([{"name": "My echo", "effects": {"echo": {"on": True}}}])
    w.cfg.voice_fx = {**w.cfg.voice_fx, "favorites": ["Robot"]}
    before = w.editctl.voice_catalog()
    assert isinstance(w.voice, taboff.VoiceLoading) and "voice" not in w.tabctl._making
    w.tabctl.load_tab("voice")
    w.hurried.clear()
    after = w.editctl.voice_catalog()   # and it shows just what it shows with the tab there
    for part in ("fx_favs", "ai", "ai_favs", "ai_ready", "setups"):
        assert getattr(before, part) == getattr(after, part), part
    assert [(n, e, mine) for n, _s, e, _p, mine in before.fx] == \
        [(n, e, mine) for n, _s, e, _p, mine in after.fx]
    assert "My echo" in [v[0] for v in before.fx] and before.fx_favs == ["Robot"]


def test_a_star_in_the_picker_is_kept_once_the_voice_tab_is_in(lazy):
    w = lazy
    cat = w.editctl.voice_catalog()
    cat.star_fx("Robot", True)
    cat.star_fx("Chipmunk", True)
    cat.star_fx("Robot", False)
    _in(w)
    assert w.voice.fx.favorites == ["Chipmunk"] == w.cfg.voice_fx["favorites"]


def test_a_combo_saved_in_the_picker_keeps_the_ones_the_voice_tab_saved_since(lazy):
    w = lazy
    assert not w.editctl._setups().setups   # read once, before the tab was made
    w.tabctl.load_tab("voice").setups.put("From the tab", {"effects": {"echo": {"on": True}}})
    w.tabctl.drop_idle_tabs(only="voice")
    assert isinstance(w.voice, taboff.VoiceLoading)
    w.editctl._setups().put("From the picker", {"effects": {"echo": {"on": True}}})
    assert set(voicesetups.Store().setups) == {"From the tab", "From the picker"}


def test_a_combo_with_a_language_goes_on_once_the_tab_is_in(lazy):
    w = lazy
    voicesetups.Store().put("German", GERMAN)
    w.livesetups.pick("sounds", "German")
    assert not w.hurried and w.livesetups.names["sounds"] == ""
    _in(w)
    assert w.livesetups.names["sounds"] == "German"


def test_the_last_combo_picked_while_the_tab_is_made_is_the_one_that_stays(lazy):
    w = lazy
    voicesetups.Store().put("German", GERMAN)
    voicesetups.Store().put("Echo", {"effects": {"echo": {"on": True}}})
    w.livesetups.pick("sounds", "German")
    w.livesetups.pick("sounds", "Echo")   # (needs no tab: on at once)
    assert w.livesetups.names["sounds"] == "Echo"
    _in(w)
    assert w.livesetups.names["sounds"] == "Echo"


def test_a_phones_combo_with_a_language_answers_once_its_on(lazy):
    from soundboard.control.api import remotetabs
    w, answers = lazy, []
    voicesetups.Store().put("German", GERMAN)
    params = {"tab": "sounds", "name": "german"}
    assert remotetabs.prepare(w, "setup", params, lambda: answers.append(
        remotetabs.dispatch_setups(w, "setup", params)))
    _in(w)
    assert len(answers) == 1 and answers[0][0] == 200
    assert w.livesetups.names["sounds"] == "German"


@pytest.mark.parametrize("leave", [False, True])
def test_show_on_the_voice_tab_opens_the_dialog_once_its_in(lazy, monkeypatch, leave):
    from soundboard.features.settings.settings import SettingsDialog
    from soundboard.features.voice.speech.speechpanel import SpeechPanel
    w, shown = lazy, []
    monkeypatch.setattr(SpeechPanel, "show_custom_voices", lambda self: shown.append(self))
    w.cfg.settings_advanced = True   # (an expert card: Show advanced)
    d = SettingsDialog(w, "audio")
    d.voices_show.click()
    assert w.tabs.currentWidget() is w.voice and not w.hurried and not shown
    if leave:   # another tab meanwhile: nothing pops up over it
        w.tabs.setCurrentIndex(0)
    _in(w)
    assert shown == ([] if leave else [w.voice.speech])
    d.close()
    d.deleteLater()
