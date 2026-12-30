"""The tray's voice menu, Settings' Add a voice server, the *Install again?* bar, chat and
alerts never make the Voice tab in one go (that held the window for over half a second): it's
made a piece at a time and the action done then, or not made at all."""
import pytest
from conftest import process_events
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QPushButton

from soundboard.addons import addonmarks, modules
from soundboard.control.api import remote, streamapi
from soundboard.features.voice.ai import aivoicelook
from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
from soundboard.features.voice.speech.speechinstall import SpeechInstalls
from soundboard.features.voice.speech.speechpanel import SpeechPanel
from soundboard.ui.window import taboff
from test_mainwindow import window  # noqa: F401  (the real MainWindow)
from test_voice_tab_in_steps import _in, _on, lazy  # noqa: F401

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)


def _until(cond):
    process_events(QApplication.instance(), cond)


def _unmade(w):
    return isinstance(w.voice, taboff.VoiceLoading) and not w.hurried


# ------------------------------------------------------------------ the tray's voice menu
@pytest.fixture
def tray(lazy, monkeypatch):  # noqa: F811
    """(the window, its tray menu's rows by name), two voices and an AI voice starred."""
    w = lazy
    w.cfg.voice_fx = {**w.cfg.voice_fx, "favorites": ["Robot", "Chipmunk", "Gone"]}
    w.cfg.speech = {**w.cfg.speech, "ai": {"favorites": ["bear", "gone"]}}
    monkeypatch.setattr(aivoicelook, "read_voices",
                        lambda *_a: [{"id": "bear", "name": "Bear & cub"}])
    w._tray_voices = QMenu()   # (no tray icon under test)
    w._fill_tray_voices()

    def rows():
        r = w._tray_rows
        return {**{n: a for a, n in r["fx"]}, **{v: a for a, v in r["ai"]},
                "power": r["power"], "now": r["fx_now"], "ai_now": r["ai_now"]}
    return w, rows


def test_the_trays_voice_menu_opens_without_making_the_tab(tray):
    w, rows = tray
    assert _unmade(w) and "voice" not in w.tabctl._making
    r = rows()
    assert set(r) == {"Robot", "Chipmunk", "bear", "power", "now", "ai_now"}
    assert r["bear"].text() == "Bear && cub" and not any(a.isChecked() for a in r.values())
    assert r["power"].text() == "Turn on the voice changer"


def test_a_voice_picked_in_the_tray_goes_on_once_the_tab_is_in(tray):
    w, rows = tray
    rows()["Robot"].trigger()
    assert _unmade(w) and rows()["Robot"].isChecked()   # it says so meanwhile
    assert rows()["power"].text() == "Turn voices off"
    _in(w)
    assert _on(w) and w.voice.fx.preset == "Robot" and rows()["Robot"].isChecked()


def test_the_last_voice_picked_in_the_tray_is_the_only_one_that_goes_on(tray, monkeypatch):
    w, rows = tray
    picked, real = [], w.hkctl.pick_voice
    monkeypatch.setattr(w.hkctl, "pick_voice", lambda n: (picked.append(n), real(n)))
    rows()["Robot"].trigger()
    w._fill_tray_voices()   # the menu opened again
    assert rows()["Robot"].isChecked()
    rows()["Chipmunk"].trigger()
    assert not rows()["Robot"].isChecked() and rows()["Chipmunk"].isChecked()
    _in(w)
    assert picked == ["Chipmunk"] and w.voice.fx.preset == "Chipmunk"


@pytest.mark.parametrize("row", ["Robot", "power"])
def test_a_voice_taken_back_in_the_tray_before_the_tab_is_in_never_goes_on(
        tray, monkeypatch, row):
    w, rows = tray
    changes = []
    monkeypatch.setattr(w, "_voice_fx_changed", changes.append)
    rows()["Robot"].trigger()
    rows()[row].trigger()   # the ticked one again, or Turn voices off
    assert not rows()["Robot"].isChecked()
    _in(w)
    assert not _on(w) and not changes


def test_the_voice_changer_turned_on_in_the_tray(tray):
    w, rows = tray
    rows()["power"].trigger()
    assert _unmade(w)
    _in(w)
    assert _on(w)


def test_an_ai_voice_picked_in_the_tray_starts_once(tray, monkeypatch):
    w, rows = tray
    began = []
    monkeypatch.setattr(w.hkctl, "pick_ai_voice", began.append)
    rows()["bear"].trigger()
    assert _unmade(w) and not began and rows()["bear"].isChecked()
    assert rows()["ai_now"].text() == "AI voice: Bear && cub"
    _in(w)
    assert began == ["bear"]


def test_a_key_taken_from_an_ai_voice_names_it_without_making_the_tab(tray):
    w, _rows = tray
    w.cfg.voice_hotkeys = {"ai:bear": "ctrl+7"}
    assert w.hkctl._clear_voice_hotkey("ctrl+7") == ["Bear & cub"]
    assert _unmade(w)


