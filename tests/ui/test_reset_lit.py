"""Every Reset is in the theme's accent while there's something to put back, and quiet
again once there isn't (panel.light_reset)."""
from conftest import process_events
from test_mainwindow import window  # noqa: F401 - the fixture


def lit(b) -> bool:
    return bool(b.property("nudge"))


def test_live_controls(window):  # noqa: F811
    sp = window.speed_btn
    sp.set_fx({"bass": 6})   # changed before the pop-up is made: lit from the start
    sp.ensure_pop()
    assert lit(sp.reset_btn)
    sp.reset_btn.click()
    assert not lit(sp.reset_btn)
    sp.set_values(1.5, 0, True)
    assert lit(sp.reset_btn)
    sp.reset_btn.click()
    sp.set_setup("Robot")
    assert lit(sp.reset_btn)
    sp.set_setup("")
    assert not lit(sp.reset_btn)


def test_the_voice_bar(window):  # noqa: F811
    v = window.voice
    b = v.bar.reset_button
    assert not lit(b)
    v.fx.pick("Robot")
    assert lit(b)
    v.bar.master.click()   # paused: Reset still has a voice to forget
    assert lit(b)
    b.click()
    assert not lit(b)
    v.reset_undo.undo()
    assert lit(b)


def test_an_effect_card(qapp):
    from engine.dsp import voicefx
    from soundboard.features.effects.effectrow import EffectRow
    row = EffectRow(voicefx.REGISTRY["echo"], {"on": True})
    assert not lit(row.btn_reset)   # on, as it starts
    s = row.sliders[0]
    s.set_value(s.q.lo if s.q.default != s.q.lo else s.q.hi)
    row._slid()
    assert lit(row.btn_reset)
    row.btn_reset.click()
    assert not lit(row.btn_reset)
    row.load({"on": True, s.q.key: s.q.hi if s.q.default != s.q.hi else s.q.lo})
    assert lit(row.btn_reset)


def test_edit_voice_advanced(window, qapp):  # noqa: F811
    fx = window.voice.fx
    fx.pick("Robot")
    fx.ensure_editor()
    fx.dlg.show()
    fx.editor_modes.setCurrentIndex(1)
    ed = fx.advanced_editor
    ed._select(("fx", "robot"))
    ed.sync()
    assert process_events(qapp, lambda: ed.reset is not None and ed.controls)
    assert not lit(ed.reset)
    key, (control, _number) = next(iter(ed.controls.items()))
    q = control.q
    ed._write(key, q.lo if control.value() > (q.lo + q.hi) / 2 else q.hi)
    assert process_events(qapp, lambda: lit(ed.reset))
    ed.reset.click()
    assert process_events(qapp, lambda: not lit(ed.reset))
    fx.dlg.hide()


def test_the_quick_voice_panel(window):  # noqa: F811
    d = window.voice.drawer
    d.reveal("Robot", False)
    assert not lit(d.btn_reset)
    s = d.knobs["pitch"].slider
    s.setValue(s.value() + 2)
    assert lit(d.btn_reset)
    d.btn_reset.click()
    assert not lit(d.btn_reset)
