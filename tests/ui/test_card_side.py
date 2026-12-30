"""Cards fill their row from the side the app's language is read from (Arabic: the right),
a row that isn't full too, and what's done to a card happens where it's drawn."""
import os
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from engine.capture.appaudio import App
from soundboard.features.apps import appspanel
from soundboard.ui.bun.brand.onionalien import AlienNote
from soundboard.ui.kit.panels.panellayouts import CardGrid
from tests.apps.test_appspanel import tab as app_tab_fixture

NAMES = ["firefox.exe", "msedge.exe", "brave.exe", "chrome.exe", "opera.exe",
         "spotify.exe", "custom.exe"]   # (five browsers, one player, one other)


@pytest.fixture(params=[False, True], ids=["ltr", "rtl"], autouse=True)
def rtl(qapp, request):
    was = qapp.layoutDirection()
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if request.param
                            else Qt.LayoutDirection.LeftToRight)
    yield request.param
    qapp.setLayoutDirection(was)


@pytest.fixture
def tab(qapp, rtl, monkeypatch):
    yield from app_tab_fixture.__wrapped__(qapp, monkeypatch)


def _starts(box, cards, rtl) -> list[int]:
    """How far each card is from the side its row starts on."""
    return [box.width() - 1 - c.geometry().right() if rtl else c.x() for c in cards]


def _check_rows(box, cards, cols, step, rtl):
    assert _starts(box, cards, rtl) == [i % cols * step for i in range(len(cards))]
    for c in cards:   # the click lands on the card drawn there
        hit = box.childAt(c.geometry().center())
        assert hit is c or c.isAncestorOf(hit)


@pytest.mark.parametrize("view", ["grid", "list"])
@pytest.mark.parametrize("width", [440, 700, 1000, 1330, 1700])
def test_apps(tab, qapp, monkeypatch, rtl, view, width):
    apps = [App(i + 1, n) for i, n in enumerate(NAMES)]
    monkeypatch.setattr(appspanel.appaudio, "list_apps", lambda **_: apps)
    tab.resize(width, 900)
    tab.show()
    tab._on_apps(apps)
    tab.set_view(view)
    qapp.processEvents()
    grid = tab.grid
    cols = grid.columns(grid.geometry().width())
    assert (cols == 1) if view == "list" or width == 440 else cols > 1
    step = tab.rows["firefox.exe"].width() + grid._gap
    for names in (NAMES[:5], NAMES[5:6], NAMES[6:]):
        _check_rows(tab.list, [tab.rows[n] for n in names], cols, step, rtl)
    tab.hide()


@pytest.mark.parametrize("width", [440, 1000, 1700])
def test_plain_grid(qapp, rtl, width):
    box = QWidget()
    grid = CardGrid(box, min_w=200, gap=10)
    cards = [QWidget() for _ in range(17)]
    for c in cards:
        c.setMinimumHeight(40)
        grid.addWidget(c)
    box.resize(width, 900)
    box.show()
    qapp.processEvents()
    cols = grid.columns(width)
    assert len(cards) % cols   # the last row isn't full
    _check_rows(box, cards, cols, cards[0].width() + 10, rtl)


