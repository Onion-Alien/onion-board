"""A newer AI voices, voice trainer or language voice found as the app starts installs itself
from the Voice tab. Not made yet, the tab is made a piece at a time first: in one go it held
the window for 7 to 10 s on a slower PC."""
import time

import pytest
from PySide6.QtWidgets import QApplication
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.addons import autoupdate
from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
from soundboard.features.voice.ai.trainvoicesection import TrainSection
from soundboard.features.voice.speech.speechinstall import SpeechInstalls
from soundboard.ui.rail.tabinfo import TAB_INDEX
from soundboard.ui.window import taboff
from soundboard.ui.window.tabs import tabcontrol

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)
AI, TRAINER = autoupdate.aiaddon.Offer("9.9.9"), autoupdate.aiaddon.Offer("0.9.9")
ALL = ["ai", ("trainer", "0.9.9"), {"es"}]


def _wait(cond, secs=15.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.002)
    assert cond()


def _settle():
    for _ in range(30):
        QApplication.processEvents()


@pytest.fixture
def board(window, monkeypatch):  # noqa: F811
    """(the window, the updates begun, how many times the tab was made, its turns)"""
    began, made, turns = [], [], []
    monkeypatch.setattr(autoupdate, "wanted", lambda cfg: cfg.update_auto)
    window.cfg.update_auto = True
    monkeypatch.setattr(AiVoicePanel, "auto_update", lambda self: began.append("ai"))
    monkeypatch.setattr(TrainSection, "auto_update",
                        lambda self, offer: began.append(("trainer", offer.version)))
    monkeypatch.setattr(SpeechInstalls, "auto_get_voice", lambda self, ids: began.append(ids))
    monkeypatch.setattr(tabcontrol, "STEP_S", 0.0005)   # many turns on any PC
    new, step = window._new_tab, window.tabctl._step
    monkeypatch.setattr(window, "_new_tab", lambda key: (made.append(key), new(key))[1])
    monkeypatch.setattr(window.tabctl, "_step", lambda key: (turns.append(key), step(key)))
    assert isinstance(window.voice, taboff.VoiceLoading)
    return window, began, made, turns


def _found():
    return autoupdate.Found(ai=AI, trainer=TRAINER, voiceless=frozenset({"es"}))


def test_the_window_goes_on_while_the_tab_is_made_then_all_update_once(board):
    w, began, made, turns = board
    before = w.tabs.currentIndex()
    w.updctl._on_addons_update(_found())
    assert isinstance(w.voice, taboff.VoiceLoading) and not began   # nothing in one go
    _wait(lambda: bool(began))
    _settle()
    assert began == ALL and made == ["voice"] and len(turns) > 5
    assert w.tabs.currentIndex() == before


@pytest.mark.parametrize("found, does", [
    (autoupdate.Found(ai=AI), ALL[:1]), (autoupdate.Found(trainer=TRAINER), ALL[1:2]),
    (autoupdate.Found(voiceless=frozenset({"es"})), ALL[2:])])
def test_each_one_alone(board, found, does):
    w, began, made, _turns = board
    w.updctl._on_addons_update(found)
    _wait(lambda: bool(began))
    _settle()
    assert began == does and made == ["voice"]


def test_nothing_found_makes_no_tab(board):
    w, began, made, _turns = board
    w.updctl._on_addons_update(autoupdate.Found())
    _settle()
    assert not began and not made


@pytest.mark.parametrize("after", [0, 1, 4])
def test_the_tab_opened_meanwhile(board, after):
    w, began, made, turns = board
    w.show()
    w.updctl._on_addons_update(_found())
    _wait(lambda: len(turns) >= after)
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    _wait(lambda: bool(began))
    _settle()
    assert began == ALL and made == ["voice"]
    assert w.tabs.currentWidget() is w.voice and w.tabctl.loaded("voice")


def test_the_tab_being_opened_already(board):
    w, began, made, turns = board
    w.show()
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    _wait(lambda: len(turns) >= 2)
    w.updctl._on_addons_update(_found())
    _wait(lambda: bool(began))
    _settle()
    assert began == ALL and made == ["voice"]


def test_a_tab_there_already_updates_at_once(board):
    w, began, made, _turns = board
    w.tabctl.load_tab("voice")
    w.updctl._on_addons_update(_found())
    assert began == ALL and made == ["voice"]


def test_the_app_closed_meanwhile_starts_nothing(board):
    w, began, _made, turns = board
    w.updctl._on_addons_update(_found())
    _wait(lambda: len(turns) >= 2)
    w.shutdown()
    _settle()
    n = len(turns)
    _settle()
    assert not began and len(turns) == n


@pytest.mark.parametrize("how", ["tab off", "unticked"])
def test_switched_off_meanwhile_starts_nothing(board, how):
    w, began, _made, turns = board
    w.updctl._on_addons_update(_found())
    _wait(lambda: len(turns) >= 2)
    if how == "tab off":
        w.tabctl.set_tab_on("voice", False)
    else:
        w.cfg.update_auto = False
    _wait(lambda: not w.tabctl._making and not w.tabctl.made)
    _settle()
    assert not began and not w.tabctl._wanted
    w.tabctl.set_tab_on("voice", True)   # back on: it opens as ever
    w.show()
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    _wait(lambda: w.tabctl.loaded("voice"))
    assert w.tabs.currentWidget() is w.voice and not began
