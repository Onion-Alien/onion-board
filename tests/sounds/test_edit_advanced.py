"""Edit sound's Advanced view (features/sounds/editor/editadvanced.py): the same draft as the Simple
tabs, the trim big on top, three columns or tabs, only the effects that are on (Add
effect brings in more), Undo / Redo, and the switch remembered."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QKeySequence, QShortcut, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from soundboard.features.sounds.editor import editadvanced
from soundboard.features.sounds.editor.dialogs import ADV_MIN_H, EditDialog
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)

FX = {"speed": 1.2, "gain_db": 3.0, "effects": {"echo": {"on": True}}}


def _dialog(w, sid="s0", **kw):
    m = w.meta(sid)
    m.fx = dict(FX)
    return EditDialog(m, w.hotkeys, lambda *a: None, w, **kw)


def _visible_pages(d):
    """The tab pages Qt would draw (only the current one may be)."""
    return [d.tabs.widget(i) for i in range(d.tabs.count()) if d.tabs.widget(i).isVisibleTo(d)]


def test_switching_keeps_the_draft_and_gives_everything_back(window):  # noqa: F811
    d = _dialog(window, tab="trim")
    d.show()
    eff = d.effects
    eff.load({**FX, "eq": [0.25, 0, 1, 2, 0, 0, 0]})
    before = eff.fx()
    assert eff._eq is None and not eff._rows
    d.switch.advanced.click()
    assert d.advanced() and d.simple.isHidden() and not d.adv.isHidden()
    trim = eff.trim
    assert eff.trim_layout is d.adv.trim_box and trim.wave.big
    assert eff.speed_col.indexOf(eff.speed_slot) >= 0     # on Advanced's page
    assert eff.fx() == before                     # nothing lost on the way
    d.adv.switch.simple.click()
    assert not d.advanced() and not d.simple.isHidden()
    assert d.minimumWidth() == d._simple_min_w()       # Simple's own size limits again
    assert eff.trim_layout is eff.trim_box.layout() and not trim.wave.big
    assert eff.trim_box.layout().indexOf(trim) >= 0
    # Simple's cards hold the speed, volume and knobs again; the rest waits in Advanced
    assert d.simple_speed.indexOf(eff.speed_slot) >= 0
    assert d.simple_fx.indexOf(eff.knob_slot) >= 0
    assert not eff.pitch.isVisibleTo(d) and not eff.eq.isVisibleTo(d)
    assert eff.fx() == before
    d.close()


def test_wide_has_section_tabs_narrow_a_picker(window):  # noqa: F811
    """One section at a time under the pinned waveform: tabs when the
    window is wide, a labelled picker over the same panel when it isn't. The section
    picked stays picked across the resize."""
    d = _dialog(window, advanced=True)
    d.show()
    d.setFixedSize(1400, 820)
    adv = d.adv
    assert adv.wide and not adv.nav.isHidden() and adv.pick_row.isHidden()
    assert adv.nav.count() == len(editadvanced.SECTIONS) == 5
    assert adv.section() == "effects" and adv.stack.currentIndex() == 2
    QApplication.processEvents()
    assert adv.nav.geometry().intersects(adv.fx_head_box.geometry()) is False
    assert adv.nav.geometry().center().y() in range(adv.fx_head_box.y(),
                                                   adv.fx_head_box.geometry().bottom())
    assert d.effects.add_effect.isVisibleTo(d) and d.btn_reset.isVisibleTo(d)
    assert not adv.fits(editadvanced.WIDE_PX - 1) and adv.fits(editadvanced.WIDE_PX)
    adv.nav.setCurrentIndex(3)                           # a click on Equalizer
    assert adv.section() == "eq" and adv.picker_box.currentIndex() == 3
    assert d.effects.eq.isVisibleTo(d)
    d.setFixedSize(760, 820)
    assert not adv.wide and adv.nav.isHidden() and not adv.pick_row.isHidden()
    assert adv.section() == "eq" and adv.picker_box.currentData() == "eq"
    adv.picker_box.setCurrentIndex(1)
    adv.picker_box.activated.emit(1)                   # picked: Fades
    assert adv.section() == "fades" and adv.nav.currentIndex() == 1
    assert adv.fade_in.isVisibleTo(d)
    d.show_tab("effects")
    assert adv.section() == "effects"
    d.show_tab("eq")
    assert adv.section() == "eq"
    d.close()


def test_effects_actions_do_not_move_section_controls(window):  # noqa: F811
    """The taller Effects buttons must not shift the tabs, picker or page below."""
    d = _dialog(window, advanced=True)
    d.show()
    adv = d.adv
    for width in (1400, 760):
        d.setFixedSize(width, 820)
        adv.show_section("effects")
        QApplication.processEvents()
        control = adv.nav if adv.wide else adv.picker_box
        before = control.mapTo(d, QPoint()), adv.stack.geometry()
        for key in (*editadvanced.SECTIONS, "effects"):
            adv.show_section(key)
            QApplication.processEvents()
            assert adv.fx_head_box.isVisibleTo(d) == (key == "effects")
            assert (control.mapTo(d, QPoint()), adv.stack.geometry()) == before, (width, key)
    d.close()


def test_a_resize_across_the_line_moves_no_page(window):  # noqa: F811
    """Moving a page restyles every control on it: a resize from the list to the
    picker and back froze a slow PC for seconds. The pages stay in their sections."""
    d = _dialog(window, advanced=True)
    d.show()
    d.setFixedSize(1400, 820)
    parents = [s.parentWidget() for s in d.adv._scrolls]
    d.setFixedSize(760, 820)
    assert not d.adv.wide
    assert [s.parentWidget() for s in d.adv._scrolls] == parents
    d.setFixedSize(1400, 820)
    assert d.adv.wide
    assert [s.parentWidget() for s in d.adv._scrolls] == parents
    d.close()


def test_a_short_screen_still_fits(window):  # noqa: F811
    """The big waveform gives up room on a short screen (1280 x 720): the window's
    least height holds everything, the section still has room to show its controls."""
    d = _dialog(window, advanced=True)
    d.show()
    d.setFixedSize(1400, 624)
    QApplication.processEvents()
    assert d.minimumSizeHint().height() <= ADV_MIN_H
    shown = d.adv._scrolls[1]   # (Effects, the section it opens on)
    assert shown.viewport().height() >= 100
    d.close()


def test_the_waveform_keeps_its_place_across_sections(window):  # noqa: F811
    """Changing sections changes only the panel: the waveform keeps its size, zoom
    and selection, and the draft is the same."""
    d = _dialog(window, advanced=True)
    d.show()
    d.setFixedSize(1400, 900)
    QApplication.processEvents()
    wave = d.effects.trim.wave
    wave.zoom(2.0)
    view, size, fx = wave.view, d.adv.editor.size(), d.effects.fx()
    for key in editadvanced.SECTIONS:
        d.adv.show_section(key)
        QApplication.processEvents()
        assert d.adv.editor.size() == size
        assert wave.view == view and d.effects.fx() == fx
    d.close()


def test_the_choice_is_remembered(window):  # noqa: F811
    d = window.editctl.edit("s0")
    d.switch.advanced.click()
    assert window.cfg.edit_advanced is True
    d.reject()
    d2 = window.editctl.edit("s1")    # the closed one, reused, or a new one: Advanced
    assert d2.advanced()
    d2.adv.switch.simple.click()
    assert window.cfg.edit_advanced is False
    d2.reject()


def test_only_the_effects_on_and_add_effect(window):  # noqa: F811
    d = _dialog(window, advanced=True)
    d.show()
    eff = d.effects
    shown = [t for t, r in eff.rows.items() if r.isVisibleTo(eff.fx_page)]
    assert shown == ["echo"] and eff.add_effect.isVisibleTo(eff.fx_page)
    eff.add_effect.click()
    pk = d.adv.picker
    assert pk.isVisible() and pk.tiles["echo"].isChecked()
    pk.tiles["reverb"].click()                         # on, and in the list
    assert eff.rows["reverb"].chk.isChecked() and eff.rows["reverb"].isVisibleTo(eff.fx_page)
    assert "reverb" in d.effects.fx()["effects"]
    pk.close()
    eff.add_effect.click()
    pk.search.setText("echo")                          # the search narrows the tiles
    assert pk.tiles["echo"].isVisibleTo(pk) and not pk.tiles["robot"].isVisibleTo(pk)
    pk.search.setText("zzzz")
    assert pk.nothing.isVisibleTo(pk)
    pk.close()
    d.close()


def test_add_effect_shrinks_to_a_search_with_its_header_on_top(window):  # noqa: F811
    """A search hid most tiles but the pop-up kept its height: the frame's title slid down
    its middle and the search box sat at the bottom."""
    d = _dialog(window, advanced=True)
    d.show()
    d.effects.add_effect.click()
    pk = d.adv.picker
    QApplication.processEvents()
    tall, top = pk.height(), pk.frame.heading.mapTo(pk, QPoint(0, 0)).y()
    for letter in "rob":   # typed, one letter at a time
        pk.search.setText(pk.search.text() + letter)
    QApplication.processEvents()
    assert pk.height() < tall * 0.6
    assert pk.height() <= pk.sizeHint().height() + 2   # as tall as what's shown, no more
    assert pk.frame.heading.mapTo(pk, QPoint(0, 0)).y() == top   # still at the top
    assert pk.search.mapTo(pk, QPoint(0, 0)).y() < pk.height() / 2
    pk.close()
    d.close()


def test_nothing_on_shows_the_knobs_and_add_effect(window):  # noqa: F811
    m = window.meta("s0")
    m.fx = {}
    d = EditDialog(m, window.hotkeys, lambda *a: None, window, advanced=True)
    d.show()
    eff = d.effects
    assert not any(r.isVisibleTo(eff.fx_page) for r in eff.rows.values())
    assert eff.add_effect.isVisibleTo(eff.fx_page)
    assert all(k.isVisibleTo(eff.fx_page) for k in eff.knobs.values())
    d.close()


def test_undo_and_redo(window):  # noqa: F811
    d = _dialog(window)
    first = d.effects.fx()
    d.effects.speed.set_value(1.5)
    d.effects.speed.changed.emit()
    d.fade_in.setValue(12)
    d.undo()                                           # the pending step is kept first
    assert d.effects.fx() == first and d.fade_in.value() == 0
    d.redo()
    assert d.effects.fx()["speed"] == 1.5 and d.fade_in.value() == 12
    d.undo()
    d.undo()                                           # nothing further back: no change
    assert d.effects.fx() == first
    # the system's keys: Ctrl+Z, and Ctrl+Shift+Z / Ctrl+Y
    keys = {s.key().toString() for s in d.findChildren(QShortcut)}
    assert "Ctrl+Z" in keys and ("Ctrl+Y" in keys or "Ctrl+Shift+Z" in keys)
    assert {QKeySequence(QKeySequence.StandardKey.Undo).toString(),
            QKeySequence(QKeySequence.StandardKey.Redo).toString()} <= keys
    d.close()


def test_a_drag_is_one_undo_step(window):  # noqa: F811
    d = _dialog(window)
    first = d.effects.fx()
    for v in (1.3, 1.4, 1.5, 1.6):                     # quick changes: one step
        d.effects.speed.set_value(v)
        d.effects.speed.changed.emit()
    d.undo()
    assert d.effects.fx() == first
    d.close()


def test_preset_and_voice_share_the_toolbar(window):  # noqa: F811
    d = _dialog(window, advanced=True)
    d.show()
    d.resize(1320, 800)
    QApplication.processEvents()
    eff = d.effects
    p, v = (w.mapTo(d, w.rect().center()) for w in (eff.preset, eff.voice))
    assert abs(p.y() - v.y()) <= 1 and v.x() > p.x()
    d.close()


def test_the_big_waveform_zooms(window):  # noqa: F811
    d = _dialog(window, advanced=True)
    d.show()
    wave = d.effects.trim.wave
    assert wave.big and not wave.zoomed()
    d.adv.btn_in.click()
    assert wave.zoomed() and abs((wave.view[1] - wave.view[0]) - wave.length / 2) < 1e-6
    for _ in range(10):
        d.adv.btn_in.click()                           # no further than MAX_ZOOM
    assert wave.view[1] - wave.view[0] >= wave.length / 16 - 1e-6
    t = (wave.view[0] + wave.view[1]) / 2               # x and time agree when zoomed
    assert abs(wave._t(wave._x(t)) - t) < 1e-3
    d.adv.btn_fit.click()
    assert not wave.zoomed()
    ev = QWheelEvent(QPointF(wave.width() / 2, 50), QPointF(), QPoint(), QPoint(0, 120),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(wave, ev)
    assert wave.zoomed()
    d.close()


def test_a_zoomed_waveform_drags_along_with_the_right_button(window):  # noqa: F811
    """Zoomed in, the rest of the sound is off to the sides: the right button drags the
    view along (the handles stay put); not zoomed, it does nothing."""
    from PySide6.QtTest import QTest
    d = _dialog(window, advanced=True)
    d.show()
    QApplication.processEvents()
    wave = d.effects.trim.wave
    handles = (wave.start, wave.end)
    y = wave.height() // 2
    right = Qt.MouseButton.RightButton
    QTest.mousePress(wave, right, Qt.KeyboardModifier.NoModifier, QPoint(300, y))
    QTest.mouseMove(wave, QPoint(100, y))
    QTest.mouseRelease(wave, right, Qt.KeyboardModifier.NoModifier, QPoint(100, y))
    assert not wave.zoomed() and (wave.start, wave.end) == handles
    for _ in range(2):
        d.adv.btn_in.click()
    before = wave.view
    QTest.mousePress(wave, right, Qt.KeyboardModifier.NoModifier, QPoint(300, y))
    QTest.mouseMove(wave, QPoint(100, y))                    # dragged left: on to later
    QTest.mouseRelease(wave, right, Qt.KeyboardModifier.NoModifier, QPoint(100, y))
    assert wave.view[0] > before[0]
    assert abs((wave.view[1] - wave.view[0]) - (before[1] - before[0])) < 1e-6
    assert (wave.start, wave.end) == handles
    d.close()


def test_another_sound_in_advanced_keeps_the_big_trim(window):  # noqa: F811
    d = _dialog(window, advanced=True)
    d.show()
    d.load(window.meta("s1"))
    trim = d.effects.trim
    assert d.adv.trim_box.indexOf(trim) >= 0 and trim.wave.big
    d.adv.switch.simple.click()
    assert d.effects.trim_box.layout().indexOf(trim) >= 0 and not trim.wave.big
    d.close()


def test_zoomed_columns_stop_at_the_view(window):  # noqa: F811
    """The last column was the loudest of the whole rest of the sound when zoomed in."""
    import numpy as np
    from soundboard.features.sounds.editor.waveform import Waveform
    fine = np.zeros(1000, np.float32)
    fine[900:] = 1.0                                   # loud only near the end
    w = Waveform([], 10.0)
    w.set_big(True)
    w.set_fine(fine)
    w.view = (0.0, 5.0)                                # the quiet first half
    assert w._columns(50).max() == 0.0
    w.view = (0.0, 10.0)
    assert w._columns(50)[-1] == 1.0


def test_live_controls_knobs_show_and_edit_the_sounds_live_stage(window):  # noqa: F811
    """Live controls' knobs in Advanced's Effects column: a pad saved from Live controls
    shows its knobs (stages merged), opening it changes nothing, and a knob moved makes
    them one stage, keeping the volume they were saved with."""
    m = window.meta("s0")
    m.fx = {"live": [{"bass": 6.0, "volume": 200.0}, {"bass": 3.0, "reverb": 0.4}]}
    d = EditDialog(m, window.hotkeys, lambda *a: None, window, advanced=True)
    d.show()
    eff = d.effects
    before = eff.fx()
    assert eff.knobs["bass"].value() == 9.0 and abs(eff.knobs["reverb"].value() - 0.4) < 1e-6
    assert eff.fx() == before
    eff.knobs["echo"].set_value(0.5)
    eff.knobs["echo"].changed.emit()
    assert eff.fx()["live"] == [{"bass": 9.0, "reverb": 0.4, "echo": 0.5, "volume": 200.0}]
    d.adv.switch.simple.click()
    assert eff.knobs["echo"].isVisibleTo(d)             # Simple: the same knobs
    d.close()


def test_a_preset_saves_what_live_controls_saves(window):  # noqa: F811
    """Nightcore in Advanced is Nightcore in Live controls: what a pad saved from Live
    controls with it on plays (here as tape, a plain resample), and clicked again it's
    gone."""
    from engine.dsp import liveknobs, soundfx
    m = window.meta("s0")
    m.fx = {}
    d = EditDialog(m, window.hotkeys, lambda *a: None, window, advanced=True)
    d.show()
    eff = d.effects
    b = eff.fx_presets["Nightcore"]
    b.click()
    assert b.isChecked() and not eff.keep.isChecked()
    p = liveknobs.PRESETS["Nightcore"]
    live, _capped = soundfx.with_live({}, *liveknobs.tuning(p), liveknobs.clean(p))
    got = eff.fx()
    assert got["live"] == live["live"] and got["speed"] == live["speed"]

    def ratio(f):   # how far up it ends (pitch and speed together): the same sound
        return 2 ** (f["pitch"] / 12) * (f["speed"] if f["tape"] else 1)
    assert abs(ratio(got) - ratio(live)) < 1e-3
    assert eff.pitch_note.isVisibleTo(eff.trim_page)    # +4.5 st from the speed
    b.click()
    assert not b.isChecked() and eff.fx() == {}
    d.close()


def test_speed_and_volume_quick_buttons(window):  # noqa: F811
    """Live controls' quick buttons: speeds under Speed, volumes under Volume (the
    pad's volume), in both views."""
    d = _dialog(window, advanced=True)
    d.show()
    eff = d.effects
    speeds = {b.text(): b for b in eff.panel.speed_quick.findChildren(QPushButton)}
    speeds["0.75x"].click()
    assert eff.fx()["speed"] == 0.75
    vols = {b.text(): b for b in eff.panel.volume_quick.findChildren(QPushButton)}
    vols["150%"].click()
    assert d.vol.value() == 150
    d.vol.setValue(80)
    assert eff.volume.value() == 80
    eff.keep.setChecked(False)
    assert eff.fx()["tape"] is True                     # keep pitch off = tape
    d.adv.switch.simple.click()   # Simple shows them too, in its Speed & loudness card
    assert all(w.isVisibleTo(d) for w in (eff.panel.speed_quick, eff.volume,
                                            eff.panel.volume_quick))
    d.close()


