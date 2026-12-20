"""Settings > About fits a 440 px window in every language: a long translation of a
button ("Star Onion Board on GitHub" in German, French, Hungarian...) goes onto two
lines instead of pushing the cards under the scroll bar."""
import pytest
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QPushButton
from test_mainwindow import window  # noqa: F401

from soundboard import i18n
from soundboard.ui.kit.controls.wrapbutton import WrapButton, two_lines


def _about(w, width):
    w.show()
    w.resize(width, 700)
    dlg = w.setctl.open_settings("about")
    QApplication.processEvents()
    page = dlg.star_btn
    while page.parentWidget().objectName() != "qt_scrollarea_viewport":
        page = page.parentWidget()
    return dlg, page, page.parentWidget()


@pytest.fixture
def german(qapp):
    i18n.set_language("de")
    yield
    i18n.set_language("en")


def test_german_about_page_fits_at_440(german, window):  # noqa: F811
    dlg, page, viewport = _about(window, 440)
    star = dlg.star_btn
    # on one line it was 28 px wider than the room: on two it fits its card's row
    # (measured against the row, not in pixels: CI's fallback font is much wider)
    assert star.minimumSizeHint().width() <= star.parentWidget().contentsRect().width()
    assert "\n" in QPushButton.text(star)
    assert star.text() == "Onion Board auf GitHub einen Stern geben"
    assert star.geometry().right() < star.parentWidget().contentsRect().right() + 1
    assert star.height() >= star.minimumSizeHint().height()   # both lines show
    _about(window, 1200)
    assert "\n" not in QPushButton.text(star)                 # room again: one line


def test_about_buttons_fit_at_440_in_every_language(window):  # noqa: F811
    dlg, page, viewport = _about(window, 440)
    buttons = [b for b in page.findChildren(WrapButton) if b.isVisibleTo(page)]
    assert dlg.star_btn in buttons and dlg.feedback_btn in buttons
    if not QFontDatabase.families():
        # CI's offscreen Qt has no fonts at all: its stand-in letters are far wider than
        # any real font's, so these widths only mean something with real fonts loaded
        pytest.skip("no real fonts to measure with")
    for code in i18n.codes():
        for b in buttons:
            room = b.parentWidget().contentsRect().width()
            said = i18n.in_language(code, lambda b=b: i18n._(b.text()))
            probe = WrapButton(said, b.parentWidget())
            probe.setIcon(b.icon())
            probe.setIconSize(b.iconSize())
            assert probe.minimumSizeHint().width() <= room, (code, said, room)
            probe.deleteLater()


@pytest.mark.parametrize("text, lines", [
    ("Onion Board auf GitHub einen Stern geben", "Onion Board auf GitHub\neinen Stern geben"),
    ("Website", "Website"),
    ("给项目加星", "给项\n目加星"),
])
def test_two_lines_splits_evenly(text, lines):
    assert two_lines(text) == lines


def test_wrapbutton_caches_size_hints_and_invalidates_on_change(qapp, monkeypatch):
    """Repeated sizeHint / minimumSizeHint / heightForWidth queries during resize reuse
    cached metrics instead of re-measuring font and style on every layout pass."""
    btn = WrapButton("Onion Board auf GitHub einen Stern geben")
    calls = []
    real_init = btn.initStyleOption

    def counted(opt):
        calls.append(1)
        return real_init(opt)

    monkeypatch.setattr(btn, "initStyleOption", counted)
    btn._hints.clear()
    s1 = btn.sizeHint()
    m1 = btn.minimumSizeHint()
    h1 = btn.heightForWidth(40)
    assert len(calls) == 2   # one-line and two-line measured once each
    for _ in range(10):
        assert btn.sizeHint() == s1
        assert btn.minimumSizeHint() == m1
        assert btn.heightForWidth(40) == h1
        assert btn.heightForWidth(s1.width() + 20) == s1.height()
    assert len(calls) == 2
    f = btn.font()
    f.setPointSize(f.pointSize() + 4)
    btn.setFont(f)
    s2 = btn.sizeHint()
    assert len(calls) == 3
    assert s2.width() > s1.width()
    btn.deleteLater()

