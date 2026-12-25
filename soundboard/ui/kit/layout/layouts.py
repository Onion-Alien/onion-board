"""Layout helpers: take an item out of a layout, or read its widgets, without leaving
Qt items or PySide wrappers behind; and the widgets a closed panel made but never put
anywhere (delete_strays), or all those in a window (all_in)."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QDialog, QMainWindow, QWidget
from shiboken6 import delete as qt_delete
from shiboken6 import invalidate as qt_invalidate


def take_out(layout, i: int = 0) -> None:
    """Take item `i` out of `layout` and free it; its widget stays alive.

    Qt's takeAt() hands the item to the caller, and from Python nobody ever frees it.
    A widget remembers the first item made for it, so after it's added back to a
    layout (columns re-stacked, a grid reflowed) its size changes kept going to the
    old, orphaned item: the new one kept a stale height for that width, and a card
    whose text grew was squeezed (its buttons drawn over the text) until the
    width changed."""
    item = layout.takeAt(i)
    if item is not None:
        qt_delete(item)


def all_in(top: QWidget) -> list[QWidget]:
    """Every widget inside `top`, asked for one level at a time.

    Use it for a window that stays open, not ``top.findChildren(QWidget)``: PySide
    makes everything that call returns a child of `top` itself, so Qt's own parts of a
    closed dialog or panel (a table's headers, scroll bars) were held, dead, until the
    window went. Asked for by its real parent, a part goes when that goes."""
    out: list[QWidget] = []
    todo = [top]
    while todo:
        kids = todo.pop().findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        out += kids
        todo += kids
    return out


def widgets_of(layout) -> list:
    """`layout`'s widgets by item index: None for a spacer or a nested layout. Use it,
    or widget_at, never ``layout.itemAt(i).widget()``.

    itemAt() makes a Python wrapper for the item, and when Qt deletes the item itself
    (its widget deleted or moved) the wrapper stays listed at that address: the next
    Qt object made there reached Python as that dead item (a new menu was handed to
    the style's polish() as a QWidgetItem). Dropping the wrapper with invalidate()
    after each read stopped that, but PySide still held it, so every read kept one
    for good: thousands each time the Voice tab was opened. So Qt's layouts aren't
    asked for their items at all: each widget of the layout's host is asked where it
    sits (indexOf), which makes no item wrapper.

    Our own layouts (panellayouts.py) keep their items' wrappers in a list of their
    own, and that wrapper is the item: those are read as they are."""
    n = layout.count()
    out: list = [None] * n
    if not type(layout).__module__.startswith("PySide6."):
        for i in range(n):
            item = layout.itemAt(i)
            out[i] = item.widget() if item is not None else None
        return out
    host = layout.parentWidget()
    if host is None:
        # not on a widget yet: its widgets have no parent to find them by
        for i in range(n):
            item = layout.itemAt(i)
            if item is not None:
                out[i] = item.widget()
                qt_invalidate(item)
        return out
    for w in host.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
        k = layout.indexOf(w)
        if 0 <= k < n:
            out[k] = w
    return out


def widget_at(layout, i: int):
    """The widget of `layout`'s item `i` (None for a spacer, a nested layout or past
    the end). See widgets_of, and use that for more than one: this reads them all."""
    if not 0 <= i < layout.count():
        return None
    return widgets_of(layout)[i]


def _held(owner) -> list:
    """The widgets `owner` keeps in its attributes, one level into a dict, list,
    tuple or set."""
    out = []
    for v in getattr(owner, "__dict__", {}).values():
        if isinstance(v, QWidget):
            out.append(v)
        elif isinstance(v, (dict, list, tuple, set)):
            out += [w for w in (v.values() if isinstance(v, dict) else v)
                    if isinstance(w, QWidget)]
    return out


def delete_strays(root: QWidget) -> int:
    """Delete the hidden widgets with no parent that `root` (a panel going away) or
    anything in it still holds, and return how many.

    A card or heading made without a parent gets one only when it's put in a layout.
    One a filter never placed (a voice not offered offline, a heading with nothing
    under it) isn't deleted with the panel, and its signal hookups keep it, and the
    panel's code they call, alive for good: a tab that Release RAM closed and you
    opened again left a few MB behind every time. Windows, dialogs and anything shown
    are left alone."""
    keep = root.window()
    seen: set[int] = set()
    gone = 0
    for owner in (root, *root.findChildren(QObject)):
        for w in _held(owner):
            if id(w) in seen:
                continue
            seen.add(id(w))
            try:
                stray = (w.parent() is None and w is not keep and not w.isVisible()
                         and w.windowType() == Qt.WindowType.Window
                         and not isinstance(w, (QDialog, QMainWindow)))
            except RuntimeError:   # its C++ side already gone
                continue
            if stray:
                w.deleteLater()
                gone += 1
    return gone
