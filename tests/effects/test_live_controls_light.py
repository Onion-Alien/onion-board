"""Live controls with saved voice combos: opening them, putting a combo on and taking it
off reads only what the combos' chips show. The Voice tab isn't made for it and the speech
helper isn't started (they came along with the chips' pictures and tips before)."""
import pytest
from PySide6.QtCore import QSize

from soundboard.speech.voices import tts
from soundboard.ui.window import taboff
from soundboard.voices import savedvoices, voicesetups
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)
ROBOT = {"robot": {"on": True, "freq": 100, "noise": 0.2, "mix": 1}}
COMBOS = {
    "Robo": {"fx": "Robot", "effects": ROBOT},
    "Own mix": {"effects": ROBOT},
    "My saved one": {"fx": "Gremlin", "effects": ROBOT},
    "Bear": {"ai": {"id": "bear", "name": "Bear", "pitch": 0.0}},
    "Gone AI": {"ai": {"id": "not-there", "name": "Gone", "pitch": 0.0}, "effects": ROBOT},
    "German": {"language": "de"},
    "All of it": {"fx": "Robot", "effects": ROBOT, "language": "ja",
                  "ai": {"id": "nova", "name": "Nova", "pitch": 0.0}},
}


@pytest.fixture
def combos(window, monkeypatch):  # noqa: F811
    """The combos saved, the Voice tab not made; what asked for the speech helper."""
    asked = []
    monkeypatch.setattr(tts.SapiTTS, "warm_up", lambda self: asked.append("list") or [])
    monkeypatch.setattr(tts.SapiTTS, "_start", lambda self: asked.append("start"))
    window.set_option("tabs_off", [k for k in window.cfg.tabs_off if k != "voice"])
    savedvoices.Store().put("Gremlin", ROBOT)
    store = voicesetups.Store()
    for name, setup in COMBOS.items():
        assert store.put(name, setup)
    assert isinstance(window.voice, taboff.VoiceLoading)
    yield asked
    window.live_dock.set_open(False)
    window.livesetups.pick("sounds", "", ask=False)


def _shown(btn) -> dict:
    """What each combo's chip shows: its tip and its picture's pixels."""
    size = QSize(32, 32)
    return {n: (c.toolTip(), c.icon().pixmap(size).toImage())
            for n, c in btn._setup_chips.items() if n}


def test_opening_live_controls_makes_no_voice_tab_and_no_speech_helper(
        window, combos):  # noqa: F811
    btn = window.speed_btn
    window.live_dock.set_open(True)
    assert set(btn._setup_chips) == {"", *COMBOS}
    btn._setup_chips["Robo"].click()                    # on
    assert window.livesetups.names["sounds"] == "Robo"
    assert window.engine.sound_voice["effects"] == ROBOT and "Robo" in btn.text()
    btn._setup_chips[""].click()                        # and off
    assert window.livesetups.names["sounds"] == "" and window.engine.sound_voice == {}
    window.live_dock.set_open(False)
    window.live_dock.set_open(True)
    assert isinstance(window.voice, taboff.VoiceLoading)
    assert not window.tabctl.loaded("voice") and combos == []


def test_the_chips_look_the_same_once_the_voice_tab_is_made(window, combos):  # noqa: F811
    btn = window.speed_btn
    window.live_dock.set_open(True)
    before = _shown(btn)
    assert all(tip and not pic.isNull() for tip, pic in before.values())
    window.live_dock.set_open(False)
    voice = window.tabctl.load_tab("voice")
    assert window.tabctl.loaded("voice") and voice.setups.setups.keys() == COMBOS.keys()
    window.live_dock.set_open(True)
    after = _shown(btn)
    assert {n: t for n, (t, _p) in before.items()} == {n: t for n, (t, _p) in after.items()}
    assert [n for n in COMBOS if before[n][1] != after[n][1]] == []
