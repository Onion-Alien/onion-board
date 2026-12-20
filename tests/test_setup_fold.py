"""Setup tab: the EQ folds while off, Set up your voice apps waits for a chat to connect,
and the cards are always open."""
from test_mainwindow import window  # noqa: F401

from soundboard.mic import directmic as dm
from soundboard.audio import engine as eng
from soundboard.ui.kit.panels.panel import EqPanel


class _Stream:
    def stop(self):
        pass
    close = stop


def test_setup_eq_folds_to_its_header_while_off(window):  # noqa: F811
    eq = window.eq
    eq.chk_on.setChecked(False)
    assert eq.body.isHidden()
    assert not eq.chk_on.isHidden() and not eq.cb_target.isHidden()   # the header row stays
    eq.chk_on.setChecked(True)
    assert not eq.body.isHidden()
    eq.chk_on.setChecked(False)
    eq.cb_preset.setCurrentIndex(1)   # picking a preset turns it on, and opens it
    assert eq.chk_on.isChecked() and not eq.body.isHidden()
    eq.cb_preset.setCurrentIndex(eq.cb_preset.findData("Flat (off)"))   # off again
    assert not eq.chk_on.isChecked() and eq.body.isHidden()


def test_other_eq_panels_dont_fold(qapp):
    p = EqPanel(False, "sounds", "Flat (off)", [0.0] * 7)   # (a sound's own EQ)
    assert not p.body.isHidden()


def _cable_missing(w, monkeypatch):
    monkeypatch.setattr(dm, "status", lambda name=None: "missing")
    monkeypatch.setattr(eng, "virtual_outputs", lambda: [])
    w.cfg.route = "cable"
    w.cfg.main_device = None


def test_the_guide_is_always_in_connect_your_chat_and_only_there(window, monkeypatch):  # noqa: F811
    """Nothing set up yet, or Nobody: Set up your voice apps holds just the guide. Once sounds
    reach a mic its other buttons are back. Never a second guide in the mic card."""
    w = window
    _cable_missing(w, monkeypatch)
    w.routectl._show_route()
    w.statusctl._update_status()
    guides = [b for b in w.setup_page.findChildren(type(w.btn_guide))
              if b.text() == w.btn_guide.text()]
    assert guides == [w.btn_guide] and w.btn_guide.parentWidget() is w.helpcard
    assert not w.helpcard.isHidden() and not w.btn_guide.isHidden()
    assert not w.discord_card.wanted and w.chat_hint.isHidden()
    w.cfg.route = "off"
    w.statusctl._update_status()
    assert not w.helpcard.isHidden() and not w.discord_card.wanted
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(w.engine, "main_stream", _Stream())
    w.cfg.route = "mic"
    w.routectl._show_route()
    w.statusctl._update_status()
    assert not w.btn_guide.isHidden() and w.discord_card.wanted and not w.chat_hint.isHidden()


def test_setup_cards_are_all_open(window):  # noqa: F811
    """Devices, Set up your voice apps and Equalizer and volume are plain cards, always open:
    they fit the screen, so nothing folds away behind a click."""
    w = window
    for card in (w.dev_card, w.helpcard, w.eq_card):
        assert card.heading_title is not None
    assert w.eq.parentWidget() is w.eq_card
    assert w.chk_level.parentWidget() is w.eq_card
    assert w.cb_mon.parentWidget() is w.dev_card
    assert w.cb_mic.parentWidget() is w.how_home.card   # the only place it's picked on the tab


def test_setup_eq_toggle_causes_no_horizontal_layout_shift(window):  # noqa: F811
    """Toggling EQ on unfolds the sliders; when the vertical scrollbar appears or hides,
    the Setup cards and the EQ checkbox itself stay at the exact same x and width."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    w = window
    w.resize(1400, 1000)
    w.show()
    w.tabs.setCurrentWidget(w.setup_page)
    w.eq.chk_on.setChecked(False)
    for _ in range(6):
        QApplication.processEvents()
    before = {
        "how": (w.how_home.mapTo(w, QPoint(0, 0)).x(), w.how_home.width()),
        "dev": (w.dev_card.mapTo(w, QPoint(0, 0)).x(), w.dev_card.width()),
        "eq": (w.eq_card.mapTo(w, QPoint(0, 0)).x(), w.eq_card.width()),
        "chk": (w.eq.chk_on.mapTo(w, QPoint(0, 0)).x(), w.eq.chk_on.width()),
    }
    w.eq.chk_on.setChecked(True)
    for _ in range(6):
        QApplication.processEvents()
    after = {
        "how": (w.how_home.mapTo(w, QPoint(0, 0)).x(), w.how_home.width()),
        "dev": (w.dev_card.mapTo(w, QPoint(0, 0)).x(), w.dev_card.width()),
        "eq": (w.eq_card.mapTo(w, QPoint(0, 0)).x(), w.eq_card.width()),
        "chk": (w.eq.chk_on.mapTo(w, QPoint(0, 0)).x(), w.eq.chk_on.width()),
    }
    assert after == before
    w.eq.chk_on.setChecked(False)
    for _ in range(6):
        QApplication.processEvents()
    back = {
        "how": (w.how_home.mapTo(w, QPoint(0, 0)).x(), w.how_home.width()),
        "dev": (w.dev_card.mapTo(w, QPoint(0, 0)).x(), w.dev_card.width()),
        "eq": (w.eq_card.mapTo(w, QPoint(0, 0)).x(), w.eq_card.width()),
        "chk": (w.eq.chk_on.mapTo(w, QPoint(0, 0)).x(), w.eq.chk_on.width()),
    }
    assert back == before


def test_setup_mic_test_button_visibility_and_playback(window, monkeypatch):  # noqa: F811
    """Your mic's Test button shows when sounds go into a mic and plays the setup guide's
    test tune into the mic (not preview-only)."""
    w = window
    _cable_missing(w, monkeypatch)
    w.routectl._show_route()
    w.statusctl._update_status()
    assert w.btn_mictest.isHidden()

    w.cfg.route = "off"
    w.statusctl._update_status()
    assert w.btn_mictest.isHidden()

    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(w.engine, "main_stream", _Stream())
    w.cfg.route = "mic"
    w.routectl._show_route()
    w.statusctl._update_status()
    assert not w.btn_mictest.isHidden() and not w.mic_fix.isHidden()

    played = []
    monkeypatch.setattr(
        w.engine, "play",
        lambda sid, data, gain, **kw: played.append((sid, data, gain, kw)),
    )
    w.engine.sending = True
    w.btn_mictest.click()
    assert len(played) == 1
    sid, data, gain, kw = played[0]
    assert sid == "__setup__"
    assert gain == 1.0
    assert not kw.get("preview", False)
    assert data.ndim == 2 and data.shape[1] == 2

    # sending off: warns instead of playing silently
    toasts = []
    monkeypatch.setattr(w, "toast", lambda text, kind="info", **kw: toasts.append((text, kind)))
    w.engine.sending = False
    w.btn_mictest.click()
    assert len(played) == 1
    assert toasts and toasts[-1][1] == "warn"
