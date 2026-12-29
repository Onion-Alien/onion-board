"""Clean mic is on by default and is a setting (Settings → Audio, Your mic), not a Voice
tab card: a new user has it on, an existing user's is switched on once, and it runs with
the Voice tab switched off."""
import pytest

from soundboard.sounds.config import Config
from engine.dsp.voicefx import cleanmic
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


# ---------------------------------------------------------------- the default
def test_nothing_saved_is_on():
    assert cleanmic.clean_settings(None)["on"] is True
    assert cleanmic.clean_settings({})["on"] is True
    assert cleanmic.clean_settings({"strength": "light"})["on"] is True
    assert cleanmic.clean_settings({"on": False})["on"] is False


def test_a_new_user_has_it_on():
    cfg = Config.first_start()
    assert cfg.clean_on
    speech = cfg.speech if isinstance(cfg.speech, dict) else {}
    assert cleanmic.clean_settings(speech.get("clean"))["on"] is True


def test_an_existing_user_who_had_it_off_gets_it_on_once():
    """Switched off before (it used to go off with a voice, and switching it off never said
    what that does), it goes on once; switched off after that, it stays off."""
    raw = {"speech": {"voice": "Zira", "clean": {"on": False, "strength": "light",
                                                 "by_voice": True}}}
    cfg = Config.from_raw(raw)
    clean = cfg.speech["clean"]
    assert clean["on"] is True and clean["by_voice"] is False
    assert clean["strength"] == "light" and cfg.speech["voice"] == "Zira"   # the rest kept
    assert cfg.clean_on
    raw2 = {"clean_on": True, "speech": {"clean": {"on": False}}}
    assert Config.from_raw(raw2).speech["clean"]["on"] is False   # once only


def test_an_existing_user_with_nothing_saved_is_on():
    cfg = Config.from_raw({"speech": {"voice": "Zira"}})
    assert cfg.clean_on and "clean" not in cfg.speech   # nothing saved: on (clean_settings)
    cfg = Config.from_raw({})
    assert cfg.clean_on


# ---------------------------------------------------------------- moved out of the Voice tab
def test_the_voice_tab_has_no_clean_mic_card(window):  # noqa: F811
    assert "clean" not in window.voice._tabs
    assert not hasattr(window.voice, "clean")
    assert window.clean_mic.chain is window.voice.chain is window.engine.voice_chain


def test_it_runs_with_the_voice_tab_switched_off(window, monkeypatch):  # noqa: F811
    w = window
    clean = w.clean_mic
    made = []
    monkeypatch.setattr(clean, "ok", True)   # as if RNNoise were there
    monkeypatch.setattr(clean.chain, "set_clean",
                        lambda on, strength="normal", opts=None: made.append(on))
    w.tabctl.set_tab_on("voice", False)
    try:
        assert w.engine.voice_chain is clean.chain   # the chain stays for it
        clean.set_on(True)
        clean.set_on(False)
        clean.set_on(True)
        assert made[-2:] == [False, True] and clean.is_on()
        assert w.cfg.speech["clean"]["on"] is True   # saved by the window
    finally:
        w.tabctl.set_tab_on("voice", True)
    assert not w.tabctl.loaded("voice")
    assert w.engine.voice_chain is clean.chain and clean.is_on()
    w.tabctl.load_tab("voice")
    assert w.voice.chain is clean.chain and clean.is_on()   # the tab back: the same one


def test_the_voice_tabs_saves_never_undo_clean_mics(window, monkeypatch):  # noqa: F811
    """The Voice tab saves its speech settings whole; Clean mic's in there are the window's."""
    w = window
    clean = w.clean_mic
    monkeypatch.setattr(clean, "ok", True)
    monkeypatch.setattr(clean, "_apply", lambda: None)
    clean.set_on(True)
    w._speech_changed({"voice": "Zira", "clean": {"on": False}})   # a stale copy
    assert w.cfg.speech["clean"]["on"] is True and w.cfg.speech["voice"] == "Zira"



# ---------------------------------------------------------------- its switch on Setup
def test_setups_switch_follows_and_asks_before_off(window, monkeypatch):  # noqa: F811
    """Setup's Your mic has Clean mic's switch: off asks first ("Keep it on" keeps it),
    and it follows a switch made anywhere else."""
    from soundboard.ui.kit.dialogs import modalframe
    w = window
    clean, switch = w.clean_mic, w.setup_clean
    monkeypatch.setattr(clean, "ok", True)
    monkeypatch.setattr(clean, "_apply", lambda: None)
    answers = []
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: answers.pop(0))
    clean.set_on(False)
    clean.set_on(True)
    assert switch.isChecked() and not w.setup_clean_row.isHidden()
    answers.append(False)            # Keep it on
    switch.click()
    assert clean.is_on() and switch.isChecked()
    answers.append(True)             # Turn off anyway
    switch.click()
    assert not clean.is_on() and not switch.isChecked()
    switch.click()                   # on again: never asks
    assert clean.is_on() and switch.isChecked() and answers == []
    clean.set_on(False)              # switched elsewhere (Settings, the tray): it follows
    assert not switch.isChecked()