def test_the_preset_box_counts_the_knobs(window):  # noqa: F811
    """A knob up isn't "None (original)", and picking a preset (or its Reset) takes the
    knobs back off: back to plain in one click."""
    m = window.meta("s0")
    m.fx = {}
    d = EditDialog(m, window.hotkeys, lambda *a: None, window, advanced=True)
    d.show()
    eff = d.effects
    first = eff.preset.currentData()
    eff.knobs["reverb"].set_value(0.5)
    eff.knobs["reverb"].changed.emit()
    assert eff.preset.currentData() != first
    eff.preset.setCurrentIndex(0)
    assert eff.fx() == {} and eff.knobs["reverb"].value() == 0
    d.close()


def test_an_effect_on_doesnt_move_the_panel(window):  # noqa: F811
    """The "Effects: ..." line under the sections keeps its room while empty: switching
    an effect on showed it, the panel lost its height and its scroll bar flashed."""
    m = window.meta("s0")
    m.fx = {}
    d = EditDialog(m, window.hotkeys, lambda *a: None, window, advanced=True)
    d.show()
    d.setFixedSize(1500, 1000)
    QApplication.processEvents()
    s = d.adv._scrolls[1]
    high = s.viewport().height()
    d.effects.fx_presets["Nightcore"].click()
    QApplication.processEvents()
    assert abs(s.viewport().height() - high) <= 1
    d.close()


