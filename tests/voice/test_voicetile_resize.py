"""A voice card's height follows its width: after the window is resized, a card whose
detail now wraps onto one more line grows to show it (its last line was cut)."""
import pytest
from PySide6.QtTest import QTest

from test_mainwindow import window  # noqa: F401


def _cut_cards(v):
    from soundboard.features.voice.presets.voicetiles import VoiceTile
    return [(t.title, t.width(), t.height(), t._detailed_h())
            for t in v.findChildren(VoiceTile)
            if t.isVisible() and t.detailed and t.height() < t._detailed_h()]


@pytest.mark.parametrize("hidden", [False, True])
def test_voice_cards_fit_their_lines_after_a_resize(window, hidden):  # noqa: F811
    """Every width from wide to narrow and back, whether the window is resized with the
    Voice tab showing or while another tab is (as the README pictures are taken)."""
    w, v = window, window.voice
    w.resize(1180, 720)
    w.show()
    w.tabs.setCurrentWidget(v)
    QTest.qWait(300)
    for width in (1700, 1400, 1180, 1000, 860, 720, 600, 520, 440, 700, 1100, 1500, 1700):
        if hidden:
            w.tabs.setCurrentWidget(w.sounds_page)
            QTest.qWait(50)
        w.resize(width, 800)
        QTest.qWait(150)
        if hidden:
            w.tabs.setCurrentWidget(v)
        QTest.qWait(250)
        assert not _cut_cards(v), (width, _cut_cards(v))