# ------------------------------------------------------------------ Add a voice server
@pytest.mark.parametrize("moved_on", [None, "closed", "page", "gone", "dialog"])
def test_add_a_voice_server_opens_once_and_only_over_settings(lazy, monkeypatch, moved_on):  # noqa: F811
    w, opened, over = lazy, [], None
    monkeypatch.setattr(SpeechPanel, "_add_voice_server", lambda self: opened.append(self))
    w.cfg.settings_advanced = True   # (an expert card: Show advanced)
    w.show()
    w.setctl.open_settings("audio")
    _until(lambda: w.setctl.settings_open())
    d = w.setctl._settings_dlg
    add = next(b for b in d.findChildren(QPushButton) if b.text() == "Add a voice server")
    d.audio_tabs.open_tab("voices")
    assert d.voices_card.isVisible()
    add.click()
    assert _unmade(w) and not opened
    add.click()   # impatient: still one dialog
    if moved_on == "closed":
        w.setctl.close_settings()
    elif moved_on == "page":
        d.audio_tabs.chips[0].click()
    elif moved_on == "gone":
        w.tabctl.set_tab_on("voice", False)
    elif moved_on == "dialog":
        over = QDialog(w)
        over.setModal(True)
        over.show()
    if moved_on == "gone":
        _until(lambda: "voice" not in w.tabctl._wanted)
    else:
        _in(w)
    assert len(opened) == (0 if moved_on else 1)
    if over is not None:
        over.close()
    w.setctl.close_settings()


# ------------------------------------------------------------------ Install again?
SPANISH = f"{addonmarks.TRANSLATION}xx"


@pytest.fixture
def cut_off(lazy, monkeypatch, tmp_path):  # noqa: F811
    """`cut_off(key)`: the bar asks about it. What it began: the list."""
    w, began = lazy, []
    lang = modules.ModuleInfo(id="xx", name="Spanish", version="1", description="",
                              kind="translation", path=tmp_path, language="es",
                              language_name="Spanish")
    real = modules.discover
    monkeypatch.setattr(modules, "discover", lambda *a: [*real(*a), lang])
    monkeypatch.setattr(AiVoicePanel, "_get", lambda self: began.append("ai"))
    monkeypatch.setattr(AiVoicePanel, "_install", lambda self, *a, **k: began.append("ai"))
    monkeypatch.setattr(SpeechInstalls, "_download", lambda self, m: began.append(m.id))

    def ask(key):
        addonmarks.folder().mkdir(parents=True, exist_ok=True)
        (addonmarks.folder() / key).touch()
        w.addonctl.start()
        _until(lambda: not w.addon_bar.isHidden())
        assert not w.addon_bar.isHidden()
        return began
    return ask


@pytest.mark.parametrize("key, what", [(addonmarks.AI_VOICES, "ai"), (SPANISH, "xx")])
@pytest.mark.parametrize("leave", [False, True])
def test_install_again_starts_once_the_tab_is_in(lazy, cut_off, key, what, leave):  # noqa: F811
    w, began = lazy, cut_off(key)
    assert _unmade(w) and "voice" not in w.tabctl._making   # asking makes no tab
    w.addonctl.yes_btn.click()
    assert _unmade(w) and w.tabs.currentWidget() is w.voice and not began
    assert w.addon_bar.isHidden() and addonmarks.cut_off() == [key]   # (closed now: asked again)
    if leave:
        w.tabs.setCurrentIndex(0)
    _in(w)
    assert began == [what] and addonmarks.cut_off() == []
    assert (w.tabs.currentIndex() == 0) == leave   # never pulled back to it


def test_install_again_with_the_tab_switched_off_meanwhile_does_nothing(lazy, cut_off):  # noqa: F811
    w, began = lazy, cut_off(addonmarks.AI_VOICES)
    w.addonctl.yes_btn.click()
    w.tabctl.set_tab_on("voice", False)
    _until(lambda: "voice" not in w.tabctl._wanted)
    assert not began and not w.hurried and addonmarks.cut_off() == [addonmarks.AI_VOICES]


# ------------------------------------------------------------------ chat, alerts, the AI prompt
def test_the_voices_list_is_the_same_without_the_tab(lazy):  # noqa: F811
    from soundboard.voices import savedvoices
    w = lazy
    savedvoices.Store().merge([{"name": "My echo", "effects": {"echo": {"on": True}}}])
    before = remote.voice_names(w)
    assert _unmade(w) and "My echo" in before
    w.tabctl.load_tab("voice")
    assert remote.voice_names(w) == before


def test_chats_voice_and_line_wait_for_the_tab_in_their_order(lazy, monkeypatch):  # noqa: F811
    w, said = lazy, []
    monkeypatch.setattr(SpeechPanel, "say_line",
                        lambda self, text, *_a: said.append((text, _on(w), w.voice.fx.preset)))
    streamapi.set_chat_rules(w, {"on": "1", "say": "everyone", "voice": "everyone",
                                 "cooldown": "0", "user_cooldown": "0"})
    for line in ("!voice robot", "!say hello"):
        status, body = streamapi.chat(w, {"user": "Ann", "message": line})
        assert status == 200 and body["handled"], body
    assert _unmade(w) and not said
    _in(w)
    assert said == [("hello", True, "Robot")]


def test_a_timed_voice_that_ended_with_the_tab_let_go_makes_no_tab(lazy, monkeypatch):  # noqa: F811
    w, ends = lazy, []
    w.tabctl.load_tab("voice")
    w.hurried.clear()
    with monkeypatch.context() as m:
        m.setattr(streamapi.QTimer, "singleShot", lambda _ms, *a: ends.append((_ms, a[-1])))
        streamapi.voice_for(w, "Robot", 5)
    w.voice.fx.btn_power.setChecked(False)   # switched off by hand
    w.tabctl._swap_tab("voice")              # (let go once idle)
    next(fn for ms, fn in ends if ms == 5000)()
    assert isinstance(w.voice, taboff.VoiceLoading) and "voice" not in w.tabctl._making
