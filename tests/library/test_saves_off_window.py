"""A change made in the window is never written to the disk on the window's own thread
(a slow or busy disk froze it there), and is still there after the app closes and starts
again: also when it's closed before a slow disk was done with it."""
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QDialog
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.features.settings.remotehost import RemoteHost
from soundboard.features.setup import discordtalk
from soundboard.features.setup.devices import audiorecovery
from soundboard.features.setup.guides import chatguide, streamguide
from soundboard.sounds import library, saving


def _discord_card(w, monkeypatch):
    w.cfg.hear_on = ""
    monkeypatch.setattr(w.discord_card, "_mode_was_on", lambda key: False)
    w.discord_card._hear_picked("speakers")
    return lambda cfg: cfg.hear_on == "speakers"


def _settings_audio(w, monkeypatch):
    w.cfg.hear_on = ""
    monkeypatch.setattr(chatguide.DiscordSetUp, "start", lambda self: None)
    card = SimpleNamespace(mw=w, window=lambda: w)
    audiorecovery.RecoveryCard._hear_picked(card, "speakers")
    return lambda cfg: cfg.hear_on == "speakers"


def _asked_first(w, monkeypatch):
    w.cfg.hear_on = ""

    def pick(box):
        box.tiles.tiles["speakers"].setChecked(True)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(chatguide.HearOnDialog, "exec", pick)
    assert chatguide.ask_hear_on(w, w)
    return lambda cfg: cfg.hear_on == "speakers"


def _discord_set_up(w, monkeypatch):
    monkeypatch.setattr(chatguide, "show_guide", lambda *a, **k: None)
    monkeypatch.setattr(discordtalk, "set_up", lambda *a, **k: {})
    talk = {"discord": {"noiseCancellation": True}}
    chatguide.DiscordSetUp(w)._finished({"talk": talk, "failed": ["discord"]})
    return lambda cfg: cfg.discord_talk == talk


def _streamer_guide(w, monkeypatch):
    monkeypatch.setattr(w.remctl, "apply_remote", lambda *a, **k: None)
    guide = streamguide.StreamerGuide(w, w)
    guide.turn_on()
    guide.deleteLater()
    return lambda cfg: cfg.api_enabled


def _several_pads(w, monkeypatch):
    w.selection.picked = {"s0", "s1"}
    w.selection.set_volume(0.5)
    return lambda cfg: [m.volume for m in cfg.sounds if m.id in ("s0", "s1")] == [0.5, 0.5]


def _remote_addon(w, monkeypatch):
    host = RemoteHost(w, "some-remote")
    host.settings["token"] = "k"
    host.save()
    return lambda cfg: cfg.remote_addons["some-remote"] == {"token": "k"}


def _update_failed(w, monkeypatch):
    from soundboard.core.upkeep import updates
    monkeypatch.setattr(updates, "report_failure", lambda *a, **k: None)
    w.updctl._remember_failure("99.0.0", "download", "http-timeout")
    return lambda cfg: cfg.update_failures["99.0.0"][0] == 1


CHANGES = [_discord_card, _settings_audio, _asked_first, _discord_set_up, _streamer_guide,
           _several_pads, _remote_addon, _update_failed]


@pytest.mark.parametrize("change", CHANGES, ids=lambda f: f.__name__.strip("_"))
def test_a_change_is_saved_but_not_on_the_window_thread(window, monkeypatch, change):  # noqa: F811
    assert window._saver.flush(30)
    real, writers = saving._write, []

    def slow(snap, **kw):
        writers.append(threading.current_thread())
        time.sleep(0.2)   # (the disk: still busy with it when the app closes below)
        return real(snap, **kw)
    monkeypatch.setattr(saving, "_write", slow)
    kept = change(window, monkeypatch)
    in_use = list(writers)   # (closing saves on the window's thread on purpose)
    window.shutdown()
    assert threading.main_thread() not in in_use, "the window waited for the disk"
    assert window._saver.flush(30)
    assert kept(library.Config.load())   # as the next start reads it


@pytest.mark.parametrize("change", CHANGES, ids=lambda f: f.__name__.strip("_"))
def test_a_change_is_written_at_once_not_only_on_quit(window, monkeypatch, change):  # noqa: F811
    """Ended from outside (a crash, a power cut) right after: the change is on disk."""
    assert window._saver.flush(30)
    kept = change(window, monkeypatch)
    assert window._saver.flush(30)
    assert kept(library.Config.load())
