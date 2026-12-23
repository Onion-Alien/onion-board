"""The word over the shut sidebar's mic switch: whole in every language and state, and
the switch stays put when it flips."""
import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage
from PySide6.QtWidgets import QApplication, QLabel

from test_mainwindow import window  # noqa: F401

from soundboard import i18n
from soundboard.ui.kit.appearance import theme


@pytest.fixture
def english_after():
    yield
    i18n.set_language("en")


def _cut(label):
    """Whether any of `label`'s ink falls outside it: drawn again in a box `more` px
    bigger on every side, is there ink out there?"""
    more = 20
    copy = QLabel(label.text())
    copy.setAlignment(label.alignment())
    copy.setFont(label.font())
    copy.setStyleSheet("color:#000;background:#fff;padding:0;border:0;"
                       f"font-size:{label.font().pointSizeF()}pt;")
    copy.setWordWrap(label.wordWrap())
    if label.wordWrap():   # (it breaks at the label's own width; the words still stick out)
        copy.setWordWrap(False)
        copy.setText(max(label.text().split(), key=label.fontMetrics().horizontalAdvance))
        lines = label.heightForWidth(label.width())
        if lines > label.height():
            return True
    copy.setFixedSize(label.width() + 2 * more, label.height() + 2 * more)
    img = copy.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
    k = img.width() / copy.width()   # (a scaled screen's picture is bigger)
    inside = QRectF(more * k, more * k, label.width() * k, label.height() * k)
    return any(QColor(img.pixel(x, y)).lightness() < 160
               and not inside.contains(QPointF(x + 0.5, y + 0.5))
               for y in range(img.height()) for x in range(img.width()))


@pytest.mark.parametrize("theme_name", ["Dark", "Light"])
def test_the_word_is_whole_and_the_switch_stays_put(window, qapp, theme_name,  # noqa: F811
                                                    english_after):
    theme.apply(qapp, theme_name)
    window.resize(440, 700)
    window.show()
    rail, out = window.rail, window.rail.output
    rail.set_open(False)
    width, wrong = rail.width(), []
    for code in i18n.codes():
        i18n.set_language(code)
        spots, shown = set(), set()
        for on, voice in ((True, False), (False, False), (False, True)):
            out.power.setProperty("voiceonly", voice)
            out.power.blockSignals(True)   # (the words only, not the engine)
            out.power.setChecked(on)
            out.power.blockSignals(False)
            out.refresh()
            for _ in range(3):   # (another language's line can be higher: settle first)
                QApplication.processEvents()
            cap = out.caption
            if _cut(cap):
                wrong.append((code, cap.text(), "cut"))
            spots.add((out.switch.mapTo(rail, QPoint()).y(), out.height(), rail.width()))
            shown.add(bool(cap.text()))
        if len(spots) > 1:
            wrong.append((code, "moves", sorted(spots)))
        if len(shown) > 1:
            wrong.append((code, "a word in only some states"))
    assert not wrong
    assert rail.width() == width


def test_the_shut_word_is_the_longest_that_fits(qapp):
    """(Widths from the font itself: CI has none, and draws wide boxes.)"""
    from soundboard.ui.rail.onaircard import _ShutWord
    theme.apply(qapp, "Dark")
    word = _ShutWord(34)
    word.ensurePolished()
    big, small = QFont(word.font()), QFont(word.font())
    small.setPointSizeF(big.pointSizeF() * word.MIN_SCALE)
    long = "iiiiiiii"
    word.setFixedWidth(max(QFontMetrics(small).horizontalAdvance(long),
                           QFontMetrics(small).boundingRect(long).width()))
    assert QFontMetrics(big).horizontalAdvance(long) > word.width()
    word.set_words((("i",), (long, "ii")), 1)   # a shorter word before smaller letters
    assert word.text() == "ii" and not word.styleSheet()
    word.set_words(((long,), ("i",)), 0)   # no shorter one: smaller letters
    assert word.text() == long and word.styleSheet()
    size, high = word.styleSheet(), word.height()
    word.set_words(((long,), ("i",)), 1)
    assert word.text() == "i"   # the same size and height in both states
    assert (word.styleSheet(), word.height()) == (size, high)
    word.set_words((("i",), (long * 3,)), 0)   # hopeless: no word in either
    assert word.text() == ""