@pytest.fixture
def lang(request):
    """The window made in this language (asked for before `window`)."""
    from soundboard import i18n
    was = i18n.current()
    i18n.set_language(request.param)
    yield request.param
    i18n.set_language(was)


@pytest.mark.parametrize("lang, height", [
    ("en", 640), ("en", 670), ("en", 700), ("en", 730), ("en", 760),
    ("de", 700), ("de", 730), ("de", 799)], indirect=["lang"])
def test_mic_settings_stay_inside_the_window_once_strong_is_picked(
        lang, window, monkeypatch, height):  # noqa: F811
    """Strong's download row made the open pop-up 60 px taller, and nothing moved it: its
    foot went past the window, and past a 768 px screen (Qt: "Unable to set geometry").
    In German it didn't grow enough either: the Download button was cut in half."""
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication
    from soundboard.features.voice.effects import cleanmicpanel
    from soundboard.ui.kit.dialogs import modalframe
    from soundboard.ui.kit.layout import fit
    monkeypatch.setattr(cleanmicpanel.deepfilter, "downloaded", lambda: False)
    w, clean, seen, tallest, whole = window, window.clean_mic, [], [], []

    class Sizes(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Resize:
                tallest.append(obj.height())
            return False
    sizes = Sizes()

    def spin():
        for _ in range(10):
            QApplication.processEvents()

    def exec_(card):   # (asserted below: Qt only prints what's raised in here)
        card.show()
        spin()
        card.installEventFilter(sizes)
        clean.b_strength["strong"].click()
        spin()
        whole.append(clean.b_get.height() >= clean.b_get.sizeHint().height())
        seen.append((card.geometry(), fit.room(card), clean.b_get.size(),
                     clean.b_get.visibleRegion().boundingRect().size()))
        card.done(1)
        return 1
    monkeypatch.setattr(modalframe.InfoCard, "exec", exec_)
    w.resize(1000, height)
    w.move(0, 0)
    w.show()
    w.tabs.setCurrentWidget(w.setup_page)
    w.setup_clean_cog.click()
    [(card_at, room, button, button_seen)] = seen
    assert room.contains(card_at), (card_at, room)
    assert max(tallest, default=0) <= room.height()   # not for a moment either
    assert whole == [True] and button_seen == button   # the Download button, all of it


@pytest.fixture
def segoe(qapp):
    """The font the app has on Windows: which words wrap depends on it."""
    import os
    from pathlib import Path
    from PySide6.QtGui import QFontDatabase
    for name in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"):
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / name))


@pytest.mark.windows
@pytest.mark.fonts   # loads Segoe UI (conftest runs it last)
@pytest.mark.parametrize("lang, preset", [("de", "loud"), ("de", "voice")], indirect=["lang"])
def test_mic_settings_grow_to_their_new_height_in_one_go(
        segoe, lang, window, monkeypatch, preset):  # noqa: F811
    """A preset that needs Strong adds the download row and longer words. The open pop-up
    was asked to be too short for those words first, then right: on Windows Qt refused the
    first ("Unable to set geometry ... InfoCardClassWindow")."""
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication
    from soundboard.features.voice.effects import cleanmicpanel
    from soundboard.ui.kit.dialogs import modalframe
    monkeypatch.setattr(cleanmicpanel.deepfilter, "downloaded", lambda: False)
    w, clean, heights, ends = window, window.clean_mic, [], []

    class Heights(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Resize:
                heights.append(ev.size().height())
            return False
    watch = Heights()

    def exec_(card):   # (asserted below: Qt only prints what's raised in here)
        card.show()
        for _ in range(10):
            QApplication.processEvents()
        ends.append(card.height())
        card.installEventFilter(watch)
        clean.settings.b_preset[preset].click()
        for _ in range(10):
            QApplication.processEvents()
        ends.append(card.height())
        ends.append(card.heightForWidth(card.width()))
        card.done(1)
        return 1
    monkeypatch.setattr(modalframe.InfoCard, "exec", exec_)
    w.resize(1000, 1100)   # (room for all of it: nothing scrolls)
    w.move(0, 0)
    monkeypatch.setattr(modalframe.fit, "screen_room", lambda *_: w.geometry())
    w.show()
    w.tabs.setCurrentWidget(w.setup_page)
    w.setup_clean_cog.click()
    before, after, need = ends
    assert after > before and after == need
    assert heights == [after]   # never another height on the way


def test_setups_mic_settings_open_as_a_pop_up(window, monkeypatch):  # noqa: F811
    """Mic settings on Setup open a pop-up with only the settings; shut, they go back to
    the card (never deleted with the pop-up) and Your mic stays its size."""
    from soundboard.ui.kit.dialogs import modalframe
    w = window
    clean = w.clean_mic
    seen = []

    def exec_(card):
        seen.append((card, clean.settings.window() is card, clean.settings.isVisibleTo(card)))
        card.done(1)
        return 1
    monkeypatch.setattr(modalframe.InfoCard, "exec", exec_)
    for _ in range(2):   # (twice: the second pop-up gets them back as well)
        w.setup_clean_cog.click()
    assert len(seen) == 2 and all(inside and shown for _c, inside, shown in seen)
    assert clean.settings.window() is w and w.setup_clean_card is None
    assert clean.settings.objectName() == "cleansettings"
