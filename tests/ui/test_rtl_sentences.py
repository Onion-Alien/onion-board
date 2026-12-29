"""An Arabic sentence that starts with a name in Latin letters ("Onion Watch", somebody's
sound) still reads right to left, its full stop on the left. Qt takes a line's direction
from its first letter."""
import re
import unicodedata

import pytest
from PySide6.QtGui import Qt, QTextDocument, QTextLayout

from soundboard import i18n
from soundboard.i18n import _, ngettext


@pytest.fixture
def arabic():
    assert i18n.set_language("ar") == "ar"
    yield
    i18n.set_language(i18n.ENGLISH)


def _x(text: str, at: int) -> float:
    """Where letter `at` of `text` starts, as Qt lays it out."""
    layout = QTextLayout(text)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(5000)
    layout.endLayout()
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
                assert now.replace(i18n.RLM, "") == was.replace(i18n.RLM, "")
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
        assert not [k for k, v in i18n._catalog.items() if i18n.RLM in str(v)], code
    i18n.set_language(i18n.ENGLISH)
    assert _("Onion Watch isn't installed.") == "Onion Watch isn't installed."
    assert ngettext("{n} sound", "{n} sounds", 2) == "2 sounds"
