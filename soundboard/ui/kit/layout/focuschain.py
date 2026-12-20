"""Steps along Qt's focus chain (Tab's order) without breaking PySide's bookkeeping.

PySide makes the widget that QWidget.nextInFocusChain() / previousInFocusChain()
returns a child of the one it was asked on, in its own records (not in Qt). Walking the
chain to the end of a tab's page handed back the main window, so the window became the
"child" of that page's last button. When that button went (an add-on removed, its tab
rebuilt), PySide marked the Python side of everything under the window as deleted while
Qt still had it: the Sounds toolbar's spacer, used on the next tab switch, raised
"Internal C++ object already deleted".

So every step goes through here: once Qt's answer is in hand, its record is put back to
its real Qt parent. QObject.setParent with the parent it already has changes nothing in
Qt (it returns at once), and PySide's record follows it."""
from __future__ import annotations

import weakref

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget


def _owned_by_qt_parent(w: QWidget | None) -> QWidget | None:
    if w is not None:
        parent = w.parent()
        QObject.setParent(w, parent)   # same parent: a no-op in Qt, fixes PySide's record
        # ...and that parent's Python side has to live as long as w's: a scroll bar's
        # parent is Qt's private container, whose wrapper PySide makes just for this
        # call. When it went, PySide marked the scroll bar deleted ("Internal C++
        # object (QScrollBar) already deleted" on the next step, at start-up).
        w._qt_parent_ref = parent  # pyright: ignore[reportAttributeAccessIssue]
    return w


def next_in_focus(w: QWidget) -> QWidget | None:
    """`w.nextInFocusChain()`, leaving no false parent behind."""
    return _owned_by_qt_parent(w.nextInFocusChain())


def previous_in_focus(w: QWidget) -> QWidget | None:
    """`w.previousInFocusChain()`, leaving no false parent behind."""
    return _owned_by_qt_parent(w.previousInFocusChain())


def release_on_delete(page: QWidget):
    """A window can retain a dead child wrapper (e.g. Radio's search clear button).
    Once Qt destroys it, its focus-chain keepalive must no longer pin the whole page.
    Keep the parent until then, including while deleteLater is still pending."""
    for child in page.findChildren(QWidget):
        if "_qt_parent_ref" in vars(child):
            child.destroyed.connect(lambda _obj=None, ref=weakref.ref(child): _forget(ref))


def _forget(ref):
    child = ref()
    if child is not None:
        vars(child).pop("_qt_parent_ref", None)
