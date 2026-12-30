"""Dialogs grow to fit their text instead of clipping it.

Qt only enforces a dialog's *minimum* size: word-wrapped labels (rich text, long
hints) get taller as the window gets narrower or as their text changes, but the
dialog doesn't grow with them, so the text ends up squashed under the buttons,
especially with Windows display scaling. An event filter on each of our dialogs
(fit.watch in its __init__) steps in when the dialog is shown, when its layout
changes (a label's text was set) and when it's resized: it asks the layout how
tall it needs to be at the current width (heightForWidth, which accounts for
wrapping) and grows the window to that, moving it up if it would run off the
bottom of the screen. A dialog already as tall as the screen gets wider instead,
so its text wraps less; still too tall (a small screen, a big display scale), what's
in it scrolls and a last row of buttons stays in view. A card window (OWNER_ROOM) keeps
its width and scrolls, whether it opened too tall for its room or got so while open.

It never shrinks a dialog by itself (refit() does): whatever the code sized it to is
kept. The user can't drag a watched dialog's edges (on Windows its border is the
fixed-size kind), so a dialog never ends up stretched around a big empty gap; the
code can still resize it.
Message boxes and file dialogs size themselves and aren't watched.
"""
from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import QEvent, QMargins, QObject, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QScreen, QWindow
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QLayout, QScrollArea, QVBoxLayout,
                               QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.ui.kit.layout.layouts import widget_at

WIDEN_STEP = 80
LIFTED = "fit_lifted"   # (how far fit() moved a window up, the y it left it at)
MARGIN = "fit_margin"   # a card inside a window: the room it keeps around itself (px)
SCROLLS = "fit_scrolls"   # its content scrolls: widened only when that makes it fit
INSIDE = "fit_inside"     # what scroll_inside moved its content to
OWNER_ROOM = "fit_owner_room"   # a card window: (left, top, right, bottom) of see-through
                                # room round its panel; it stays inside the window it opens
                                # from (that window's inside, not its title bar), not just
                                # on the screen


NO_SCREEN = QRect(0, 0, 1920, 1080)   # what windows are sized for while Windows has no screen


def screen_of(w: QWidget | QWindow) -> QScreen | None:
    """The screen `w` (a widget or a window) is on; its parent's while it has no place of
    its own yet, then the main one. None while Windows has no screen.

    Always this, never `w.screen()`: PySide makes the QScreen that returns a child of `w`'s
    Python side, and when `w` is freed in a reference cycle, the garbage collector can
    unlink the two first. PySide then takes the screen for Python's own and deletes it,
    with Qt still using it: the next window ends the app ("Cannot create window: no
    screens available", every monitor still on), or anything else that asks the screen
    crashes in Qt6Gui. screens() and screenAt() leave the screens Qt's."""
    if isinstance(w, QWidget):
        top = w.window()
        while not (top.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
                   or top.testAttribute(Qt.WidgetAttribute.WA_Moved)):
            above = top.parentWidget()
            if above is None:
                return QGuiApplication.primaryScreen()
            top = above.window()
    else:
        top = w
    g = top.frameGeometry()
    at = QGuiApplication.screenAt(g.center())
    if at is not None:
        return at

    def shared(s: QScreen) -> int:   # px of the window on it (its middle is on none)
        part = s.geometry() & g
        return max(0, part.width()) * max(0, part.height())
    best = max(QGuiApplication.screens(), key=shared, default=None)
    return best if best is not None and shared(best) else QGuiApplication.primaryScreen()


def _live_screen(o) -> QScreen | None:
    """o's screen (o a widget, a window or a screen), the main screen for None, if it's
    a live QScreen; else None. After a display change the wrapper Qt hands back can be
    stale (deleted, or another type at the old address): no screen then. (Never
    shiboken's invalidate() on it: that wrapper may be another object's, in use.)"""
    try:
        s = (QApplication.primaryScreen() if o is None else
             o if isinstance(o, QScreen) else screen_of(o))
    except (AttributeError, RuntimeError):   # not a window, or it's gone
        return None
    return s if isinstance(s, QScreen) and qt_valid(s) else None