def test_simple_shows_whats_on_and_takes_it_off(window):  # noqa: F811
    """Simple's summary: a chip for each thing on, set here, in Advanced or by Live
    controls; its × takes just that off. Nothing on says so."""
    m = window.meta("s0")
    m.fx = {"speed": 1.2, "gain_db": 3.0, "effects": {"echo": {"on": True}},
            "live": [{"bass": 6.0}]}
    d = EditDialog(m, window.hotkeys, lambda *a: None, window)
    d.show()
    chips = {b.text().rsplit("  ", 1)[0]: b for b in d.summary.chips}
    assert set(chips) == {"1.2x", "Bass +6 dB", "Boost +3 dB", "Echo"}
    chips["Echo"].click()
    assert "echo" not in d.effects.fx()["effects"] and d.effects.fx()["gain_db"] == 3.0
    for _ in range(len(d.summary.chips)):
        d.summary.chips[0].click()
    assert d.effects.fx() == {} and not d.summary.chips and d.summary.none.isVisibleTo(d)
    d.close()


def test_live_controls_and_edit_sound_build_the_same_panel(window):  # noqa: F811
    """One set of sliders, knobs and presets for both (soundpanel): they can't drift."""
    from soundboard.features.effects.soundpanel import SoundPanel
    d = _dialog(window)
    assert isinstance(d.effects.panel, SoundPanel)
    assert isinstance(window.speed_btn.panel, SoundPanel)
    assert list(d.effects.knobs) == list(window.speed_btn.fx)
    assert list(d.effects.fx_presets) == list(window.speed_btn.fx_presets)
    d.close()


