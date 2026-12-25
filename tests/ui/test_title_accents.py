"""A pop-up's title shows its capitals whole. The app's font draws their accents higher
than the height it gives, so the label's top edge cut them off ("Anderungen")."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QPainter

from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from uicheck import run_with_windows_fonts


def _ink(img: QImage) -> list[int]:
    """The rows of `img` with letters on them (its last pixel is bare background)."""
    grey = img.convertToFormat(QImage.Format.Format_Grayscale8)
    bg = grey.pixelColor(grey.width() - 1, grey.height() - 1).lightness()
    return [y for y in range(grey.height())
            if any(abs(grey.pixelColor(x, y).lightness() - bg) > 40 for x in range(grey.width()))]


def _title_rows(qapp, text: str) -> tuple[list[int], int]:
    """The rows the title's letters are painted on in the card, and how many the same
    letters take with nothing round them to cut them off."""
    frame = ModalFrame(text, mascot="", close=False)
    frame.setFixedSize(300, 120)
    frame.show()
    qapp.processEvents()
    head = frame.heading
    shot = frame.grab().toImage()
    # from under the card's edge (its line isn't a letter) to the title's foot
    top = 4
    at = head.mapTo(frame, QPoint(0, 0))
    rows = [y + top for y in _ink(shot.copy(at.x(), top, 100, at.y() + head.height() + 4 - top))]
    free = QImage(200, 120, QImage.Format.Format_RGB32)
    free.fill(Qt.GlobalColor.white)
    p = QPainter(free)
    p.setFont(head.font())
    p.setPen(Qt.GlobalColor.black)
    p.drawText(QPoint(10, 60), text)
    p.end()
    frame.deleteLater()
    return rows, len(_ink(free))


def test_a_titles_capitals_keep_their_accents(qapp, request):
    if run_with_windows_fonts(request):
        return
    plain, _all = _title_rows(qapp, "A")
    cut = {}
    for letter in "ÄÖÜÅÉİẾẬ":
        rows, whole = _title_rows(qapp, letter)
        if rows[0] >= plain[0] - 1 or len(rows) < whole:
            cut[letter] = (len(rows), whole)
    assert not cut, cut   # letter: (rows painted, rows it has)


def test_only_a_title_with_accents_has_room_added(qapp, request):
    if run_with_windows_fonts(request):
        return
    frame = ModalFrame("Your last changes", mascot="")
    frame.show()
    qapp.processEvents()
    head = frame.heading
    assert head.contentsMargins().top() == 0
    head.setText("Änderungen")   # a guide's next page
    assert head.contentsMargins().top() >= 2
    head.setText("Reset")
    assert head.contentsMargins().top() == 0
    frame.deleteLater()
