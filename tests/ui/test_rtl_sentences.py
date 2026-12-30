"""An Arabic sentence that starts with a name in Latin letters ("Onion Watch", somebody's
sound) still reads right to left, its full stop on the left. Qt takes a line's direction
from its first letter."""
import logging
import re
import unicodedata

import pytest
from PySide6.QtGui import QKeySequence, Qt, QTextDocument, QTextLayout
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from soundboard import i18n
from soundboard.core.diagnostics import applog
from soundboard.i18n import _, ngettext
from soundboard.ui.kit import copying, wheelguard
from soundboard.ui.kit.layout import labelside


@pytest.fixture
def arabic():
    assert i18n.set_language("ar") == "ar"
    yield
    i18n.set_language(i18n.ENGLISH)


def _laid_out(text: str):
    layout = QTextLayout(text)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(5000)
    layout.endLayout()
    return layout, line


def _x(text: str, at: int) -> float:
    """Where letter `at` of `text` starts, as Qt lays it out."""
    __, line = layout = _laid_out(text)   # (the layout has to outlive its line)
    assert layout
    x = line.cursorToX(at)
    return x[0] if isinstance(x, tuple) else x


@pytest.mark.parametrize("make", [
    lambda: _("Onion Watch isn't installed."),
    lambda: _("Onion Pocket isn't installed."),
    lambda: _("{name} isn't a picture this app can read.", name="Boo.png"),
    lambda: _("{name} isn't a picture this app can read.", name="ضحك"),
], ids=["watch", "pocket", "latin name", "arabic name"])
def test_the_full_stop_is_at_the_left_end(qapp, arabic, make):
    text = make()
    assert text.endswith(".")
    assert _x(text, len(text) - 1) < min(_x(text, i) for i in range(len(text) - 1))


def test_a_latin_name_in_it_reads_its_own_way(qapp, arabic):
    text = _("Onion Watch isn't installed.")
    at = text.index("Onion Watch")
    xs = [_x(text, i) for i in range(at + 1, at + len("Onion Watch"))]
    assert xs == sorted(xs)


def test_every_arabic_line_reads_right_to_left(arabic):
    strong = {"L": False, "R": True, "AL": True}
    wrong = []
    for key, value in i18n._catalog.items():
        for text in [value] if isinstance(value, str) else value:
            if key in i18n.SAVED_NAMES or not text:
                continue
            doc = re.sub(r"\{[^{}]*\}", "X", text)   # (whatever is filled in, Latin letters)
            for line in _lines(doc):
                ways = [strong[b] for c in line if (b := unicodedata.bidirectional(c)) in strong]
                if any(unicodedata.bidirectional(c) == "AL" for c in line) and not ways[0]:
                    wrong.append(text)
    assert not wrong


def _lines(text: str) -> list[str]:
    if not Qt.mightBeRichText(text):
        return text.split("\n")
    doc = QTextDocument()
    doc.setHtml(text)
    return doc.toPlainText().split("\n")


def test_only_the_marks_are_new():
    """The words stay the catalog's, markup and line count too."""
    shipped = i18n._read(i18n.LANG_DIR / "ar.json")
    try:
        i18n.set_language("ar")
        for key, value in i18n._catalog.items():
            both = zip([value], [shipped[key]]) if isinstance(value, str) else \
                zip(value, shipped[key])
            for now, was in both:
                assert i18n.unmarked(now).replace(i18n.RLM, "") == was.replace(i18n.RLM, "")
        for name in i18n.SAVED_NAMES:
            assert i18n._catalog[name] == shipped[name]   # (and the texts still exist)
    finally:
        i18n.set_language(i18n.ENGLISH)


def test_a_new_sounds_name_has_no_mark(arabic):
    assert _("{name} (copy)", name="Boo").startswith("Boo")