class _Drop:
    def __init__(self, source, x):
        self.origin, self.x, self.accepted = source, x, False
        self.mime = QMimeData()
        self.mime.setData(appspanel.APP_DRAG_MIME, b"x")

    def source(self):
        return self.origin

    def mimeData(self):
        return self.mime

    def setDropAction(self, _action):
        pass

    def accept(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False

    def isAccepted(self):
        return self.accepted

    def position(self):
        return QPointF(self.x, 5)


@pytest.mark.parametrize("left", [True, False], ids=["left half", "right half"])
def test_a_dropped_card_lands_on_the_side_it_was_dropped(tab, qapp, monkeypatch, left):
    apps = [App(i + 1, n) for i, n in enumerate(NAMES[:3])]
    monkeypatch.setattr(appspanel.appaudio, "list_apps", lambda **_: apps)
    tab.resize(1700, 900)
    tab.show()
    tab._on_apps(apps)
    qapp.processEvents()
    a, b, c = (tab.rows[n] for n in NAMES[:3])
    for source in (c, a):   # from either side of it
        b.dropEvent(_Drop(source, 5 if left else b.width() - 5))
        qapp.processEvents()
        assert a.y() == b.y() == c.y()
        assert (source.x() < b.x()) == left
        assert abs(source.x() - b.x()) == b.width() + tab.grid._gap   # right beside it
    tab.hide()


def _ink(note) -> tuple[int, int]:
    """The free px left and right of the words in its bubble."""
    from soundboard.ui.kit.appearance import theme
    img = note.grab().toImage()
    pen = theme.QColor(theme.tokens()["accent_link"]).rgb()
    edge = theme.QColor(theme.tokens()["accent"]).rgb()
    assert pen != edge
    him = note.alien_rect()   # (not the onion)
    across = (range(round(him.left())) if note.isRightToLeft()
              else range(round(him.right()) + 1, img.width()))
    rows = range(0, img.height(), 2)
    xs = [x for x in across if any(img.pixel(x, y) == pen for y in rows)]
    box = [x for x in across if any(img.pixel(x, y) == edge for y in rows)]
    assert xs and box, "nothing drawn"
    return xs[0] - box[0], box[-1] - xs[-1]


@pytest.fixture
def real_letters(qapp):
    """A font with Arabic letters (without one they draw nothing)."""
    path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    if not path.is_file():
        pytest.skip("no Segoe UI here")
    font_id = QFontDatabase.addApplicationFont(str(path))
    yield QFont("Segoe UI", 10)
    QFontDatabase.removeApplicationFont(font_id)


@pytest.mark.fonts   # (conftest runs these last)
def test_the_about_note_is_typed_from_its_side(qapp, rtl, real_letters):
    words = "مرحبا بكم جميعا" if rtl else "Hello there all"
    note = AlienNote(words + "\n" + "x" * 40)   # (the long line keeps the bubble wide)
    note.setFont(real_letters)
    note.resize(900, note.heightForWidth(900))
    note.show()
    note._timer.stop()
    spans = []
    for shown in (4, 9, len(words)):
        note.shown = shown
        spans.append(_ink(note))
    near, far = (1, 0) if rtl else (0, 1)
    assert all(s[near] < 60 for s in spans), spans   # it starts at its own side...
    assert spans[0][far] > spans[1][far] > spans[2][far] > 60, spans   # ...and grows away
    note.hide()


def test_the_about_onion_stands_on_its_side(qapp, rtl):
    from soundboard.ui.bun.brand.onionalien import SKIN
    from soundboard.ui.kit.appearance import theme
    note = AlienNote("Hi.")
    note.resize(900, note.heightForWidth(900))
    note.show()
    note.finish()
    img = note.grab().toImage()

    def is_skin(c: QColor) -> bool:
        return all(abs(a - b) < 40 for a, b in zip(c.getRgb()[:3], SKIN.getRgb()[:3]))
    edge = QColor(theme.tokens()["accent"]).rgb()
    spots = [(x, y) for x in range(img.width()) for y in range(img.height())]
    onion = [x for x, y in spots if is_skin(img.pixelColor(x, y))]
    him = note.alien_rect()
    beside = [(x, y) for x, y in spots if img.pixel(x, y) == edge
              and not him.left() <= x <= him.right()]
    if rtl:   # as if seen in a mirror, from here on
        onion = [img.width() - 1 - x for x in onion]
        beside = [(img.width() - 1 - x, y) for x, y in beside]
    assert onion and max(onion) < him.width()   # at the very start of the row
    point = min(x for x, __ in beside)
    assert him.width() <= point <= him.width() + note.GAP + 2   # the bubble right after him
    ys = [y for x, y in beside if x == point]
    assert max(ys) - min(ys) < 12   # its tail's point, not the box, is what's by him
    for x, pokes in ((20, 1), (img.width() - 20, 1)):   # only a click on him counts
        QTest.mouseClick(note, Qt.MouseButton.LeftButton,
                         pos=QPointF(img.width() - 1 - x if rtl else x, 50).toPoint())
        assert note.clicks == pokes
    note.hide()