def screen_room(*of) -> QRect:
    """The free room (task bar left out) of the first screen found: each of `of` is a
    widget, a window, a screen or None; then the main screen. For a moment Windows can
    have no screen at all (every monitor off, a remote session going away): NO_SCREEN."""
    for o in (*(o for o in of if o is not None), None):
        screen = _live_screen(o)
        if screen is not None:
            try:
                return screen.availableGeometry()
            except RuntimeError:   # gone in between
                continue
    return QRect(NO_SCREEN)


def room(w: QWidget) -> QRect:
    """Where window `w` may be: its screen's free room, or, for a card window
    (OWNER_ROOM), the inside of the window it opens from, on that screen. Its shadow's
    see-through room may reach past that window's edge; its panel doesn't."""
    avail = screen_room(w)
    pad = w.property(OWNER_ROOM)
    above = w.parentWidget()
    if pad is None or above is None:
        return avail
    inside = above.window().geometry().marginsAdded(QMargins(*pad)).intersected(avail)
    return inside if inside.isValid() else avail
WATCHED = (QEvent.Type.Show, QEvent.Type.LayoutRequest, QEvent.Type.Resize)


def needed_height(w: QWidget, width: int) -> int:
    """How tall `w`'s layout wants to be at `width` (window content, no frame)."""
    lay = w.layout()
    if lay is None:
        return 0
    lay.activate()
    inside = w.property(INSIDE)
    if inside is not None:   # all of it, scrolling or not (the page may be short now)
        area = lay.itemAt(0)   # (its own least height isn't more room: 60 px stayed empty)
        spare = area.minimumSize().height() if area is not None else 0
        return needed_height(inside, width) + lay.totalMinimumSize().height() - spare
    need = lay.totalMinimumSize().height()
    if lay.hasHeightForWidth():
        need = max(lay.totalHeightForWidth(width), need)
    return need + _scrolled_away(w, lay, width)


def _card_face(lay: QLayout) -> Any:
    """The card (a ModalFrame) that's all there is in a window's layout, else None."""
    face = widget_at(lay, 0) if lay.count() == 1 else None
    return face if hasattr(face, "scroll_body") else None


def _scrolled_away(w: QWidget, lay: QLayout, width: int) -> int:
    """How much taller than the room its layout gives it a scrolling card's body is, with
    window `w` at `width` (0: it doesn't scroll)."""
    face = _card_face(lay)
    area = getattr(face, "body_scroll", None)
    if face is None or area is None:
        return 0
    inner, page = face.layout(), area.widget().layout()
    assert inner is not None
    sides = lay.contentsMargins(), inner.contentsMargins(), face.contentsMargins()
    width -= sum(m.left() + m.right() for m in sides)
    page.activate()
    tall = page.totalSizeHint().height()
    if page.hasHeightForWidth():
        tall = page.totalHeightForWidth(width)
    given = inner.itemAt(inner.indexOf(area))
    assert given is not None
    return tall - given.sizeHint().height()


def least_height(lay: QLayout, width: int) -> int:
    """How short `lay` can get at `width`. Words that wrap (and a guide's step scroll)
    can't get shorter than their height at that width."""
    lay.activate()
    if lay.hasHeightForWidth():
        return max(lay.totalMinimumHeightForWidth(width), lay.totalMinimumSize().height())
    return lay.totalMinimumSize().height()


def scroll_card(w: QWidget, height: int) -> None:
    """Card window `w`, `height` tall at most: its card's body scrolls (the header and
    the buttons stay), or, with no card as its face, all of it (scroll_inside). Squeezed
    instead, a card's foot was cut off."""
    lay = w.layout()
    if lay is None or w.property(INSIDE) is not None:
        return
    if least_height(lay, w.width()) <= height:
        return
    face = _card_face(lay)
    if face is None:
        scroll_inside(w, lay)
        return
    face.scroll_body()
    w.setProperty(SCROLLS, True)   # (no wider, no taller than its room)
    # its least height now, at once: the window's layout kept the card's old one
    # (all its rows) and placed Custom modes as if it were still that tall
    inner = face.layout()
    if inner is not None:
        inner.activate()
    face.updateGeometry()
    lay.invalidate()
    lay.activate()


