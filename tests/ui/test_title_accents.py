"""A title shows its capitals whole. The app's font draws their accents higher
than the height it gives, so the label's top edge cut them off ("Anderungen")."""
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage, QPainter, QTransform
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from uicheck import run_with_windows_fonts


def _ink(img: QImage) -> list[int]:
    """The rows of `img` with letters on them (its last pixel is bare background)."""
    grey = img.convertToFormat(QImage.Format.Format_Grayscale8)
    bg = grey.pixelColor(grey.width() - 1, grey.height() - 1).lightness()
    return [y for y in range(grey.height())
            if any(abs(grey.pixelColor(x, y).lightness() - bg) > 40 for x in range(grey.width()))]


def _whole(label: QLabel, text: str) -> int:
    """How many rows `text` takes in the label's font with nothing to cut it off."""
    free = QImage(200, 120, QImage.Format.Format_RGB32)
    free.fill(Qt.GlobalColor.white)
    p = QPainter(free)
    p.setFont(label.font())
    p.setPen(Qt.GlobalColor.black)
    p.drawText(QPoint(10, 60), text)
    p.end()
    return len(_ink(free))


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
    whole = _whole(head, text)
    frame.deleteLater()
    return rows, whole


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


def _packs():
    from soundboard.features.sounds.imports.packsdialog import PacksDialog
    dlg = PacksDialog(lambda path: None, fetch_list=False)
    return dlg, dlg.findChild(QLabel, "bigtitle")


def _guide():
    from soundboard.features.setup.wizard.wizardkit import TITLE_CSS, _label
    page = QWidget()
    title = _label("A", TITLE_CSS)
    QVBoxLayout(page).addWidget(title)
    return page, title


def _guide_status():
    from soundboard.features.setup.wizard.wizardparts import StatusCard
    card = StatusCard(QLabel("words"))
    card.title.show()
    return card, card.title


def _more_tabs():
    from soundboard.ui.window.tabs.moretabs import TabCard
    card = TabCard("sounds", "A")
    return card, card.findChild(QLabel, "tabcardtitle")


def _presets():
    from soundboard.features.autoplay.presettiles import PresetTile
    tile = PresetTile("order", "shuffle", "A", "words")
    return tile, tile.findChild(QLabel, "tabcardtitle")


def _oops():
    from soundboard.ui.kit.dialogs.oops import OopsPanel
    panel = OopsPanel()
    panel.show_problem("A", "words")
    return panel, panel.title


@pytest.mark.parametrize("make", [_packs, _guide, _guide_status, _more_tabs, _presets, _oops])
def test_the_other_titles_keep_them_too(qapp, app_dir, request, make):
    if run_with_windows_fonts(request):
        return
    from soundboard.ui.kit.appearance import theme
    theme.apply(qapp, "Dark")
    root, title = make()
    root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    root.show()
    cut = {}
    for letter in "ÄÉẾ":
        title.setText(letter)
        qapp.processEvents()
        area = QRect(title.mapTo(root, QPoint(0, 0)), title.size())
        rows, whole = len(_ink(root.grab(area).toImage())), _whole(title, letter)
        if rows < whole - 1:   # (an accent's faint edge can be under the count's limit)
            cut[letter] = (rows, whole)
    title.setText("Hidden sounds")
    assert title.contentsMargins().top() == 0 and title.text() == "Hidden sounds"
    root.close()
    root.deleteLater()
    assert not cut, cut


def test_a_centred_guide_title_stays_centred(qapp, request):
    if run_with_windows_fonts(request):
        return
    page, title = _guide()
    title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    page.setFixedWidth(300)
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    page.show()
    left = {}
    for text in ("U", "Ú"):
        title.setText(text)
        qapp.processEvents()
        img = page.grab(QRect(title.pos(), title.size())).toImage()
        turned = img.transformed(QTransform().rotate(90))   # (columns as rows)
        left[text] = _ink(turned)[0]
    page.close()
    page.deleteLater()
    assert abs(left["U"] - left["Ú"]) <= 1, left
