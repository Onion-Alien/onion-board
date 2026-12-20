"""Discord's own settings wiping out sounds (soundboard.features.setup.discordcfg): the urgent bar in
the real MainWindow (offscreen) and the Discord guide's advice on the mic vs the cable.
Discord isn't really read: a fake store sits in the test's own folder."""
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from soundboard.features.setup import discordcfg as dc
from soundboard.features.setup.guides import chatguide
from conftest import process_events
from test_discordcfg import folder, store
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def found(**over):
    return [dc.parse({"default": dict({"activeInputProfile": "CUSTOM",
                                       "noiseCancellation": False, "echoCancellation": False,
                                       "automaticGainControl": False,
                                       "modeOptions": {"vadUseKrisp": False,
                                                       "autoThreshold": False}},
                                      **over)})]


def test_studio_on_the_mic_gets_the_urgent_bar(window, monkeypatch):
    monkeypatch.setattr(chatguide, "on_mic", lambda mw: True)
    window.alertctl._on_discord((found(activeInputProfile="STUDIO"), ("sig",)))
    assert not window.urgent_bar.isHidden()
    assert "Studio" in window.urgent_lbl.text() and "Custom" in window.urgent_lbl.text()
    assert window.urgent_btn.text() == "Fix Discord"
    started = []   # Fix Discord: Bun sets it up (chatguide.set_up_discord), then re-checks
    monkeypatch.setattr(chatguide, "set_up_discord",
                        lambda mw, *a, **k: started.append((mw, k.get("then"))))
    window.urgent_btn.click()
    assert [mw for mw, _then in started] == [window] and started[0][1] is not None
    window.alertctl._on_discord((found(), ("sig2",)))          # fixed in Discord
    assert window.urgent_bar.isHidden()


def test_studio_on_the_cable_is_fine_but_krisp_is_not(window, monkeypatch):
    monkeypatch.setattr(chatguide, "on_mic", lambda mw: False)
    window.alertctl._on_discord((found(activeInputProfile="STUDIO"), ("a",)))
    assert window.urgent_bar.isHidden()
    window.alertctl._on_discord((found(noiseCancellation=True), ("b",)))
    assert not window.urgent_bar.isHidden() and "Krisp" in window.urgent_lbl.text()


def test_unchanged_files_and_no_discord(window, monkeypatch):
    monkeypatch.setattr(chatguide, "on_mic", lambda mw: True)
    window.alertctl._on_discord((found(noiseCancellation=True), ("a",)))
    assert not window.urgent_bar.isHidden()
    window.alertctl._on_discord((None, ("a",)))               # files unchanged: nothing re-read
    assert not window.urgent_bar.isHidden()
    window.alertctl._on_discord(([], None))                   # Discord closed
    assert window.urgent_bar.isHidden()


def test_hiding_it_lasts_until_the_settings_change(window, monkeypatch):
    monkeypatch.setattr(chatguide, "on_mic", lambda mw: True)
    window.alertctl._on_discord((found(echoCancellation=True), ("a",)))
    window.urgent_bar.close_btn.click()
    assert window.urgent_bar.isHidden()
    window.alertctl._on_discord((found(echoCancellation=True, automaticGainControl=True), ("b",)))
    assert not window.urgent_bar.isHidden()          # something new is wrong


def test_the_tick_reads_on_a_worker(window, monkeypatch, qapp):
    from conftest import process_events
    from engine.capture import appaudio
    (folder() / "000005.log").write_bytes(store(activeInputProfile="STUDIO"))
    monkeypatch.setattr(chatguide, "on_mic", lambda mw: True)
    monkeypatch.setattr(appaudio, "_process_table", lambda: {7: (1, "discord.exe")})
    window.alertctl._discord_tick()
    assert process_events(qapp, lambda: window.alertctl.discord_found)
    assert window.alertctl.discord_problems() == [dc.STUDIO]
    # (the start-up tick, 3 s after the window, can land meanwhile on a slow runner)
    assert process_events(qapp, lambda: not window.alertctl._discord_reading)


