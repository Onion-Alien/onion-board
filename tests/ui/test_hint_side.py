"""What starts further in than the rest (a hint under a tick box's words, a pop-up's words
beside its picture) is moved in from the side reading starts on: the left, and the right when
the app reads right to left (steadyscroll.sided)."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QLayout, QWidget
from test_mainwindow import window  # noqa: F401


@pytest.fixture(params=[False, True], ids=["ltr", "rtl"], autouse=True)
def rtl(qapp, request):
    was = qapp.layoutDirection()
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if request.param
                            else Qt.LayoutDirection.LeftToRight)
    yield request.param
    qapp.setLayoutDirection(was)


def _ends(thing, rtl) -> tuple[int, int]:
    """Its margins where a line starts, and where it ends."""
    m = thing.contentsMargins()
    return (m.right(), m.left()) if rtl else (m.left(), m.right())


def _moved_in(root, rtl) -> list[int]:
    """How far in everything under `root` that's well in from one side only starts."""
    found = [_ends(x, rtl) for kind in (QLabel, QWidget, QLayout) for x in root.findChildren(kind)
             if not isinstance(x, QCheckBox)]   # (a tick box draws from its own edge)
    deep = [x for x in found if abs(x[0] - x[1]) >= 20]
    assert [x for x in deep if x[0] < x[1]] == []
    return sorted({x[0] for x in deep})


@pytest.mark.parametrize("page", ["privacy", "data", "storage", "connection"])
def test_settings(window, rtl, page):  # noqa: F811
    dlg = window.setctl.open_settings(page)
    assert _moved_in(dlg.tabs.currentWidget(), rtl) == [26]


def test_reset(window, rtl):  # noqa: F811
    from soundboard.features.settings.resetguide import ResetGuide, RestorePoints
    guide = ResetGuide(window)
    assert _moved_in(guide, rtl)[0] == 24
    points = RestorePoints(window)
    assert _moved_in(points, rtl)
    for d in (guide, points):
        d.deleteLater()


def test_sharing_a_sound(qapp, rtl):
    from soundboard.features.store import storetab
    d = storetab.ShareDialog("id-1234567890abcdef")
    assert 26 in _moved_in(d, rtl)
    d.deleteLater()


def test_feedback(qapp, rtl):
    from soundboard.ui.kit.dialogs.feedbackdialog import FeedbackDialog
    d = FeedbackDialog(SimpleNamespace())
    assert 26 in _moved_in(d, rtl)
    d.deleteLater()


def test_the_streamer_guide(window, rtl):  # noqa: F811
    from soundboard.features.setup.guides.streamguide import StreamerGuide
    d = StreamerGuide(window, window)
    assert _moved_in(d, rtl)
    d.deleteLater()


def test_a_pop_ups_words(qapp, rtl):
    from soundboard.ui.kit.dialogs.modalframe import GAP, ModalFrame
    frame = ModalFrame("A pop-up", mascot="bun")
    frame.add_text("Some words.")
    frame.add_widget(QLabel("More"))
    assert _moved_in(frame, rtl) == [frame.lead + GAP]
    frame.deleteLater()


def test_live_controls(window, rtl):  # noqa: F811
    from soundboard.features.effects.soundpanel import GAP
    btn = window.speed_btn
    p = btn.panel
    for quick in (p.speed_quick, p.volume_quick):
        assert _ends(quick.layout(), rtl) == (p.quick_x, 0)
    assert _ends(p.pitch_note, rtl) == (p.name_w + GAP, 0)
    hint = next(x for x in btn.redline.parentWidget().findChildren(QLabel)
                if "st higher or lower" in x.text())
    assert _ends(hint, rtl) == (btn.redline.sizeHint().height() + 4, 0)


def test_a_messages_long_button(qapp, rtl):
    from soundboard.ui.kit import toast
    host = QWidget()
    host.resize(900, 600)
    host.show()
    toast.show(host, "A notice", ms=60000,
               action=("A button with far too many words to sit beside it", lambda: None))
    card = toast.shown(host)[0].card
    start, end = _ends(card._under, rtl)
    assert start > 0 and end == 0
    assert _ends(card.layout(), rtl) == (18, 6)   # the coloured stripe has its room
    host.close()
    host.deleteLater()


def test_small_steps_in(window, rtl):  # noqa: F811
    """Lined up with what's over or under them."""
    from soundboard.features.apps.clipshelf import ClipShelf
    from soundboard.features.sounds.overlays.overlaypieces import Pieces
    radio = window.radio
    assert _ends(radio.genre_box, rtl) == _ends(radio.filter_box.layout(), rtl) == (3, 0)
    for shelf in window.findChildren(ClipShelf):
        assert _ends(shelf.head.layout(), rtl) == (4, 0)
    assert _ends(window.autoplay.heading.layout(), rtl) == (4, 0)
    assert _ends(window.download_bar._head_lay, rtl) == (6, 0)
    pieces = Pieces()
    assert {_ends(head, rtl) for head, _parts in pieces.heads} == {(9, 0)}


def test_the_on_air_cards_headings(qapp, rtl):
    from soundboard.ui.rail.onaircard import _NetLine, _Panel
    panel = _Panel("voice")
    panel.show_panel(True, round, 1.0)
    assert _ends(panel.title, rtl) == (_NetLine.SIDE, 0)
