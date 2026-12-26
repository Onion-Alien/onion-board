"""A pad's hover glow fades in and out through one shared set of animations (the board
keeps a Pad per sound all session, but only a couple fade at once), and the window
hears every pad through one relay instead of wiring each pad."""
import shiboken6
from PySide6.QtCore import QEvent, QPointF, QVariantAnimation
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication

from conftest import process_events
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit.pad import HOVER_MS, HoverFades, Pad, PadSignals
from soundboard.ui.kit import lite
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


def _pads(n):
    return [Pad(SoundMeta(id=f"h{i}", name=f"Pad {i}", file=f"h{i}.wav"), 150)
            for i in range(n)]


def _enter(pad):
    pt = QPointF(5, 5)
    QApplication.sendEvent(pad, QEnterEvent(pt, pt, pt))


def _leave(pad):
    QApplication.sendEvent(pad, QEvent(QEvent.Type.Leave))


def test_moving_from_a_to_b_fades_a_out_while_b_fades_in(qapp):
    lite.set_on(False)
    a, b = _pads(2)
    assert not a.findChildren(QVariantAnimation)   # a pad owns no animation
    _enter(a)
    assert process_events(qapp, lambda: a._hover_k == 1.0, 2)
    _leave(a)
    _enter(b)
    fades = HoverFades.get()
    assert fades.running(a) and fades.running(b)   # both at once, as before
    assert process_events(qapp, lambda: a._hover_k == 0.0 and b._hover_k == 1.0, 2)
    assert not a.hover and b.hover
    assert not fades.running(a) and not fades.running(b)
    for p in (a, b):
        assert not p.findChildren(QVariantAnimation)


def test_a_quick_sweep_leaves_no_pad_half_lit(qapp):
    lite.set_on(False)
    pads = _pads(8)
    for i, p in enumerate(pads):   # across eight pads faster than one fade lasts
        if i:
            _leave(pads[i - 1])
        _enter(p)
        qapp.processEvents()
    last = pads[-1]
    assert process_events(qapp, lambda: last._hover_k == 1.0
                          and all(p._hover_k == 0.0 for p in pads[:-1]), 2)
    fades = HoverFades.get()
    assert len(fades._free) <= HoverFades.SPARE   # handed back, only a few kept
    assert not any(fades.running(p) for p in pads)


def test_turning_back_picks_up_where_the_fade_had_got_to(qapp):
    lite.set_on(False)
    (a,) = _pads(1)
    _enter(a)
    assert process_events(qapp, lambda: 0.0 < a._hover_k < 1.0, 2, step=0.001)
    k = a._hover_k
    _leave(a)
    anim = HoverFades.get()._busy[a]
    assert anim.startValue() == k and anim.endValue() == 0.0
    assert anim.duration() == HOVER_MS
    assert process_events(qapp, lambda: a._hover_k == 0.0, 2)


def test_a_pad_deleted_mid_fade_is_let_go(qapp):
    lite.set_on(False)
    (a,) = _pads(1)
    _enter(a)
    shiboken6.delete(a)
    fades = HoverFades.get()
    assert process_events(qapp, lambda: not fades._busy, 2)


def test_the_window_hears_every_pad_through_one_relay(window):  # noqa: F811
    w = window
    relay = w._pad_signals
    assert isinstance(relay, PadSignals)
    assert w.pads and all(p.relay is relay for p in w.pads.values())
    sid = next(iter(w.pads))
    w.pads[sid]._send("chosen", sid)
    assert w.current == sid


def test_a_leave_on_an_unlit_pad_starts_nothing(qapp):
    lite.set_on(False)
    (gone,) = _pads(1)   # another board's pad, deleted mid-fade: let go on the next tick
    _enter(gone)
    shiboken6.delete(gone)
    pads = _pads(50)
    for p in pads:   # (showing a board sends every pad a Leave)
        _leave(p)
    fades = HoverFades.get()
    assert not any(p in fades._busy for p in pads)
    assert process_events(qapp, lambda: not fades._busy, 2)