def test_joined_splices_show_in_the_summary(window):  # noqa: F811
    """Splices played back to back are on the sound too: a chip, whose × plays it whole
    again. Plain cuts go; splices with settings of their own stay marked."""
    m = window.meta("s0")
    for parts, kept in (([], 0), ([{"speed": 1.5}, {}], 2)):
        m.fx = {"splices": [[0.0, 0.05], [0.05, 0.1]], "joined": True,   # (0.05 s at least)
                "parts": parts}
        d = EditDialog(m, window.hotkeys, lambda *a: None, window)
        d.show()
        chips = {b.text().rsplit("  ", 1)[0]: b for b in d.summary.chips}
        assert "Splices 2" in chips
        chips["Splices 2"].click()
        f = d.effects.fx()
        assert not f.get("joined") and len(f.get("splices") or []) == kept
        d.close()


def test_edit_sound_is_laid_out_before_its_first_paint(window):  # noqa: F811
    """The page grows once its cards show; the scroll area used to catch up a pass
    later, and the first frames on screen had every row squeezed (the name box half
    shut, the trim's Start row over the waveform)."""
    window.themectl.apply_theme("Light")   # (the app's style sheet, as the app has it)
    for _ in range(20):
        QApplication.processEvents()
    d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: None, window)
    d.resize(560, 640)
    d.show()
    QApplication.processEvents()   # one pass: what the first paint gets
    page = d.simple.widget()
    assert page.height() >= page.minimumSizeHint().height()
    assert d.name.height() >= d.name.minimumSizeHint().height()
    assert d.hk_btn.height() >= d.hk_btn.minimumSizeHint().height()
    d.close()