def test_other_languages_have_none(arabic):
    for code in i18n.codes():
        if code in i18n.RTL:
            continue
        i18n.set_language(code)
        shipped = i18n._read(i18n.LANG_DIR / f"{code}.json")
        assert i18n._catalog == {k: v for k, v in shipped.items() if not k.startswith("_")}, code
        assert not [k for k, v in i18n._catalog.items() for mark in (i18n.RLM, i18n.FSI, i18n.PDI)
                    if mark in str(v)], code
    i18n.set_language(i18n.ENGLISH)
    assert _("Onion Watch isn't installed.") == "Onion Watch isn't installed."
    assert ngettext("{n} sound", "{n} sounds", 2) == "2 sounds"
    assert _("Stop sending to {name}", name="Boo!") == "Stop sending to Boo!"


def _drawn_at(text: str, name: str) -> list[float]:
    """Where each letter of `name` in `text` is drawn, from the left."""
    layout, line = _laid_out(text)
    at = text.index(name)
    return [line.glyphRuns(i, 1)[0].positions()[0].x() for i in range(at, at + len(name))]


LATIN = "Boo (loud)!", "50% off", "C:\\Sounds (old)\\"


@pytest.mark.parametrize("name", LATIN)
@pytest.mark.parametrize("make", [
    lambda name: _("Stop sending to {name}", name=name),
    lambda name: _("Removed “{name}”", name=name),
    lambda name: _("✓ Added “{name}” to {category}", name="x", category=name),
    lambda name: ngettext("{name} ({n} sound)", "{name} ({n} sounds)", 3, name=name),
], ids=["end", "quotes", "category", "plural"])
def test_a_name_filled_in_reads_its_own_way(qapp, arabic, make, name):
    """"Boo (loud)!" was "!Boo (loud)"."""
    xs = _drawn_at(make(name), name)
    assert xs == sorted(xs)


def test_an_arabic_name_filled_in(qapp, arabic):
    name = "ضحك!"
    xs = _drawn_at(_("Stop sending to {name}", name=name), name)
    assert xs == sorted(xs, reverse=True)


def test_what_code_reads_has_no_marks(arabic):
    """Numbers, file patterns, and whatever is inside a tag."""
    for text in (_("Pictures ({patterns})", patterns="*.png *.jpg"),
                 ngettext("{n} sound", "{n} sounds", 5),
                 _("Downloading {pct}%", pct=5)):
        assert i18n.unmarked(text) == text
    tag = re.compile("<[^<>]*>")
    for value in i18n._catalog.values():
        for text in [value] if isinstance(value, str) else value:
            assert not [t for t in tag.findall(text) if i18n.FSI in t or i18n.PDI in t]
            assert text.count(i18n.FSI) == text.count(i18n.PDI)


def test_every_name_saved_has_none(arabic):
    for key in i18n.SAVED_NAMES:
        text = _(key, name="Boo!", label="Boo!", voice="Boo!", n=2)
        assert "Boo!" in text and i18n.unmarked(text) == text


def test_a_copied_message_has_no_marks(qapp, arabic):
    text = _("Removed “{name}”", name="Boo!")
    assert i18n.FSI in text
    board = qapp.clipboard()
    copying.copy_text(text, None)
    assert board.text() == i18n.unmarked(text)
    was = qapp.layoutDirection()
    hooks = [*wheelguard.AppStyle.hooks]
    try:
        labelside.right_to_left(qapp)   # (as the app starts)
        label = QLabel(text)   # (part of it picked, Ctrl+C)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setSelection(0, len(text))
        board.clear()
        QTest.keySequence(label, QKeySequence(QKeySequence.StandardKey.Copy))
        assert board.text() == i18n.unmarked(text)
    finally:
        wheelguard.AppStyle.hooks[:] = hooks
        qapp.setLayoutDirection(was)


def test_the_log_and_a_report_have_no_marks(arabic):
    text = _("{name} is too big", name="Boo.png")
    assert i18n.FSI in text
    line = applog.Lines(applog.FORMAT).format(
        logging.LogRecord("x", logging.INFO, "", 0, "no: %s", (ValueError(text),), None))
    for out in (line, applog.scrub(text)):
        assert "Boo.png" in out and not re.search(f"[{i18n.FSI}{i18n.PDI}]", out)
