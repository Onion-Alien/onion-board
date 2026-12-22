"""ui/kit/layout/layouts.py: reading a layout's widgets leaves no item wrappers behind;
a closed panel's never-placed widgets are deleted with it."""
import gc

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout,
                               QWidget)
from shiboken6 import isValid

from soundboard.ui.kit.layout.layouts import delete_strays, widget_at, widgets_of
from soundboard.ui.kit.panels.panellayouts import Flow


def _item_wrappers() -> int:
    gc.collect()
    return sum(type(o).__name__ == "QWidgetItem" for o in gc.get_objects())


def test_widgets_by_index_skip_spacers_and_nested_layouts(qapp):
    host = QWidget()
    lay = QVBoxLayout(host)
    a, b, inner_lbl = QLabel("a"), QLabel("b"), QLabel("in")
    lay.addWidget(a)
    lay.addStretch(1)
    inner = QHBoxLayout()
    lay.addLayout(inner)
    inner.addWidget(inner_lbl)
    lay.addWidget(b)
    assert widgets_of(lay) == [a, None, None, b]
    assert widgets_of(inner) == [inner_lbl]
    assert widget_at(lay, 3) is b
    assert widget_at(lay, 1) is None
    assert widget_at(lay, 4) is None
    assert widget_at(lay, -1) is None


def test_reading_leaves_no_wrappers(qapp):
    """Each read used to keep one dead wrapper for good (thousands per Voice tab
    visit)."""
    host = QWidget()
    lay = QHBoxLayout(host)
    labels = [QLabel(str(i)) for i in range(10)]
    for lbl in labels:
        lay.addWidget(lbl)
    before = _item_wrappers()
    for _ in range(50):
        for i in range(lay.count()):
            assert widget_at(lay, i) is labels[i]
        assert widgets_of(lay) == labels
    assert _item_wrappers() == before


def test_a_grid_after_moves(qapp):
    host = QWidget()
    grid = QGridLayout(host)
    labels = [QLabel(str(i)) for i in range(12)]
    for i, lbl in enumerate(labels):
        grid.addWidget(lbl, i // 4, i % 4)
    grid.removeWidget(labels[5])
    grid.addWidget(labels[5], 9, 9)
    got = widgets_of(grid)
    assert sorted(map(id, got)) == sorted(map(id, labels))
    assert got[grid.indexOf(labels[5])] is labels[5]


def test_a_layout_on_no_widget_yet(qapp):
    lay = QHBoxLayout()
    lbl = QLabel("x")
    lay.addWidget(lbl)
    assert widget_at(lay, 0) is lbl
    QWidget().setLayout(lay)   # (Qt frees it with its widget)


def test_our_own_layouts_are_read_as_they_are(qapp):
    host = QWidget()
    flow = Flow(host)
    labels = [QLabel(str(i)) for i in range(3)]
    for lbl in labels:
        flow.addWidget(lbl)
    assert widgets_of(flow) == labels
    assert widget_at(flow, 2) is labels[2]


def test_delete_strays_takes_the_never_placed_widgets_and_nothing_else(qapp):
    class Part(QWidget):
        pass
    panel = QWidget()
    part = Part(panel)                       # a panel inside it, holding cards
    placed, stray, head = QLabel("placed"), QLabel("left out"), QLabel("heading")
    QVBoxLayout(part).addWidget(placed)     # put in a layout: gets a parent
    part.cards = {"a": placed, "b": stray}
    part.heads = [head]
    shown = QWidget()                        # a window it points at, on screen
    shown.show()
    dialog = QDialog()                       # a dialog kept for later
    part.links = (shown, dialog)
    assert delete_strays(panel) == 2
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(stray) and not isValid(head)
    assert isValid(placed) and isValid(shown) and isValid(dialog)
    shown.close()