def test_applying_the_effects_grows_the_window_for_its_bar(window):  # noqa: F811
    """After Save, the bar's box (taller than the buttons it stands in for) squeezed a
    short window below what it needs: the Start / End row sat on the
    waveform's bottom edge. The window grows for it, and gives the room back after."""
    d = _dialog(window, advanced=True)
    d.show()
    QApplication.processEvents()   # (it grows for its columns once it's laid out)
    d.resize(d.width(), ADV_MIN_H)
    QApplication.processEvents()
    h = d.height()
    d.show_render(0.4, "40%", True)
    QApplication.processEvents()
    assert d.height() >= d.minimumSizeHint().height() and d.height() > h
    d.show_render(None)
    QApplication.processEvents()
    assert d.height() == h
    d.close()


def test_undo_and_redo_are_lit_only_with_a_step_to_take(window):  # noqa: F811
    """Nothing changed: both grey. A change: Undo. Undone: Redo, and the Undo just
    clicked keeps the keyboard focus (greyed, not disabled)."""
    from soundboard.ui.kit import busy
    d = _dialog(window)
    d.show()
    d.set_advanced(True)
    QApplication.processEvents()
    u, r = d.adv.btn_undo, d.adv.btn_redo
    assert not u.isEnabled() and not r.isEnabled()
    d.fade_in.setValue(d.fade_in.value() + 100)
    assert u.isEnabled() and not busy.is_busy(u)   # (still settling: one step to undo)
    d._flush()
    assert u.isEnabled() and not r.isEnabled()
    u.setFocus()
    u.click()
    QApplication.processEvents()
    assert r.isEnabled()
    assert u.hasFocus() and busy.is_busy(u)        # nothing more to undo, focus kept
    d.redo()
    assert not busy.is_busy(u) and u.isEnabled() and not r.isEnabled()
    d.close()


