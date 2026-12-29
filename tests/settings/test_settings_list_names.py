"""Settings' page list: a page's name, or the Show advanced row, too long for one line goes
on in a second. They ended in "…" (Russian, French, Greek, German)."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextLayout
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem

from soundboard import i18n
from soundboard.features.settings.settings import SettingsDialog

from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


def pump():
    for _ in range(5):
        QApplication.processEvents()


@pytest.fixture
def settings(window, qapp):  # noqa: F811
    def make(lang: str) -> SettingsDialog:
        i18n.set_language(lang)
        qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
                                else Qt.LayoutDirection.LeftToRight)
        d = SettingsDialog(window, "audio", lazy=True, count=False)
        d.resize(930, 900)
        d.show()
        pump()
        return d
    yield make
    i18n.set_language(i18n.ENGLISH)
    qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def line_height(text: str, font) -> float:
    """What a line of `text` takes (Thai and Japanese: more than the theme's font does)."""
    layout = QTextLayout(text, font)
    layout.beginLayout()
    line = layout.createLine()
    layout.endLayout()
    return line.height()


def cut_names(d: SettingsDialog) -> list[str]:
    """The names with less room than they need, across or down, as the style writes them."""
    names, out = d.categories, []
    for i in range(names.count()):
        if names.item(i).isHidden():
            continue
        index = names.model().index(i, 0)
        row = names.itemDelegateForIndex(index)
        opt = QStyleOptionViewItem()
        names.initViewItemOption(opt)
        opt.rect = names.visualRect(index).adjusted(0, getattr(row, "GAP", 0),
                                                    -row.SCROLL_GAP, 0)
        row.initStyleOption(opt, index)
        style = names.style()
        edge = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, opt, names) + 1
        room = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, names)
        lines = opt.text.split("\u2028")
        if (max(map(opt.fontMetrics.horizontalAdvance, lines)) > room.width() - 2 * edge
                or sum(line_height(t, opt.font) for t in lines) > room.height()):
            out.append(opt.text)
    return out


@pytest.mark.parametrize("lang", ["ru", "fr", "de", "el", "ro", "ar", "th", "ja"])
def test_every_name_shows_whole(settings, lang):
    d = settings(lang)
    for advanced in (False, True):
        d._set_advanced(advanced)
        pump()
        assert cut_names(d) == []
    d.resize(560, 900)     # icons only, and back
    pump()
    d.resize(700, 900)
    pump()
    assert cut_names(d) == []


def test_a_name_that_fits_keeps_its_row(settings):
    d = settings("en")
    d._set_advanced(True)
    pump()
    row = d.categories.visualItemRect(d.categories.item(0))
    assert row.height() == 38


def test_the_advanced_row_says_its_words_and_no_arrow(settings):
    """The arrow was a letter most fonts haven't got, and pointed away from the words'
    side in Arabic: it's drawn now."""
    d = settings("en")
    item = d.categories.item(d._adv_row)
    d._set_advanced(False)
    assert item.text() == "Show advanced" and not d._adv_delegate.open
    d._set_advanced(True)
    assert item.text() == "Hide advanced" and d._adv_delegate.open
