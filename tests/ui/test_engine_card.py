"""The card the main window shows when the native audio engine didn't load."""
import socket
import time
import urllib.error

import pytest
from conftest import said
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from engine.dsp import nativedsp
from engine.playback import nativeengine
from soundboard import __version__
from soundboard.core.upkeep import updates


BLOCKED = "Windows blocked a part of Onion Board"
DAMAGED = "One of Onion Board's files is missing or damaged"


def broken(monkeypatch, dsp: str = "", engine: str = ""):
    """The DLLs as they are when they didn't load, with why ("" for one that did)."""
    monkeypatch.setattr(nativeengine, "failed", lambda: engine or None)
    monkeypatch.setattr(nativeengine, "FAULT", engine)
    monkeypatch.setattr(nativedsp, "FAULT", dsp)


def test_a_blocked_engine_gets_one_card_that_stays(window, monkeypatch):  # noqa: F811
    broken(monkeypatch, engine="err-4551")
    window._tell_engine_failed()
    window._tell_engine_failed()   # (one key: never two of them)
    text = said(window)
    assert text.count(BLOCKED) == 1 and "Your sounds can't play because of that" in text
    assert "Reinstalling doesn't change it" in text and "Repair" not in text


def test_blocked_audio_maths_is_said_once_a_version(window, monkeypatch):  # noqa: F811
    """Everything else plays: not a card at every start for what nobody can change."""
    broken(monkeypatch, dsp="err-4551")
    window._tell_engine_failed()
    text = said(window)
    assert text.count(BLOCKED) == 1 and "mic and voices still work" in text
    assert window.cfg.blocked_told == __version__
    monkeypatch.setattr(window, "tell", lambda *a, **k: pytest.fail("said again"))
    window._tell_engine_failed()


def test_a_damaged_file_offers_repair(window, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(window.updctl, "repair", lambda: asked.append(1))
    broken(monkeypatch, dsp="missing")
    told = []
    monkeypatch.setattr(window, "tell", lambda *a, **k: told.append((a, k)))
    window._tell_engine_failed()
    window._tell_engine_failed()   # (every start: it can be put right)
    assert len(told) == 2 and told[0][0][0] == DAMAGED
    word, press = told[0][1]["action"]
    press()
    assert word == "Repair" and asked


def settle(qapp, ready):
    until = time.monotonic() + 10
    while not ready() and time.monotonic() < until:
        qapp.processEvents()
        time.sleep(0.01)
    assert ready()


def test_repair_downloads_this_version_again(qapp, window, monkeypatch):  # noqa: F811
    rel = updates.Release(__version__, "", "", "https://example.com/setup.exe")
    got = []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "latest", lambda *a, **k: rel)
    monkeypatch.setattr(window.updctl, "download_update", lambda: got.append(1))
    window.updctl.repair()
    settle(qapp, lambda: got)
    assert window.updctl.release is rel


def test_repair_with_no_connection_can_be_tried_again(qapp, window, monkeypatch,  # noqa: F811
                                                      caplog):
    """The card is gone once Repair is pressed: with only the download page offered, the
    next try was at the next start. No internet isn't a bug, so no error in the log."""
    def no(*_a, **_k):
        raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "latest", no)
    monkeypatch.setattr(window.updctl, "download_update", lambda: pytest.fail("no release"))
    told = []
    monkeypatch.setattr(window, "tell", lambda *a, **k: told.append((a, k)))
    window.updctl.repair()
    settle(qapp, lambda: told)
    assert told[0][0][0] == "Couldn't update" and "internet" in told[0][0][1]
    word, press = told[0][1]["action"]
    assert word == "Try again" and press == window.updctl.repair
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_a_version_that_isnt_out_is_never_replaced_by_an_older_one(qapp, window,  # noqa: F811
                                                                  monkeypatch):
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "latest", lambda *a, **k: updates.Release(
        "0.0.1", "", "", "https://example.com/setup.exe"))
    monkeypatch.setattr(window.updctl, "download_update", lambda: pytest.fail("older"))
    told = []
    monkeypatch.setattr(window, "tell", lambda *a, **k: told.append((a, k)))
    window.updctl.repair()
    settle(qapp, lambda: told)
    assert told[0][1]["action"][0] == "Open the download page"


def after_a_repair(window, monkeypatch, log: str):  # noqa: F811
    """The start after Repair, its installer having left `log`: what was said."""
    window.cfg.setup_done, window.cfg.whats_new_seen = True, __version__
    window.show()
    window.cfg.update_pending = __version__
    updates.INSTALL_LOG.parent.mkdir(parents=True, exist_ok=True)
    updates.INSTALL_LOG.write_text(log, encoding="utf-8")
    window.updctl.after_update()
    window._tell_engine_failed()   # (the start's own card, whichever comes first)
    return said(window)


def test_a_repair_that_couldnt_install_says_so(window, monkeypatch):  # noqa: F811
    """Another program held a file: the installer changed nothing, and the app said it was
    up to date next to the same card as before."""
    broken(monkeypatch, dsp="missing")
    text = after_a_repair(window, monkeypatch, "A file in _internal is in use; stopping before "
                                               "anything is deleted")
    assert "up to date" not in text and DAMAGED not in text
    assert text.count("The repair didn't finish") == 1 and "Restart your PC" in text
    assert "Repair" in text


def test_a_repair_that_worked_is_up_to_date(window, monkeypatch):  # noqa: F811
    broken(monkeypatch)
    monkeypatch.setattr(window, "_tell_engine_failed", lambda: None)   # (nothing's broken)
    text = after_a_repair(window, monkeypatch, "Installation process succeeded.")
    assert "up to date" in text and "didn't finish" not in text


def test_no_card_while_the_engine_runs_or_before_it_is_tried(monkeypatch):
    monkeypatch.setattr(nativeengine, "_TRIED", False)
    monkeypatch.setattr(nativeengine, "_WHY", "it's version 1, this app needs 3")
    assert nativeengine.failed() is None   # (not tried yet)
    monkeypatch.setattr(nativeengine, "_TRIED", True)
    monkeypatch.setattr(nativeengine, "_ONE", object())
    assert nativeengine.failed() is None   # (running)
    monkeypatch.setattr(nativeengine, "_ONE", None)
    assert nativeengine.failed() == "it's version 1, this app needs 3"


def test_the_card_comes_up_when_only_the_audio_maths_is_missing(qapp, app_dir, monkeypatch,
                                                                request):
    """Its DLL gone, the engine's fine: nothing said why effects didn't work."""
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(nativedsp, "FAULT", "missing")
    monkeypatch.setattr(nativeengine, "failed", lambda: None)
    w = request.getfixturevalue("window")
    settle(qapp, lambda: DAMAGED in said(w))
