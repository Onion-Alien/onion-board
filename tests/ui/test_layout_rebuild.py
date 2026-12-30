"""Lists rebuilt in place (empty the layout, fill it again) free every item they take out:
a raw takeAt() handed back a Qt item nobody freed, one per row per rebuild."""
import gc

import shiboken6
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from soundboard.ui.kit.layout.layouts import take_out, widgets_of
from soundboard.ui.kit.panels.panellayouts import Flow

ROWS, ROUNDS = 20, 50


def _wrappers(name: str = "QWidgetItem") -> int:
    gc.collect()
    return sum(type(o).__name__ == name for o in gc.get_objects())


def _items(lay) -> list:
    return [lay.itemAt(i) for i in range(lay.count())]


def _fill(lay):
    for i in range(ROWS):
        lay.addWidget(QLabel(f"row {i}"))
    if isinstance(lay, QVBoxLayout):
        lay.addStretch(1)


def _rebuild(lay):
    """The pattern the app's lists use now."""
    gone = widgets_of(lay)
    while lay.count():
        take_out(lay)
    for w in gone:
        if w is not None:
            w.hide()
            w.deleteLater()
    _fill(lay)


def _settle():
    QApplication.sendPostedEvents(None, 0)   # the deleteLater()s
    QApplication.processEvents()


def test_rebuilding_a_list_leaves_no_items(qapp):
    for make in (QVBoxLayout, Flow):
        host = QWidget()
        lay = make(host)
        _fill(lay)
        _settle()
        before = _wrappers()
        for _ in range(ROUNDS):
            _rebuild(lay)
            _settle()
        assert _wrappers() - before <= 1, make.__name__
        # every item taken out is freed on the Qt side too, the stretch as well
        old = _items(lay)
        _rebuild(lay)
        _settle()
        assert old and not any(shiboken6.isValid(it) for it in old), make.__name__
        assert lay.count() == ROWS + (1 if make is QVBoxLayout else 0)
        host.deleteLater()
        _settle()


def test_up_next_refilled_fifty_times_frees_its_rows(qapp):
    from soundboard.ui.player.upnext import UpNextPopup, Waiting

    parent = QWidget()
    pop = UpNextPopup(parent, on_clear=lambda: None)
    # other sounds each time (one still waiting keeps its row)
    lists = [[Waiting(f"{name} {i}", lambda: None, lambda: None, lambda: None,
                      lambda to: None) for i in range(ROWS)] for name in ("sound", "song")]
    pop.show_items(lists[0])
    _settle()
    before = _wrappers()
    for n in range(ROUNDS):
        pop.show_items(lists[1 - n % 2])
        _settle()
    assert _wrappers() - before <= 1
    old = _items(pop.rows.v)[:ROWS]   # (the stretch under them stays)
    pop.show_items(lists[1 - ROUNDS % 2])
    _settle()
    assert old and not any(shiboken6.isValid(it) for it in old)
    parent.deleteLater()
    _settle()