def scroll_inside(w: QWidget, lay: QLayout):
    """Put a window's content in a scroll area, all but a last row of buttons, for when
    no width makes it fit on the screen: it can't get shorter than its layout allows,
    which left its bottom under the task bar. `lay`: its layout."""
    margins = lay.contentsMargins()
    last = lay.itemAt(lay.count() - 1)
    footer = last.layout() if last is not None else None
    if footer is not None:
        lay.takeAt(lay.count() - 1)
    inside = QWidget()
    inside.setLayout(lay)   # (takes it off the window, with everything in it)
    area = QScrollArea()
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inside)
    if w.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):   # a card window:
        area.setObjectName("fitscroll")       # its see-through room round the panel
        inside.setObjectName("fitscrollpage")   # stays see-through (themesheet.py)
    area.setMinimumWidth(lay.totalMinimumSize().width()
                         + area.verticalScrollBar().sizeHint().width())
    outer = QVBoxLayout(w)
    outer.setContentsMargins(0, 0, 0, margins.bottom() if footer is not None else 0)
    outer.setSpacing(lay.spacing())
    outer.addWidget(area, 1)
    if footer is not None:
        footer.setContentsMargins(margins.left(), 0, margins.right(), 0)
        outer.addLayout(footer)
    w.setProperty(INSIDE, inside)


def fit(w: QWidget) -> bool:
    """Grow `w` so its content fits; returns whether it changed size."""
    if not qt_valid(w) or not w.isVisible() or w.isMaximized() or w.isFullScreen():
        return False
    avail = room(w)   # (the screen's, or a card window's owner's inside)
    frame = w.frameGeometry()
    extra_h = frame.height() - w.height()    # title bar and borders
    extra_w = frame.width() - w.width()
    max_h = avail.height() - extra_h
    max_w = avail.width() - extra_w
    if not w.isWindow():   # a card inside a window: as big as the window is or can grow
        top = w.window()   # to (its owner grows it), less the room kept around the card
        margin = int(w.property(MARGIN) or 0)
        tf = top.frameGeometry()
        max_h = max(top.height(), avail.height() - (tf.height() - top.height())) - margin
        max_w = max(top.width(), avail.width() - (tf.width() - top.width())) - margin
    max_w = min(max_w, w.maximumWidth())   # (one kept at its width can't: its words' height
    width = w.width()                      # at another width cut its last lines off)
    lay = w.layout()
    if lay is not None:   # a row of buttons (longer in other languages) is never cut
        lay.activate()
        width = min(max(width, lay.totalMinimumSize().width()), max(max_w, width))
    need = needed_height(w, width)
    narrow, narrow_need = width, need
    card = w.isWindow() and w.property(OWNER_ROOM) is not None
    # too tall for the screen: widen (never a card window: in a low, wide window it
    # stretched across all of it, and stayed that wide)
    while not card and need > max_h and width + WIDEN_STEP <= max_w:
        width += WIDEN_STEP
        need = needed_height(w, width)
    if need > max_h and w.property(SCROLLS):   # wider didn't make it fit: it scrolls,
        width, need = narrow, narrow_need       # at its own width (not stretched empty)
    elif need > max_h and card:
        scroll_card(w, max_h)
    elif need > max_h and w.isWindow() and lay is not None and w.property(INSIDE) is None:
        scroll_inside(w, lay)
    height = min(max(need, w.height()), max_h)
    if (width, height) == (w.width(), w.height()):
        return False
    w.resize(width, height)
    if not w.isWindow():   # a card inside a window: its owner places it
        return True
    # keep it in its room: move up / left just enough, or down / right when it's above
    # or left of it (a card window placed while taller than its room went to the
    # screen's top, then shrank to fit here, and stayed over the window's title bar)
    g = w.frameGeometry()
    x = max(min(g.x(), avail.right() - g.width() + 1), avail.x())
    y = max(min(g.y(), avail.bottom() - g.height() + 1), avail.y())
    if (x, y) != (g.x(), g.y()):
        w.move(x, y)
        if y < g.y():
            # remember how far up it went (and where it landed), so shrinking can put it
            # back: a fold opened and shut near the bottom walked the window up the screen
            lifted = (w.property(LIFTED) or (0, 0))[0] + g.y() - w.frameGeometry().y()
            w.setProperty(LIFTED, (lifted, w.frameGeometry().y()))
    return True