def test_guide_on_the_mic_says_custom_not_studio(window, monkeypatch):
    """Straight into my mic, Studio skips Onion Board: the guide must never send people
    there, and it shows what their Discord is set to."""
    (folder() / "000005.log").write_bytes(store(activeInputProfile="STUDIO"))
    g = chatguide.DiscordGuide(window, window, "Microphone (USB headset)", kept=True)
    assert process_events(QApplication.instance(), lambda: not g._reading, 3)
    text = " ".join(lbl.text() for lbl in g.findChildren(chatguide.QLabel))
    assert "choose <b>Custom</b>" in text and "choose <b>Studio</b>" not in text
    assert "Bypass System Audio Input Processing" in text
    assert not g.settings.isHidden() and "skips Onion Board" in g.settings.text()
    for issue in ("not_heard", "suppression", "agc"):
        html = chatguide.result_html({"issues": [issue]}, "Mic", kept=True)
        assert "<b>Studio</b>." not in html and "Custom" in html, issue
    g.done(0)


def test_guide_on_the_cable_still_says_studio(window):
    (folder() / "000005.log").write_bytes(store(activeInputProfile="STUDIO"))
    g = chatguide.DiscordGuide(window, window, "CABLE Output")
    assert process_events(QApplication.instance(), lambda: not g._reading, 3)
    text = " ".join(lbl.text() for lbl in g.findChildren(chatguide.QLabel))
    assert "choose <b>Studio</b>" in text
    assert "right for your sounds" in g.settings.text()
    g.done(0)


def test_guide_reads_discords_files_off_the_ui_thread(window, monkeypatch):
    """The guide's 2 s watch read Discord's files on the UI thread: a slow or sleeping
    disk froze the window. It reads on a worker and shows what it found after."""
    (folder() / "000005.log").write_bytes(store(activeInputProfile="STUDIO"))
    gate, real = threading.Event(), dc.signature
    monkeypatch.setattr(dc, "signature", lambda *a: (gate.wait(3), real(*a))[1])
    t0 = time.monotonic()
    g = chatguide.DiscordGuide(window, window, "Microphone (USB headset)", kept=True)
    g._read_settings()                       # the watch's tick while it's still reading
    assert time.monotonic() - t0 < 0.5
    assert g.settings.isHidden() and g._reading
    gate.set()
    assert process_events(QApplication.instance(), lambda: not g._reading, 3)
    assert not g.settings.isHidden() and "skips Onion Board" in g.settings.text()
    g.done(0)


def test_every_problem_has_words():
    for p in dc.ORDER:
        assert p in chatguide.SETTING_FIXES
        from soundboard.ui.window.notices.alertcontrol import DISCORD_URGENT
        assert "{name}" in DISCORD_URGENT[p]


def test_hiding_a_top_bar_leaves_the_focus_alone(window):
    """A click on a bar's ✕ never takes the focus, so hiding the bar can't pass it on to
    the sidebar's Sounds button."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton
    for bar in window.TOP_BARS:
        buttons = getattr(window, bar).findChildren(QPushButton)
        assert buttons, bar
        for b in buttons:
            assert b.focusPolicy() == Qt.FocusPolicy.TabFocus, (bar, b.objectName())


def test_noise_problems_point_to_clean_mic(window, monkeypatch):
    """Discord's noise removal switched off: Onion Board's Clean mic does it instead
    (when this copy has it); other problems don't mention it."""
    from engine.dsp.voicefx import cleanmic
    monkeypatch.setattr(chatguide, "on_mic", lambda mw: True)
    monkeypatch.setattr(cleanmic, "available", lambda: True)
    window.alertctl._on_discord((found(noiseCancellation=True), ("a",)))
    assert "Clean mic" in window.urgent_bar.text()
    window.alertctl._on_discord((found(activeInputProfile="STUDIO"), ("b",)))
    assert "Clean mic" not in window.urgent_bar.text()
    monkeypatch.setattr(cleanmic, "available", lambda: False)
    window.alertctl._on_discord((found(noiseCancellation=True), ("c",)))
    assert "Krisp" in window.urgent_bar.text() and "Clean mic" not in window.urgent_bar.text()