def test_dragging_the_waveform_moves_nothing_else(window, qapp, monkeypatch):  # noqa: F811
    """The start, the end, a splice and a selection dragged in Edit sound, with the
    sound playing (its progress line comes and goes): every other part stays put."""
    import numpy as np
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QWidget

    from soundboard.features.sounds.editor import effectspanel
    from soundboard.features.sounds.editor import editadvanced
    peaks = np.full(1200, 0.5, np.float32)
    for mod in (effectspanel, editadvanced):
        monkeypatch.setattr(mod, "original_peaks", lambda *a, **k: (peaks, 232.85))
    monkeypatch.setattr(effectspanel, "original_length", lambda *a, **k: 232.85)
    d = window.editctl.edit("s0")
    d.load(window.meta("s0"))
    trim = d.effects.trim
    wave = trim.wave
    swapped = {trim.range_label, trim.cancel_range}   # (they share one spot)

    def places():
        qapp.processEvents()
        return {w: (w.mapTo(d, QPoint(0, 0)), w.size()) for w in d.findChildren(QWidget)
                if w.isVisibleTo(d) and w.window() is d and w not in swapped}

    def send(kind, x, down=True):
        at = QPointF(x, wave.height() * 0.8)
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        qapp.sendEvent(wave, QMouseEvent(
            kind, at, wave.mapToGlobal(at), none if kind == QEvent.Type.MouseMove else left,
            left if down else none, Qt.KeyboardModifier.NoModifier))

    # (Simple at 760: a trim's chip is about twice as wide in the font tests have)
    for advanced, width in ((True, 1320), (True, 860), (False, 760)):
        d.set_advanced(advanced)
        d.resize(width, 880)
        for x0, x1 in ((0.0, 0.45), (1.0, 0.6), (0.5, 0.55)):
            trim.set_values(0, 0, True)
            wave.clear_range()
            d.show_live(None)
            for _i in range(5):
                before = places()
            send(QEvent.Type.MouseButtonPress, wave._x(wave.length * x0))
            for k in range(1, 13):
                at = x0 + (x1 - x0) * k / 12
                send(QEvent.Type.MouseMove, wave._x(wave.length * at))
                if k in (3, 8):
                    d.show_live(0.37)
                elif k in (5, 10):
                    d.show_live(None, "✓ The playing sound has your changes.")
                now = places()
                assert trim.times.geometry().height() == trim.times.heightForWidth(
                    trim.times.geometry().width())   # (Keep all was cut off below it)
                moved = [w for w in before if w in now and now[w] != before[w]]
                assert not moved, (advanced, width, x0, k, [
                    (w.objectName() or type(w).__name__, before[w], now[w]) for w in moved])
            send(QEvent.Type.MouseButtonRelease, wave._x(wave.length * x1), False)
    d.reject()


