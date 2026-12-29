"""In a right-to-left app (Arabic) words sit on the right, beside their icon, whichever
letters they're in: Qt puts a label's words on the side their own letters are read from. A
name somebody typed is still read its own way."""
import os
from collections import Counter
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit
from test_mainwindow import window  # noqa: F401

from soundboard.ui.kit import wheelguard
from soundboard.ui.kit.layout import labelside

NEAR = 8   # px (stand-in letters, with no real fonts, have more room around them)
NAMES = {"latin": "Boo (loud)!", "arabic": "ضحك (عالٍ)!"}


@pytest.fixture(params=[False, True], ids=["ltr", "rtl"], autouse=True)
def rtl(qapp, request, monkeypatch):
    was = qapp.layoutDirection()
    monkeypatch.setattr(wheelguard.AppStyle, "hooks", [*wheelguard.AppStyle.hooks])
    if request.param:
        labelside.right_to_left(qapp)   # (as the app starts)
    else:
        qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    yield request.param
    qapp.setLayoutDirection(was)


def _ink(w, room: QRect | None = None):
    """Where `w` has words, in px from its left, and a picture of just them."""
    img = w.grab(room or w.rect()).toImage()
    px = {(x, y): img.pixel(x, y) for x in range(img.width()) for y in range(img.height())}
    back = Counter(px.values()).most_common(1)[0][0]   # (words can reach the corners)
    at = [xy for xy, colour in px.items() if colour != back]
    assert at, "nothing drawn"
    xs, ys = [x for x, _y in at], [y for _x, y in at]
    box = QRect(min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)
    return box.left(), box.right(), img.copy(box)


def _room_before(w, rtl) -> tuple[int, int]:
    """The free px before its words, where reading starts, and after them."""
    left, right, _img = _ink(w)
    end = w.width() - 1 - right
    return (end, left) if rtl else (left, end)


def _shown(w):
    w.setStyleSheet("background: white; color: black")
    w.resize(400, 40)
    w.show()
    return w


@pytest.mark.parametrize("name", [NAMES["latin"], "<b>Twitch</b>"])
def test_a_label(qapp, rtl, name):
    for kind in (Qt.AlignmentFlag.AlignVCenter, Qt.AlignmentFlag.AlignLeft):
        lab = _shown(QLabel(name, alignment=kind))
        before, after = _room_before(lab, rtl)
        assert before < NEAR and after > 200
        lab.close()
    lab = _shown(QLabel(name, alignment=Qt.AlignmentFlag.AlignRight))   # (a number at the end)
    before, after = _room_before(lab, rtl)
    assert before > 200 and after < NEAR
    lab.close()
    lab = _shown(QLabel(name, alignment=Qt.AlignmentFlag.AlignCenter))
    before, after = _room_before(lab, rtl)
    assert abs(before - after) < NEAR
    lab.close()


def test_a_settings_title(window, rtl):  # noqa: F811
    window.resize(1000, 700)
    window.show()
    dlg = window.setctl.open_settings("privacy")
    title = next(x for x in dlg.tabs.currentWidget().findChildren(QLabel) if x.text() == "Twitch")
    before, after = _room_before(title, rtl)
    assert before < NEAR and after > 50


def test_an_overlays_pieces(qapp, rtl):
    from soundboard.features.sounds.overlays.overlaypieces import Piece, Pieces
    pieces = Pieces()
    pieces.resize(278, 700)
    pieces.show()
    rows = pieces.findChildren(Piece)
    assert rows
    for row in rows:
        words = QRect(30, 0, row.width() - 60, row.height())   # (not its icon or its plus)
        left, right, _img = _ink(row, words)
        assert (words.width() - 1 - right if rtl else left) < 8
    pieces.close()


@pytest.mark.parametrize("name", ["Yes", *NAMES.values()], ids=["yes", *NAMES])
def test_an_answers_tile(qapp, rtl, name):
    from soundboard.ui.kit.controls.choicetile import PAD, ChoiceTile
    tile = ChoiceTile(name, "folder", 400, 50, stacked=False)
    tile.show()
    side = PAD + 22 + 8   # its icon's
    left, right, _img = _ink(tile, QRect(side, 12, 400 - 2 * side, 26))
    assert (400 - 2 * side - 1 - right if rtl else left) < 10
    tile.close()


@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
def test_a_name_that_ends_in_dots(qapp, rtl, name):
    from soundboard.ui.kit.controls.clamplabel import ClampLabel
    lab = _shown(ClampLabel(name, lines=1))
    lab.resize(400, lab.height())
    before, after = _room_before(lab, rtl)
    assert before < NEAR and after > 200
    lab.close()


