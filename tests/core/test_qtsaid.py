"""Qt's own messages: a fixed word for each known one, never its text."""
import logging

import pytest
from PySide6.QtCore import QtMsgType, qInstallMessageHandler, qWarning

from soundboard.core.diagnostics import applog, qtsaid

SECRET = r"D:\Jane\secret.mp3"


@pytest.mark.parametrize("text, word", [
    ("DirectWrite: CreateFontFaceFromHDC() failed (Indicates an error in an input "
     'file such as a font file.) for QFontDef(Family="Script", ...)', "font-old"),
    ('OpenType support missing for "Example Font", script 11', "font"),
    ("This plugin does not support setting window opacity", "no-opacity"),
    ("Could not open media. FFmpeg error description: Immediate exit requested", "media-stopped"),
    ("Could not open media. FFmpeg error description: Server returned 404 Not Found", "media-open"),
    ("Cannot set loops for non-seekable source", "media-loops"),
    ('QWindowsWindow::setGeometry: Unable to set geometry 803x858+878+233 on '
     'QWidgetWindow/"ShareDialogClassWindow" on "A SCREEN"', "window-size"),
    ("QObject::startTimer: Timers cannot be started from another thread", "wrong-thread"),
    ("QObject::killTimer: Timers cannot be stopped from another thread", "wrong-thread"),
    ("QWidget::setMinimumSize: (/CutCombo) Negative sizes (-6,36) are not possible",
     "negative-size"),
    ("QPainter::begin: Paint device returned engine == 0, type: 2", "painter-no-pixmap"),
    ("QPainter::begin: Paint device returned engine == 0, type: 3", "painter-no-image"),
    ("QPainter::begin: Paint device returned engine == 0, type: 1", "painter-no-device"),
    ("QPainter::begin: A paint device can only be painted by one painter at a time.",
     "painter-nested"),
    ("QPainter::translate: Painter not active", "painter-not-begun"),
    ("QWidgetEffectSourcePrivate::pixmap: Painter not active", "painter-not-begun"),
    ("QPainter::end: Painter ended with 2 saved states", "painter-unbalanced"),
    ("QPainter::restore: Unbalanced save/restore", "painter-unbalanced"),
    ("QPainterPath: something new", "painter"),
    ("QPaintDevice: Cannot destroy paint device that is being painted", "painter-device"),
    ("QThread: Destroyed while thread 'x' is still running", "thread-freed"),
    ("QWaitCondition: Destroyed while threads are still waiting", "exit"),
    ("QThreadStorage: entry 3 destroyed before end of thread 0x1", "exit"),
    (f"something new about {SECRET}", "other"),
    ("", "other"),
])
def test_a_known_message_is_one_word(text, word):
    assert qtsaid.word(text) == word
    assert word in qtsaid.WORDS
    assert "jane" not in qtsaid.word(text).lower()


def test_the_words_fit_what_the_count_takes():
    import re
    assert all(re.fullmatch(r"[a-z][a-z-]{2,24}", w) for w in qtsaid.WORDS)
    assert qtsaid.FINE <= qtsaid.WORDS


@pytest.fixture
def heard(tmp_path, monkeypatch):
    """What reaches the log from Qt's real message handler."""
    import sys
    import threading
    for where, name in ((sys, "excepthook"), (sys, "unraisablehook"), (threading, "excepthook")):
        monkeypatch.setattr(where, name, getattr(where, name))
    monkeypatch.setitem(applog._state, "log_path", None)
    monkeypatch.setitem(applog._state, "version", "")
    got = []

    class Keep(logging.Handler):
        def emit(self, record):
            got.append(record)
    keep, log = Keep(), logging.getLogger("qt")
    before = qInstallMessageHandler(None)
    level = log.level
    log.setLevel(logging.DEBUG)
    log.addHandler(keep)
    applog.install_hooks(tmp_path / applog.LOG_NAME, "9.9.9")
    yield got
    qInstallMessageHandler(before)
    log.removeHandler(keep)
    log.setLevel(level)


def test_qts_message_carries_its_word_and_our_line(heard):
    qWarning("QObject::startTimer: Timers cannot be started from another thread")
    [r] = heard
    assert (r.levelno, r.said) == (logging.WARNING, "wrong-thread")


def test_geometry_warnings_identify_only_known_windows(heard):
    from soundboard.core.reports import usagelog
    for name in ("CatalogWindow", "ShareDialog", "PrivateProject"):
        qWarning(f'Unable to set geometry on QWidgetWindow/"{name}ClassWindow" on "Monitor"')
    attrs = [usagelog._read(r)[0] for r in heard]
    assert [a.get("window") for a in attrs] == ["CatalogWindow", "ShareDialog", None]
    assert "Monitor" not in str(attrs) and "PrivateProject" not in str(attrs)


def test_what_is_known_to_be_harmless_is_no_warning(heard):
    """Still in the app's own log, but never counted as something wrong."""
    qWarning("Could not open media. FFmpeg error description: Immediate exit requested")
    qWarning("Cannot set loops for non-seekable source")
    assert [r.levelno for r in heard] == [logging.INFO, logging.INFO]


def test_a_fatal_one_stays_fatal(heard, monkeypatch):
    from soundboard.core.diagnostics import exitwatch
    monkeypatch.setattr(exitwatch, "note_qt_fatal", lambda *a: None)
    assert applog._qt_level(QtMsgType.QtFatalMsg, "font-old") == logging.CRITICAL


def _effects(outer: float, inner: float):
    """A button with a fade inside a box with a fade, at those opacities."""
    from PySide6.QtWidgets import QGraphicsOpacityEffect, QPushButton, QWidget
    top = QWidget()
    top.resize(200, 100)
    box = QWidget(top)
    box.setGeometry(0, 0, 200, 100)
    for w, opacity in ((box, outer), (QPushButton("Go", box), inner)):
        fx = QGraphicsOpacityEffect(w)
        fx.setOpacity(opacity)
        w.setGraphicsEffect(fx)
    return top


@pytest.mark.parametrize("outer, words", [
    (1.0, {"painter-nested", "painter-not-begun", "painter-unbalanced"}),   # painted straight on
    (0.999, set())])
def test_an_effect_inside_a_fully_shown_one_is_named(qapp, heard, outer, words):
    """In Qt's own painting: no paint function of ours runs, so the line says only who waits."""
    _effects(outer, 0.5).grab()
    assert {r.said for r in heard if r.said != "font"} == words


def test_a_picture_with_no_size_names_the_paint_function(qapp, heard):
    """A painter of ours that never began: which kind of thing, and the function painting it."""
    from PySide6.QtGui import QImage, QPainter, QPixmap
    from PySide6.QtWidgets import QWidget
    code = """def paintEvent(self, ev):
    p = QPainter(empty)
    p.setOpacity(0.5)
"""
    for empty, word in ((QPixmap(), "painter-no-pixmap"), (QImage(), "painter-no-image")):
        heard.clear()
        ours = {"QPainter": QPainter, "empty": empty}
        exec(compile(code, "C:/x/soundboard/ui/kit/some.py", "exec"), ours)
        w = type("W", (QWidget,), {"paintEvent": ours["paintEvent"]})()
        w.resize(20, 20)
        w.grab()
        assert {r.said for r in heard if r.said != "font"} == {word, "painter-not-begun"}
        assert {r.at[0::2] for r in heard} == {("soundboard/ui/kit/some.py", "paintEvent")}
