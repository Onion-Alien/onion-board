"""The Languages card asks the disk about each language once, not on the window's thread
while the tab is made: on a slow drive each check held the window."""
import collections
import threading
import time

import pytest

from soundboard.speech.realtime import translation
from soundboard.speech.voices import tts
from soundboard.ui.kit.layout.steps import finish
from tests.conftest import process_events
from tests.voice.test_voicepanel import FakeEngine


@pytest.fixture
def asked(monkeypatch):
    """Who asked about which language: [(language, on the window's thread)]."""
    monkeypatch.setattr(tts.SapiTTS, "warm_up", lambda self: ["Microsoft Zira Desktop"])
    got, real = [], translation.is_downloaded

    def is_downloaded(m):
        got.append((m.language, threading.current_thread() is threading.main_thread()))
        return real(m)
    monkeypatch.setattr(translation, "is_downloaded", is_downloaded)
    return got


def _begin():
    from soundboard.features.voice.voicepanel import VoicePanel
    return VoicePanel(FakeEngine(), {"enabled": False, "effects": {}}, {}, steps=True)


@pytest.fixture
def panel(qapp, asked):
    p = _begin()
    finish(p.build_steps)
    yield p
    p.shutdown()
    p.deleteLater()


def _times(asked):
    return collections.Counter(code for code, _ui in asked)


def _put(m):
    d = translation.model_dir(m)
    (d / "model").mkdir(parents=True)
    (d / "model" / "model.bin").write_bytes(b"x")
    (d / "sentencepiece.model").write_bytes(b"x")


def test_making_the_tab_asks_each_language_once_and_not_on_the_windows_thread(panel, asked):
    langs = [m.language for m in panel.speech.langs]
    assert len(langs) > 20
    assert _times(asked) == dict.fromkeys(langs, 1)
    assert not any(ui for _code, ui in asked)


def test_using_the_tab_asks_no_more(panel, asked):
    s = panel.speech
    asked.clear()
    for key in ("ready", "favs", ""):
        s.show_group(key)
    s._fit_width(500)
    s._fit_width(1500)
    s.installs._net_changed()
    panel._check_voices_need()
    s.set_language(s.langs[0].language, tell=False)
    s.set_language(s.langs[1].language, tell=False)
    assert asked == []


def test_a_slow_drive_leaves_the_window_free(qapp, asked, monkeypatch):
    opens, real = threading.Event(), translation.is_downloaded

    def slow(m):
        assert opens.wait(5)
        return real(m)
    monkeypatch.setattr(translation, "is_downloaded", slow)
    p = _begin()
    for _piece in p.build_steps:
        if hasattr(p, "speech") and hasattr(p.speech, "b_keep"):
            break          # all but the languages
    longest = 0.0
    for _i in range(20):
        t0 = time.monotonic()
        next(p.build_steps)
        longest = max(longest, time.monotonic() - t0)
    assert longest < 2 and not p.speech._tile        # still on their way, the window isn't
    opens.set()
    finish(p.build_steps)
    assert len(p.speech._tile) == len(p.speech.langs) > 20
    p.shutdown()
    p.deleteLater()


def test_the_list_is_right_after_a_download_and_a_removal(panel, asked, qapp, modal_answers):
    s = panel.speech
    m = next(x for x in s.langs if translation.has_model(x))
    assert s._tile[m.language].property("missing") and s._group_count("ready") == 0
    _put(m)
    s.installs._dl_busy = m
    asked.clear()
    s.installs._on_dl_done("")
    assert not s._tile[m.language].property("missing") and s._group_count("ready") == 1
    assert "(" not in s.cb_lang.itemText(s.cb_lang.findData(m.language))
    assert _times(asked)[m.language] == 1
    s.set_language(m.language, tell=False)
    assert s._lang() is m
    modal_answers.add("confirm", True)
    s.installs._remove_download()
    assert process_events(qapp, lambda: s._tile[m.language].property("missing"))
    assert s._group_count("ready") == 0