def test_what_a_store_sound_is(qapp, rtl):
    from test_store import _sound

    from soundboard.features.store.storeinfo import InfoLabel
    from soundboard.features.sounds.youtube.ytlabels import StatsLabel
    from soundboard.online.services import store
    from soundboard.online.youtube import ytdl
    info = _shown(InfoLabel(store.parse({"sounds": [_sound(1)]})[0][0], "Shared"))
    before, after = _room_before(info, rtl)
    assert before < NEAR and after > 200
    info.close()
    stats = StatsLabel()
    stats.set_stats(ytdl.Result(id="x", title="t", channel="c", seconds=3.0, views=1500))
    stats.fit(300)
    stats.setStyleSheet("background: white; color: black")
    stats.show()
    stats.resize(400, 40)
    before, after = _room_before(stats, rtl)
    assert before < NEAR and after > 200
    stats.close()


@pytest.fixture
def real_letters(qapp):
    """A font with both kinds of letters."""
    path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    if not path.is_file():
        pytest.skip("no Segoe UI on this PC")
    font_id = QFontDatabase.addApplicationFont(str(path))
    yield QFont("Segoe UI", 10)
    QFontDatabase.removeApplicationFont(font_id)


@pytest.mark.fonts   # (conftest runs these last)
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
def test_a_typed_name_reads_its_own_way(qapp, rtl, real_letters, name):
    """The same picture of its words in both, only the side differs."""
    from soundboard.ui.kit.controls.clamplabel import ClampLabel
    for lab in (QLabel(name), ClampLabel(name, lines=1, bold=False)):
        lab.setFont(real_letters)
        _shown(lab)
        plain = QLabel()   # (Qt's own, on neither side)
        plain.setTextFormat(Qt.TextFormat.PlainText)
        plain.setAlignment(Qt.AlignmentFlag.AlignCenter)
        plain.setText(name)
        plain.setFont(real_letters)
        _shown(plain)
        assert _ink(lab)[2].width() == pytest.approx(_ink(plain)[2].width(), abs=1)
        a, b = (x.convertToFormat(x.Format.Format_Grayscale8) for x in
                (_ink(lab)[2], _ink(plain)[2]))
        ends = [[sum(i.pixelColor(x, y).lightness() for y in range(i.height()))
                 for x in (*range(4), *range(i.width() - 4, i.width()))] for i in (a, b)]
        assert max(abs(p - q) for p, q in zip(*ends)) < 600
        lab.close()
        plain.close()


def _box(kind, text=""):
    """A text box with `text` in it and nothing else to see."""
    box = _shown(kind(text))
    box.setStyleSheet("background: white; color: black; border: none; padding: 0")
    return box


@pytest.mark.parametrize("name", [*NAMES.values(), "123"], ids=[*NAMES, "digits"])
@pytest.mark.parametrize("kind", [QLineEdit, QPlainTextEdit])
def test_a_text_box(qapp, rtl, kind, name):
    if not rtl and name == NAMES["arabic"]:
        pytest.skip("Qt's own side in an English app")
    box = _box(kind, name)
    before, after = _room_before(box, rtl)
    assert before < 2 * NEAR and after > 200
    box.close()


def test_an_empty_boxs_cursor_is_by_its_hint(qapp, rtl):
    box = _box(QLineEdit)
    box.setPlaceholderText("Name")
    before, _after = _room_before(box, rtl)
    at = box.cursorRect().center().x()
    assert before < NEAR and (box.width() - at if rtl else at) < 2 * NEAR
    box.close()


def test_a_box_that_picked_its_side_keeps_it(qapp, rtl):
    box = QLineEdit("1:30")
    box.setAlignment(Qt.AlignmentFlag.AlignCenter)
    _shown(box)
    assert box.alignment() == Qt.AlignmentFlag.AlignCenter
    box.close()
    log = QPlainTextEdit("GET example.com")
    log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    _shown(log)
    assert not log.document().defaultTextOption().alignment() & Qt.AlignmentFlag.AlignRight
    log.close()


@pytest.mark.fonts
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
def test_typing_and_selecting_go_the_way_the_letters_read(qapp, rtl, real_letters, name):
    box = _box(QLineEdit)
    box.setFont(real_letters)
    if name.isascii():
        QTest.keyClicks(box, name)
    else:
        for letter in name:
            box.insert(letter)
    assert box.text() == name and box.cursorPosition() == len(name)
    end = box.cursorRect().center()
    QTest.keyClick(box, Qt.Key.Key_Home)
    start = box.cursorRect().center()
    assert (start.x() < end.x()) == name.isascii()
    word = name.index(" ")   # the first word, by dragging over it from where it starts
    box.setCursorPosition(word)
    to = box.cursorRect().center()
    assert box.cursorPositionAt(to) == word
    inside = QPoint(1 if name.isascii() else -1, 0)
    QTest.mousePress(box, Qt.MouseButton.LeftButton, pos=start + inside)
    QTest.mouseMove(box, to)
    QTest.mouseRelease(box, Qt.MouseButton.LeftButton, pos=to)
    assert box.selectedText() == name[:word]
    QTest.keyClick(box, Qt.Key.Key_Delete)
    assert box.text() == name[word:]
    box.close()