def test_a_window_that_scrolls_on_a_small_screen_opens_again(window, qapp):  # noqa: F811
    """On a small screen the window's content goes in a scroll area, its layout with it:
    closed and opened on a sound again, it still works out its effects line's room."""
    from soundboard.ui.kit.layout import fit
    window.cfg.edit_advanced = True
    d = window.editctl.edit("s0")
    fit.scroll_inside(d, d.layout())
    d.reject()
    again = window.editctl.edit("s1")
    assert again is d and again.fx_note.minimumHeight() > 0
    again.reject()


def test_advanced_is_painted_where_it_stays(window, qapp, monkeypatch):  # noqa: F811
    """Picking Advanced (or opening in it) draws the waveform row once, in its place: the
    sections were laid out in one column, painted, then in two, which moved the row."""
    from PySide6.QtCore import QRect
    from soundboard.ui.kit.layout import fit
    from soundboard.features.sounds.editor.waveform import Waveform
    monkeypatch.setattr(fit, "screen_room", lambda *a: QRect(0, 0, 1920, 1040))
    painted = []
    real = Waveform.paintEvent

    def paint(self, e):
        painted.append((self.mapTo(self.window(), QPoint(0, 0)).toTuple(),
                        self.size().toTuple()))
        real(self, e)
    monkeypatch.setattr(Waveform, "paintEvent", paint)

    def places(go):
        painted.clear()
        go()
        QTest.qWait(80)
        assert painted
        return set(painted)

    d = _dialog(window)
    d.show()
    QTest.qWait(50)
    for _round in range(2):
        assert len(places(d.switch.advanced.click)) == 1
        assert d.width() > 900 and d.effects._two_cols
        row = d.adv.editor.geometry()
        for key in editadvanced.SECTIONS:   # no section moves it either, seen first or not
            d.adv.show_section(key)
            QTest.qWait(20)
            assert d.adv.editor.geometry() == row, key
        d.adv._fit_body()
        QTest.qWait(20)
        assert d.adv.editor.geometry() == row
        d.adv.show_section("effects")
        assert len(places(d.adv.switch.simple.click)) == 1
    d.reject()
    d2 = _dialog(window, advanced=True)
    assert len(places(d2.show)) == 1
    d2.reject()


def test_a_touchpad_zooms_the_wave_as_far_as_a_wheel(window):  # noqa: F811
    """A touchpad sends a notch as a dozen small steps: each used to zoom a whole notch."""
    d = _dialog(window, advanced=True)
    d.show()
    QApplication.processEvents()
    wave = d.effects.trim.wave

    def span(*turns):
        wave.view = (0.0, wave._view_len())
        for dy in turns:
            c = QPointF(wave.rect().center())
            QApplication.sendEvent(wave, QWheelEvent(
                c, wave.mapToGlobal(c), QPoint(), QPoint(0, dy), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        return wave.view[1] - wave.view[0]

    notch = span(120)
    assert notch < wave._view_len() and not d.isHidden()
    assert abs(span(*[10] * 12) - notch) < 1e-6
    assert wave.takes_middle(), "zoomed in: the middle button drags the wave"
    d.close()
