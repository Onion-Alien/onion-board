"""Dialogs grow to fit their wrapped text (ui/kit/layout/fit.py) instead of clipping it."""
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QVBoxLayout)

from conftest import process_events
from soundboard.ui.kit.layout import fit
from test_setupwizard import devices, shown_window, wizard  # noqa: F401  (fixtures)


def clipped(label: QLabel) -> bool:
    return label.height() < label.heightForWidth(label.width())


def long_dialog(watch: bool) -> tuple[QDialog, QLabel]:
    d = QDialog()
    v = QVBoxLayout(d)
    lbl = QLabel("Some words that wrap onto many lines. " * 40)
    lbl.setWordWrap(True)
    v.addWidget(lbl)
    v.addWidget(QPushButton("OK"))
    if watch:
        fit.watch(d)
    d.resize(300, 120)
    return d, lbl


def test_a_watched_dialog_grows_to_fit_its_text(qapp):
    d, lbl = long_dialog(watch=True)
    d.show()
    assert process_events(qapp, lambda: not clipped(lbl), 3)
    assert d.width() >= 300 and d.height() > 120
    d.close()


def test_text_set_later_grows_it_too(qapp):
    d, lbl = long_dialog(watch=True)
    lbl.setText("short")
    d.show()
    process_events(qapp, lambda: False, 0.2)
    h = d.height()
    lbl.setText("Now a much longer text that needs room. " * 40)
    assert process_events(qapp, lambda: not clipped(lbl) and d.height() > h, 3)
    d.close()


def test_never_taller_than_the_screen(qapp):
    d, lbl = long_dialog(watch=True)
    lbl.setText("x " * 20000)
    d.show()
    process_events(qapp, lambda: False, 0.3)
    avail = d.screen().availableGeometry()
    assert d.frameGeometry().height() <= avail.height()
    assert d.width() > 300                       # widened instead
    d.close()


def test_what_no_width_can_fit_scrolls_and_its_buttons_stay_on_the_screen(qapp):
    """Rows no width makes shorter, on a small screen or a big display scale: the window
    couldn't get shorter than them, so its bottom row sat under the task bar."""
    d = QDialog()
    v = QVBoxLayout(d)
    room = QApplication.primaryScreen().availableGeometry().height()
    rows = [QPushButton(f"Row {i}") for i in range(room // 40)]
    for row in rows:
        row.setFixedHeight(60)
        v.addWidget(row)
    done = QPushButton("Done")
    buttons = QHBoxLayout()
    buttons.addWidget(done)
    v.addLayout(buttons)
    fit.watch(d)
    d.show()
    avail = d.screen().availableGeometry()
    assert process_events(qapp, lambda: avail.contains(d.frameGeometry()), 3)
    assert avail.contains(done.mapToGlobal(done.rect().bottomRight()))
    area = d.findChild(QScrollArea)
    assert area.verticalScrollBar().maximum() > 0
    assert done.parent() is d and rows[0].window() is d
    area.ensureWidgetVisible(rows[-1])
    assert process_events(qapp, lambda: rows[-1].visibleRegion().boundingRect().height() == 60, 3)
    d.close()


def test_setup_wizard_last_page_text_is_not_squashed(qapp, wizard):  # noqa: F811
    w, wiz = wizard
    w.cfg.main_device = "CABLE Input (VB-Audio Virtual Cable)"
    _last_page_fits(qapp, wiz)


def test_setup_wizard_last_page_fits_straight_into_the_mic(qapp, wizard, monkeypatch):  # noqa: F811
    from engine.mic import directmic
    w, wiz = wizard
    w.cfg.route = "mic"
    monkeypatch.setattr(directmic, "status", lambda name=None: "ready")
    w.cfg.mic_device = "Microphone (A Very Long Gaming Headset Name With A Model Number)"
    _last_page_fits(qapp, wiz)


def _last_page_fits(qapp, wiz):
    wiz.resize(wiz.minimumSize())
    wiz.show()
    wiz.go(wiz.discord_index)
    assert process_events(qapp, lambda: not clipped(wiz.discord_text), 3)
    assert wiz.height() >= fit.needed_height(wiz, wiz.width())


def test_a_watched_dialog_cant_be_dragged_bigger_but_code_can_resize_it(qapp):
    import sys

    from PySide6.QtCore import Qt
    d, _lbl = long_dialog(watch=True)
    if sys.platform == "win32":   # dragged tall, a guide was mostly an empty gap
        assert d.windowFlags() & Qt.WindowType.MSWindowsFixedSizeDialogHint
    d.resize(420, 500)
    assert (d.width(), d.height()) == (420, 500)


def test_every_dialog_window_is_watched():
    """Each QDialog subclass that's a window calls fit.watch (pop-up cards are
    frameless, and Settings is a page in the main window)."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent.parent / "soundboard"
    exempt = {"SettingsDialog"}
    missing = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ClassDef) and any(
                    getattr(b, "id", None) == "QDialog" for b in node.bases)):
                continue
            src = ast.get_source_segment(path.read_text(encoding="utf-8"), node) or ""
            if node.name in exempt or "fit.watch(" in src or "WindowType.Popup" in src:
                continue
            missing.append(f"{path.name}:{node.name}")
    assert not missing, missing
