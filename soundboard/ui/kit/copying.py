"""Putting something on the clipboard, and saying "Copied" only once it's there.

Windows lets one program at a time have the clipboard open. While another holds it (a
clipboard manager, a remote desktop, a big copy) Qt's ``setText`` fails with only a line
in the log, after holding the window up for a third of a second. So ``copy_text`` and
``copy_data`` look first whether it's free (that takes no time), check afterwards that
what's on it is ours, and try again for a moment from a timer, with the window working.

``done`` is called once it's there: at once nearly always, before the call returns. If it
never got there, ``btn`` flashes "✗ Couldn't copy" and a card says why, or ``failed`` is
called instead. A newer copy takes the place of one still being tried.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from functools import cache

from PySide6.QtCore import QMimeData, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

from soundboard.i18n import _, unmarked

log = logging.getLogger(__name__)

RETRY_MS = 100
TRIES = 20   # two seconds: whoever holds it nearly always lets go within one
_newest = 0   # the last copy asked for: an older one still being tried gives up


@cache
def _user32():
    u = ctypes.WinDLL("user32")   # (our own: other modules' prototypes are left alone)
    u.OpenClipboard.argtypes = (ctypes.c_void_p,)
    return u


def _on_windows() -> bool:
    """The real clipboard of Windows (Qt's offscreen one is the app's own: never held)."""
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


def _free() -> bool:
    """Nobody has the clipboard open. What's on it is left as it is."""
    if not _on_windows():
        return True
    if not _user32().OpenClipboard(None):
        return False
    _user32().CloseClipboard()
    return True


def _put(make: Callable[[], QMimeData]) -> bool:
    """One try. True if it's on the clipboard now."""
    if not _free():
        return False
    board = QGuiApplication.clipboard()
    board.setMimeData(make())   # (a new one each time: Qt frees it when it's refused)
    return board.ownsClipboard() or not _on_windows()


def why_not() -> str:
    """What to say when it couldn't be copied."""
    return _("Couldn't copy: another program is using the clipboard. Try again in a moment.")


def say_failed(owner: QWidget | None, btn=None):
    """A card that says why, and "✗ Couldn't copy" on `btn` for a moment."""
    from soundboard.ui.kit import busy   # (its toasts copy their words with this)
    if btn is not None and qt_valid(btn):
        busy.flash(btn, _("✗ Couldn't copy"))
    busy.toast(owner, why_not(), "warn", key="copy-failed")


def copy_text(text: str, owner: QWidget | None, done: Callable[[], object] | None = None, *,
              btn=None, failed: Callable[[], object] | None = None):
    """Copy ``text``. ``owner``: the widget that asked. Once it's gone nothing is said."""
    def make() -> QMimeData:
        md = QMimeData()
        md.setText(unmarked(text))
        return md
    copy_data(make, owner, done, btn=btn, failed=failed)


def leave_marks_out():
    """In a right-to-left language: words picked in a message and copied by Qt itself
    (Ctrl+C) go without the marks around names too."""
    def copied():
        board = QGuiApplication.clipboard()
        if (board.ownsClipboard() or not _on_windows()) and (text := board.text()) \
                != unmarked(text):
            copy_text(text, None, failed=lambda: None)
    QGuiApplication.clipboard().dataChanged.connect(copied)


def copy_data(make: Callable[[], QMimeData], owner: QWidget | None,
              done: Callable[[], object] | None = None, *, btn=None,
              failed: Callable[[], object] | None = None):
    """``copy_text`` for anything else: ``make()`` gives what to copy, new on every call."""
    global _newest
    _newest = mine = _newest + 1

    def attempt(left: int):
        if mine != _newest:
            return   # something else was copied since
        ok = _put(make)
        if not ok and left > 1:
            QTimer.singleShot(RETRY_MS, lambda: attempt(left - 1))
            return
        if not ok:
            log.warning("couldn't copy: another program is using the clipboard")
        if owner is not None and not qt_valid(owner):
            return   # its window was closed meanwhile
        if ok:
            if done is not None:
                done()
        elif failed is not None:
            failed()
        else:
            say_failed(owner, btn)
    attempt(TRIES)