def resize_on_screen(w: QWidget, size: QSize, screen: QScreen | None = None):
    """Give a window that isn't showing yet `size`, or what `screen` has room for with
    its title bar and borders: only limiting its inside to the screen's room left its
    bottom row under the task bar."""
    # made: its frame's real size is known from here on. Never w.winId(): on a window not
    # made yet, that makes every other child of its parent a native window too (Qt's
    # "native siblings"). The main window's page would then lie over its toasts, which it
    # paints but Windows gives their mouse to the page
    w.create()
    avail = screen_room(screen, w)
    frame = w.frameGeometry().size() - w.size()
    w.resize(min(size.width(), avail.width() - frame.width()),
             min(size.height(), avail.height() - frame.height()))


def move_on_screen(w: QWidget):
    """Move a window back inside its screen's room, if it's past an edge of it."""
    avail = screen_room(w)
    g = w.frameGeometry()
    x = max(min(g.x(), avail.right() - g.width() + 1), avail.x())
    y = max(min(g.y(), avail.bottom() - g.height() + 1), avail.y())
    if (x, y) != (g.x(), g.y()):
        w.move(x, y)


def shrink(w: QWidget, height: int):
    """Make `w` `height` tall, and move it back down by what fit() lifted it to keep
    a taller step on screen (only while it's still where fit() left it: a window the
    user dragged stays put)."""
    w.resize(w.width(), height)
    if not w.isWindow():   # (a card inside a window: its owner places it)
        return
    lifted, at = w.property(LIFTED) or (0, 0)
    w.setProperty(LIFTED, None)
    g = w.frameGeometry()
    if lifted <= 0 or g.y() != at:
        return
    y = min(g.y() + lifted, screen_room(w).bottom() - g.height() + 1)
    if y > g.y():
        w.move(g.x(), y)


def only_refit(w: QWidget):
    """From here on only refit() and fit() size `w` while it's open (`w` has its layout).
    Qt's layout did, for each part shown, to a height that leaves out what words that wrap
    need: Windows gave it another height than asked, and Qt warned ("Unable to set
    geometry")."""
    lay = w.layout()
    assert lay is not None
    lay.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)


def refit(w: QWidget, part: QWidget):
    """Make an open window as tall as it needs now, in one go: taller or shorter. Call it
    once everything has changed; `part`: the box in `w` that holds what did."""
    if not w.isVisible():   # (it gets its size when it opens)
        return
    # from the change out: each box learns of it only once the one in it has
    box: QWidget | None = part
    while box is not None:
        lay = box.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
        if box is w:
            break
        box = box.parentWidget()
    fit(w)   # (taller, or scrolling in a small window)
    need = needed_height(w, w.width())
    if need < w.height():
        shrink(w, need)


class _Fitter(QObject):
    """Event filter on one dialog (only its own events: cheap)."""

    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self._pending = False
        dialog.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() in WATCHED and not self._pending:
            self._pending = True
            # after Qt has finished laying the dialog out for this change
            QTimer.singleShot(0, self, self._run)   # dropped if the dialog is freed first
        return False

    def _run(self):
        self._pending = False
        dialog = self.parent()
        assert isinstance(dialog, QWidget)   # made on it
        fit(dialog)


def watch(dialog: QDialog) -> QDialog:
    """Make `dialog` grow to fit its text from now on. Call it in every dialog's
    __init__ (message boxes and file dialogs size themselves already). It also stops
    the user dragging its edges: it's sized to its content, so a drag only made gaps."""
    # A thin fixed-size border stops an edge-drag resize, but only a window with a
    # native frame can be edge-dragged: a frameless or pop-up window has none. The hint
    # also strips WS_EX_TOOLWINDOW on Windows, which gives a frameless pop-up its own
    # taskbar button (Live controls showed a second "Live controls" entry), so only a
    # framed dialog gets it.
    if sys.platform == "win32" and not (
            dialog.windowFlags() & Qt.WindowType.FramelessWindowHint):
        dialog.setWindowFlag(Qt.WindowType.MSWindowsFixedSizeDialogHint, True)
    _Fitter(dialog)
    return dialog
