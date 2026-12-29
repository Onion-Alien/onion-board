"""The status chips leave room for a readable mic meter after resizing."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QBoxLayout

from soundboard import i18n
from soundboard.ui.kit.appearance import theme
from soundboard.features.voice.voicestatus import VoiceStatusBar


@pytest.fixture(autouse=True)
def meter_theme(qapp):
    previous = theme.current_name
    theme.apply(qapp, "Dark")
    yield
    theme.apply(qapp, previous)


@pytest.mark.parametrize("level", [None, 0.1])
def test_meter_uses_available_room_after_resizing(qapp, level):
    bar = VoiceStatusBar()
    bar.set_items([("none", "Your real voice", "off", "mic", None, "")])
    bar.set_level(level)
    bar.show()
    try:
        for width in (1368, 460, 800, 1368):
            bar.resize(width, bar.sizeHint().height())
            for _ in range(4):
                qapp.processEvents()
            if width >= 800:
                # The Voices switch, Record, Reset and the mic's icon and words reserve
                # their own width beside the meter.
                buttons = (bar.master.width() + bar.master_label.width()
                           + bar.record_button.width() + bar.reset_button.width()
                           + bar.mic_icon.width()
                           + (bar.lbl_mic.width() if bar.lbl_mic.isVisible() else 0))
                assert bar.meter.width() >= (width - buttons) // 2
            assert bar.meter.geometry().right() < bar._mic.width()
            assert bar._right.geometry().right() < bar.width()
    finally:
        bar.close()
        bar.deleteLater()


def test_bar_keeps_its_height_when_chips_come_and_go(qapp):
    bar = VoiceStatusBar()
    bar.set_level(0.1)
    # Enough room for the Voices switch and its name, Record, Reset, the meter and both
    # status chips on one line.
    bar.resize(1600, 60)
    bar.show()
    try:
        heights = []
        for items in ([("none", "Voice effects off", "off", "mic", None, "")],
                      [("fx", "Male voice", "on", "voice", None, "")],
                      [("fx", "Robot", "on", "voice", None, ""),
                       ("ai", "AI voice off", "warn", "warn", None, "")],
                      [("none", "Voice effects off", "off", "mic", None, "")]):
            bar.set_items(items)
            for _ in range(4):
                qapp.processEvents()
            heights.append(bar.sizeHint().height())
        assert len(set(heights)) == 1, heights
    finally:
        bar.close()
        bar.deleteLater()


def test_many_chips_wrap_and_meter_recovers(qapp):
    bar = VoiceStatusBar()
    bar.set_level(0.1)
    bar.set_items([(key, text, "on", "mic", None, "") for key, text in
                   [("fx", "Robot"), ("ai", "A long AI voice name"),
                    ("speak", "Computer voice"), ("lang", "Speak in another language")]])
    bar.show()
    try:
        for width in (1368, 320, 1368):
            bar.resize(width, bar.sizeHint().height())
            for _ in range(4):
                qapp.processEvents()
            if width == 320:
                assert bar._box.direction() == QBoxLayout.BottomToTop
                # the chips above the switch row: the switch stays put at the bottom
                assert bar._right.geometry().bottom() < bar._mic.geometry().top()
                assert bar._right.maximumWidth() > width
            else:
                assert bar.meter.width() >= width // 2
    finally:
        bar.close()
        bar.deleteLater()


@pytest.mark.parametrize("language", ["en", "de", "ar", "zh-CN"])
def test_translated_mic_status_fits_with_the_voices_switch_and_meter(qapp, language):
    direction = qapp.layoutDirection()
    i18n.set_language(language)
    qapp.setLayoutDirection(Qt.RightToLeft if i18n.is_rtl(language) else Qt.LeftToRight)
    bar = VoiceStatusBar()
    bar.set_items([("none", i18n._("Voice effects off"), "off", "mic", None, "")])
    bar.set_level(None)
    bar.show()
    try:
        for width in (800, 320, 440, 800):
            bar.resize(width, bar.sizeHint().height())
            for _ in range(4):
                qapp.processEvents()
            label = bar.lbl_mic
            text_width = label.fontMetrics().horizontalAdvance(label.text())
            assert text_width <= label.contentsRect().width()
            assert bar.meter.width() >= bar.meter.minimumWidth()
            for widget in (bar.master_label, bar.master, bar.record_button, label, bar.meter):
                rect = widget.rect().translated(widget.mapTo(bar._mic, QPoint()))
                assert bar._mic.rect().contains(rect)
            assert bar.master.accessibleName() == i18n._("Voices on or off")
            assert bar.master_label.text() == i18n._("Voices")
            words = bar.master_label.fontMetrics().horizontalAdvance(bar.master_label.text())
            assert words <= bar.master_label.contentsRect().width()
    finally:
        bar.close()
        bar.deleteLater()
        i18n.set_language("en")
        qapp.setLayoutDirection(direction)


def test_chips_sit_on_the_mic_row_centre_line(qapp):
    bar = VoiceStatusBar()
    bar.set_level(0.1)
    bar.set_items([("fx", "Secret detective", "on", "voice", None, ""),
                   ("ai", "Bear", "on", "wave", None, "")])
    bar.resize(1100, 60)
    bar.show()
    try:
        for _ in range(4):
            qapp.processEvents()
        assert bar._box.direction() == QBoxLayout.LeftToRight

        def mid(w):
            return w.mapTo(bar, QPoint(0, 0)).y() + w.height() // 2
        line = mid(bar.meter)
        assert [mid(w) for w in (bar.lbl_heard, *bar.chips.values())] == [line] * 3
    finally:
        bar.close()
        bar.deleteLater()


@pytest.mark.parametrize("lang", ["en", "de", "fi"])
def test_a_narrow_bar_folds_its_words_instead_of_cutting_them(qapp, lang):
    """At the narrowest window (the bar ~390 px), Finnish's "Puheäänet" was cut and the
    meter ran over "Mikkiä ei ole…": "No mic open" folds into the mic icon (its tooltip
    says it), then "Voices" goes (the switch keeps its name), and nothing overlaps."""
    from PySide6.QtWidgets import QWidget
    i18n.set_language(lang)
    # in a parent, as in the window: a window of its own can't be made narrower than
    # what its layout asks for, and the bar's own policy lets the tab squeeze it
    holder = QWidget()
    bar = VoiceStatusBar()
    bar.setParent(holder)
    try:
        bar.set_items([("none", i18n._("Your real voice"), "off", "mic", None, "")])
        bar.set_level(None)   # no mic open: its words want room too
        holder.resize(1100, 200)
        holder.show()
        for width in (1000, 390, 370, 1000):   # (the bar at the mini size + 10: ~390)
            bar.setGeometry(0, 0, width, bar.sizeHint().height())
            for _ in range(4):
                qapp.processEvents()
            shown = [w for w in (bar.master_label, bar.master, bar.record_button,
                                 bar.reset_button, bar.mic_icon, bar.lbl_mic, bar.meter)
                     if w.isVisible()]
            for a, b in zip(shown, shown[1:]):   # side by side, none over the next
                assert a.geometry().right() < b.geometry().left(), (width, a, b)
            assert shown[-1].geometry().right() < bar._mic.width(), width
            for lbl in (bar.master_label, bar.lbl_mic):   # whole, or folded away
                if lbl.isVisible():
                    need = lbl.fontMetrics().horizontalAdvance(lbl.text())
                    assert lbl.contentsRect().width() >= need, (width, lbl.text())
            assert (bar.lbl_mic.isVisible()
                    or bar.mic_icon.toolTip() == i18n._("No mic open")), width
            if width == 1000:
                assert bar.lbl_mic.isVisible() and bar.master_label.isVisible()
    finally:
        holder.close()
        holder.deleteLater()
        i18n.set_language("en")


def test_a_wider_font_with_no_resize_keeps_the_words_whole(qapp):
    """Switched to Retro 98 in Arabic, "No mic open" was squeezed to the old font's room
    and lost its last word: nothing resized the bar, so nothing gave way for it."""
    from PySide6.QtWidgets import QWidget
    holder = QWidget()
    bar = VoiceStatusBar()
    bar.setParent(holder)
    try:
        bar.set_level(None)
        holder.resize(1100, 200)
        m = bar._box.contentsMargins()
        room = bar._mic_min() + m.left() + m.right()   # just enough for all of it
        bar.setGeometry(0, 0, room, 56)
        holder.show()
        lbl, seen = bar.lbl_mic, []
        for size in (9, 13, 24, 9):   # wider, far too wide, back
            holder.setStyleSheet(f"QFrame#voicebar QLabel#voicebarlabel {{ font-size:{size}pt; }}")
            for _ in range(4):
                qapp.processEvents()
            need = lbl.fontMetrics().horizontalAdvance(lbl.text())
            seen.append((need, lbl.isVisible()))
            if lbl.isVisible():
                assert lbl.contentsRect().width() >= need, size
            else:   # no room at all: the mic icon says it
                assert bar.mic_icon.toolTip() == lbl.text(), size
        assert seen[1][0] > seen[0][0]   # (the font did change)
        assert seen[0][1] and seen[1][1] and seen[3][1]   # shown whole where there's room
    finally:
        holder.close()
        holder.deleteLater()


def test_a_themes_outline_counts_in_the_bars_room(qapp):
    """High Contrast's outline takes 2 px the bar didn't count: Hungarian's long "Voices"
    lost them at a width where everything only just fits."""
    from PySide6.QtWidgets import QWidget
    i18n.set_language("hu")
    holder = QWidget()
    bar = VoiceStatusBar()
    bar.setParent(holder)
    try:
        bar.set_level(0.1)
        holder.setStyleSheet("QFrame#voicebar { border:3px solid red; }")
        holder.resize(1100, 200)
        holder.show()
        m = bar._box.contentsMargins()
        for width in range(560, 250, -1):   # (through where it only just fits)
            bar.setGeometry(0, 0, width + m.left() + m.right(), 56)
            for _ in range(2):
                qapp.processEvents()
            lbl = bar.master_label
            need = lbl.fontMetrics().horizontalAdvance(lbl.text())
            assert not lbl.isVisible() or lbl.contentsRect().width() >= need, width
    finally:
        holder.close()
        holder.deleteLater()
        i18n.set_language("en")
