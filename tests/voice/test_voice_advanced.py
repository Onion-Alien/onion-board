"""The voice workspace edits the same settings as Simple, and optional finishing DSP."""
import random

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from engine.dsp import voicefx
from soundboard.features.effects.effectrow import CALLERS
from soundboard.features.voice.effects.voiceadvanced import _key
from soundboard.features.voice.effects.voicefxpanel import VoiceFxPanel


@pytest.fixture
def fx(qapp):
    p = VoiceFxPanel({})
    yield p
    p.dlg.close()
    p.deleteLater()
    qapp.processEvents()


def tile(a, etype):
    return next(t for t in a.tiles if t.etype == etype)


def add(fx, etype):
    """Advanced, the effect found in the library and its tile clicked."""
    fx.editor_modes.setCurrentIndex(1)
    a = fx.advanced_editor
    a.search.setText(voicefx.REGISTRY[etype].name)
    tile(a, etype).click()
    return a


def test_simple_and_advanced_share_edits_and_undo(fx, qapp):
    fx.pick("Robot")
    a = add(fx, "echo")
    a.controls["delay"][1].setValue(420)
    assert fx.rows["echo"].state()["delay"] == pytest.approx(420)
    QTest.qWait(450)
    snapshot = fx.spec()["effects"]
    fx.editor_modes.setCurrentIndex(1)
    fx.editor_modes.setCurrentIndex(0)
    assert fx.spec()["effects"] == snapshot
    fx.undo()
    qapp.processEvents()
    assert not fx.rows["echo"].chk.isChecked()
    fx.redo()
    qapp.processEvents()
    assert fx.rows["echo"].state()["delay"] == pytest.approx(420)


def test_search_remove_recipes_and_locks(fx, qapp):
    a = add(fx, "echo")
    a.recipe.setCurrentIndex(1)
    assert fx.rows["echo"].state()["mix"] == pytest.approx(.15)
    a.lock.setChecked(True)
    saved = fx.rows["echo"].state()
    fx.randomize(random.Random(4))
    assert fx.rows["echo"].state() == saved
    a._remove()
    qapp.processEvents()
    assert not fx.rows["echo"].chk.isChecked()
    a.search.setText("nothing matches this")
    assert not a.tiles and a.no_match.isVisibleTo(a) and a.btn_clear.isVisibleTo(a)
    a.category.setCurrentIndex(1)
    a.btn_clear.click()   # back to the whole library, the voice as it was
    assert a.search.text() == "" and a.category.currentIndex() == 0
    assert len(a.tiles) == len(a._eligible()) and not a.no_match.isVisibleTo(a)


def test_original_comparison_is_only_for_testing(fx):
    fx.pick("Robot")
    saved = fx.spec()["effects"]
    fx.btn_compare.click()
    assert fx.btn_test.isChecked()
    assert fx.chain_spec()["effects"] == {}
    assert fx.spec()["effects"] == saved
    fx.btn_test.click()
    assert not fx.btn_compare.isChecked()
    assert fx.chain_spec()["effects"] == saved


def test_every_effect_exposes_its_parameters_and_external_edits_stay_in_sync(fx):
    a = fx.advanced_editor
    for simple in (True, False):
        fx.editor_modes.setCurrentIndex(0 if simple else 1)
        for t, row in a.rows.items():
            a.selected = t
            a.sync()
            if t == "backdrop":   # its own card's settings (sounds from the board)
                assert a._borrowed is row and row.body.parent() is not row
                continue
            assert set(a.controls) == {q.key for q in row.cls.params}
    a.selected = "echo"
    a.sync()
    fx.rows["echo"].load({"on": True, "delay": 600})
    a.sync()
    assert a.controls["delay"][1].value() == 600


def test_harmony_only_shows_controls_for_the_configured_voices(fx):
    a = add(fx, "harmony")
    a.controls["voices"][1].setValue(2)
    a.sync()
    assert a.controls["third"][0].isHidden()
    assert a.controls["fourth"][0].isHidden()
    a.controls["voices"][1].setValue(4)
    a.sync()
    assert not a.controls["third"][0].isHidden()
    assert not a.controls["fourth"][0].isHidden()


def test_mouse_and_keyboard_editing_in_the_visible_workspace(fx, qapp):
    fx.dlg.resize(1240, 820)
    fx.dlg.show()
    QTest.mouseClick(fx.editor_modes, Qt.MouseButton.LeftButton,
                     pos=fx.editor_modes.tabRect(1).center())
    qapp.processEvents()
    a = fx.advanced_editor
    a.search.setFocus()
    QTest.keyClicks(a.search, "echo")
    qapp.processEvents()
    QTest.mouseClick(tile(a, "echo"), Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert fx.rows["echo"].chk.isChecked()
    number = a.controls["delay"][1]
    number.setFocus()
    number.selectAll()
    QTest.keyClicks(number, "420")
    QTest.keyClick(number, Qt.Key.Key_Return)
    qapp.processEvents()
    assert fx.rows["echo"].state()["delay"] == 420
    assert fx.dlg.isVisible()


def test_processing_order_is_numbered_and_selecting_a_row_edits_it(fx, qapp):
    a = fx.advanced_editor
    for effect in ("echo", "pitch", "voice_output"):
        add(fx, effect)
    fx.mix_in("Demon")
    fx._mix["order"] = ["echo", "pitch"]
    a.sync()
    keys = [a.active.item(i).data(Qt.ItemDataRole.UserRole) for i in range(a.active.count())]
    assert keys[:3] == ["fx|echo", "fx|pitch", "fx|voice_output"] and keys[3] == "layer|0"
    assert a.active.item(0).text().startswith("1 · ")
    a.active.setCurrentRow(0)
    assert a.selected == "echo" and a.layer is None
    a.enabled.click()
    assert not fx.rows["echo"].chk.isChecked()
    QTest.qWait(300)   # (the switch's slide restyles it a few times first)
    assert a.active.item(0).text().endswith("Off")   # still listed while it's picked
    fx.editor_modes.setCurrentIndex(0)   # Simple: the same rows, no numbers
    assert a.active.item(0).text() == "Echo · Off" and a.selected == "echo"


def test_add_target_and_visible_remove_actions_edit_the_intended_voice(fx, qapp):
    a = fx.advanced_editor
    fx.editor_modes.setCurrentIndex(1)
    fx.dlg.resize(560, 740)
    fx.dlg.show()
    qapp.processEvents()
    fx.mix_in("Demon")
    assert a.destination.isVisibleTo(a) and a.target.currentIndex() == 0
    a.search.setText("echo")
    QTest.mouseClick(tile(a, "echo"), Qt.MouseButton.LeftButton)
    assert fx.rows["echo"].chk.isChecked()
    assert "echo" not in fx.layers()[0]["effects"]
    a.target.setCurrentIndex(1)   # into the voice mixed in, picked on purpose
    new = next(t for t in ("wah", "flanger", "glitch", "chorus")
               if t not in fx.layers()[0]["effects"])
    a.search.setText(voicefx.REGISTRY[new].name)
    QTest.mouseClick(tile(a, new), Qt.MouseButton.LeftButton)
    assert new in fx.layers()[0]["effects"] and not fx.rows[new].chk.isChecked()
    assert a.layer == 0 and a.layer_fx == new
    qapp.processEvents()
    assert a.settings_remove is not None and a.settings_remove.isVisible()
    QTest.mouseClick(a.settings_remove, Qt.MouseButton.LeftButton)
    assert new not in fx.layers()[0]["effects"]
    a._select(("fx", "echo"))
    a.sync()
    QTest.mouseClick(a.settings_remove, Qt.MouseButton.LeftButton)
    assert not fx.rows["echo"].chk.isChecked()

    a._select(("layer", 0))
    a.sync()
    assert a.settings_remove is not None and a.settings_remove.isVisible()
    QTest.mouseClick(a.settings_remove, Qt.MouseButton.LeftButton)
    assert fx.layers() == [] and not a.destination.isVisibleTo(a)
    fx.undo()
    qapp.processEvents()
    assert len(fx.layers()) == 1


@pytest.mark.parametrize("width", [440, 640, 1000, 1240, 1700])
def test_workspace_has_card_padding_row_gaps_and_scrollbar_gutters(fx, qapp, width):
    from uicheck import assert_breathing_room

    a = fx.advanced_editor
    for row in a.rows.values():
        row.load({"on": True})
    a.selected = "voice_eq"
    a.sync()
    for mode in (0, 1):
        fx.editor_modes.setCurrentIndex(mode)
        fx.dlg.resize(width, 820)
        fx.dlg.show()
        qapp.processEvents()
        assert_breathing_room(a)
        page = a.page_scroll
        bar = page.verticalScrollBar()
        assert bar.isVisible() and not page.horizontalScrollBar().isVisible()
        # the page's content keeps 8 px off its scroll bar
        assert bar.mapTo(page, QPoint()).x() - page.viewport().geometry().right() >= 8
        view = a.active
        item, second = view.visualItemRect(view.item(0)), view.visualItemRect(view.item(1))
        assert second.top() - item.bottom() - 1 >= 4
        assert not view.verticalScrollBar().isVisible()   # as tall as its rows
        # side by side while there's room, the list above the settings when narrow
        beside = a.list_card.geometry().top() == a.settings_card.geometry().top()
        assert beside == (width >= 1000)


def test_effect_rows_grow_for_long_names(fx, qapp):
    a = add(fx, "echo")
    fx.dlg.resize(1240, 820)
    fx.dlg.show()
    qapp.processEvents()
    view = a.active
    first = view.item(0)
    first.setText("An exceptionally long custom effect name that wraps onto several lines")
    view.doItemsLayout()
    qapp.processEvents()
    assert view.visualItemRect(first).height() > 36


def test_scrollbar_gutter_follows_right_to_left_layout(fx, qapp):
    a = add(fx, "voice_eq")
    a.search.clear()
    fx.dlg.resize(1240, 760)
    fx.dlg.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    fx.dlg.show()
    qapp.processEvents()
    scroll = a.page_scroll
    bar = scroll.verticalScrollBar()
    assert bar.isVisible()
    control = a.controls["freq1"][0]
    assert control.mapTo(scroll, QPoint()).x() - (
        bar.mapTo(scroll, QPoint()).x() + bar.width()) >= 8


@pytest.mark.parametrize("rate", [8000, 16000, 48000])
def test_finishing_eq_is_flat_at_defaults_and_boosts_selected_band(rate):
    from engine.dsp.voicefx.builtin.advanced import VoiceEqualizer
    x = (.05 * np.sin(2 * np.pi * 1000 * np.arange(rate) / rate)).astype(np.float32)
    assert np.array_equal(VoiceEqualizer(rate).run(x, rate), x)
    eq = VoiceEqualizer(rate, {"freq2": 1000, "gain2": 6})
    y = np.concatenate([eq.run(x[i:i + 160], rate) for i in range(0, len(x), 160)])
    assert np.isfinite(y).all()
    assert np.sqrt(np.mean(y[-rate // 2:] ** 2)) > np.sqrt(np.mean(x ** 2)) * 1.8


@pytest.mark.parametrize("mix", [0, .5, 1])
def test_blend_and_output_apply_to_live_audio_and_render(mix):
    chain = voicefx.VoiceChain()
    chain.configure({"enabled": True, "effects": {
        "voice_output": {"on": True, "mix": mix, "level": -6}}})
    x = np.full((960, 2), .1, np.float32)
    expected = x * 10 ** (-6 / 20)
    assert np.allclose(chain.process(x, 48000), expected)
    assert np.allclose(chain.render(x[:, 0], 48000), expected[:, 0])


def test_new_controls_roundtrip_through_voice_share_codes(fx):
    from soundboard.voices import savedvoices
    a = add(fx, "voice_eq")
    a.controls["gain2"][1].setValue(4)
    effects = fx.spec()["effects"]
    clean = voicefx.clean_spec({"effects": effects})["effects"]
    assert clean["voice_eq"]["gain2"] == 4
    code = savedvoices.pack_code({"name": "Example", "effects": clean})
    _version, result = savedvoices.unpack_code(code)
    assert result["effects"]["voice_eq"]["gain2"] == 4


def test_blend_interpolates_the_effected_voice_and_aligns_delayed_dry(monkeypatch):
    class Delayed(voicefx.Effect):
        type = "test.delayed"
        name = "Delayed"

        def __init__(self, rate, values=None):
            super().__init__(rate, values)
            self.held = np.zeros(7, np.float32)

        def run(self, x, rate):
            joined = np.concatenate((self.held, x))
            self.held = joined[-7:].copy()
            return joined[:len(x)] * 2

        def latency(self):
            return 7 / self.rate

    monkeypatch.setitem(voicefx.REGISTRY, Delayed.type, Delayed)
    x = np.linspace(-.1, .1, 75, dtype=np.float32)
    for mix in (0, .5, 1):
        chain = voicefx.VoiceChain()
        chain.configure({"enabled": True, "effects": {
            Delayed.type: {"on": True},
            "voice_output": {"on": True, "mix": mix}}})
        mono = np.concatenate([chain.run_mono(x[i:i + 5], 48000)
                               for i in range(0, len(x), 5)])
        assert np.allclose(mono[7:], x[:-7] * (1 + mix))
        assert np.allclose(chain.render(x, 48000, block=5), x * (1 + mix))


def test_switching_modes_keeps_the_window_the_effect_and_its_values(fx, qapp):
    """Simple and Advanced are one editor: switching never resizes the window, never
    loses the effect that's picked or a value set under More settings, and is no Undo
    step."""
    fx.pick("Robot")
    fx.dlg.resize(900, 760)
    fx.dlg.show()
    qapp.processEvents()
    size = fx.dlg.size()
    a = fx.advanced_editor
    a._select(("fx", "pitch"))
    fx.rows["pitch"].chk.setChecked(True)
    a.sync()
    q = voicefx.REGISTRY["pitch"].params[-1]
    assert a.more_pill is not None and a.more_box.isHidden()
    a.more_pill.click()
    assert a.more_box.isVisibleTo(a)
    a.controls[q.key][0].set_value(q.hi)
    a.controls[q.key][0].changed.emit()
    QTest.qWait(450)
    fx._flush()
    steps = len(fx._history)
    fx.editor_modes.setCurrentIndex(1)
    qapp.processEvents()
    assert fx.dlg.size() == size and a.selected == "pitch"
    assert fx.rows["pitch"].state()[q.key] == pytest.approx(q.hi)
    assert a.controls[q.key][1] is not None   # Advanced: a box for the exact number
    fx.editor_modes.setCurrentIndex(0)
    qapp.processEvents()
    assert a.more_box.isVisibleTo(a)   # still open where you left it
    fx._flush()
    assert len(fx._history) == steps   # browsing and switching are no Undo step


def test_mixed_in_voice_shows_as_a_layer_you_can_turn_down_and_remove(fx, qapp):
    fx.editor_modes.setCurrentIndex(1)
    fx.pick("Robot")
    fx.mix_in("Demon")
    a = fx.advanced_editor
    a.sync()
    keys = [a.active.item(i).data(Qt.ItemDataRole.UserRole) for i in range(a.active.count())]
    assert "layer|0" in keys and any(k.startswith("lfx|0|") for k in keys)
    assert a.layer == 0 and not a.layer_fx   # just mixed in: its settings are showing
    a.controls["amount"][1].setValue(40)
    assert fx.layers()[0]["amount"] == pytest.approx(.4)
    a.enabled.setChecked(False)
    assert fx.layers()[0]["on"] is False
    assert "layers" in fx.spec()["effects"]
    a._remove()
    assert fx.layers() == [] and a.layer is None


def test_chips_under_the_buttons_match_the_voices_mixed_in(fx, qapp):
    from PySide6.QtWidgets import QPushButton

    def chips():
        return [b.text() for b in fx.mix_strip.findChildren(QPushButton)
                if b.objectName() == "filterchip"]
    fx.pick("Duck")
    fx.mix_in("Robot")
    fx.mix_in("Demon")
    assert len(chips()) == 2
    xs = [b for b in fx.mix_strip.findChildren(QPushButton) if b.objectName() != "filterchip"]
    xs[-1].click()   # a removed chip is gone at once, never left drawn under the others
    assert len(chips()) == 1 and len(fx.layers()) == 1
    fx.remove_layer(0)
    assert chips() == [] and fx.mix_strip.isHidden()


def test_dragging_a_layers_slider_changes_its_chip_without_remaking_the_lists(fx, qapp):
    from PySide6.QtWidgets import QPushButton
    fx.pick("Robot")
    fx.mix_in("Duck")
    a = fx.advanced_editor
    chip = next(b for b in fx.mix_strip.findChildren(QPushButton)
                if b.objectName() == "filterchip")
    fx.editor_modes.setCurrentIndex(1)
    a.show_layer(0)
    first = a.tiles[0]
    for pct in (80, 60, 40):   # a drag: every step updates the words, nothing is made again
        a.controls["amount"][1].setValue(pct)
        a.sync()
    assert chip.text().endswith("40%") and chip in fx.mix_strip.findChildren(QPushButton)
    assert a.tiles[0] is first
    a.search.setText("echo")   # what it lists changed: made again
    assert a.tiles and a.tiles[0] is not first


def test_removing_a_chip_keeps_advanced_on_the_layer_it_showed(fx, qapp):
    fx.pick("Robot")
    for name in ("Duck", "Demon", "Chipmunk"):
        fx.mix_in(name)
    a = fx.advanced_editor
    a.show_layer(2)
    fx.remove_layer(0)   # one before it: still on Chipmunk, a place up
    assert a.layer == 1 and fx.layer_title(a.layer) == fx.title_of("Chipmunk")
    fx.remove_layer(1)   # the one it showed: none now, never the next one
    assert a.layer is None


def test_the_mic_test_sound_is_made_once():
    from soundboard.features.setup.wizard import testtune
    one, two = testtune.test_tune(), testtune.test_tune()
    assert one is not two and np.array_equal(one, two)   # a copy each time
    assert testtune._made.cache_info().misses <= 1


def test_an_effect_you_have_can_be_added_again_and_edited_there(fx, qapp):
    a = add(fx, "echo")
    a.controls["delay"][1].setValue(200)
    add(fx, "echo")   # again: it plays twice
    assert fx.rows["echo"].state()["delay"] == pytest.approx(200)
    extra = fx.layers()[0]
    assert extra["voice"] == "" and "echo" in extra["effects"]
    assert a.layer == 0 and a.layer_fx == "echo"
    a.controls["delay"][1].setValue(500)
    assert extra["effects"]["echo"]["delay"] == pytest.approx(500)
    assert fx.rows["echo"].state()["delay"] == pytest.approx(200)   # yours is apart
    chain = voicefx.VoiceChain()
    chain.configure(fx.chain_spec() | {"enabled": True})
    chain.process(np.zeros((480, 2), np.float32), 48000)
    assert [e.type for e in chain._effects] == ["echo", "layer1"]


def test_effects_can_be_moved_and_the_chain_follows(fx, qapp):
    add(fx, "echo")
    a = add(fx, "reverb")
    assert a._order()[:2] == ["echo", "reverb"]
    a._move(-1)
    assert a._order()[:2] == ["reverb", "echo"]
    chain = voicefx.VoiceChain()
    chain.configure(fx.spec() | {"enabled": True})
    chain.process(np.zeros((480, 2), np.float32), 48000)
    assert [e.type for e in chain._effects] == ["reverb", "echo"]
    QTest.qWait(450)
    fx.undo()
    assert a._order()[:2] == ["echo", "reverb"]


def test_layers_survive_share_codes_and_old_versions_just_drop_them():
    from soundboard.voices import savedvoices
    effects = {"echo": {"on": True, "delay": 300},
               "layers": {"order": ["echo"], "stack": [
                   {"voice": "Robot", "on": True, "amount": .5,
                    "effects": {"pitch": {"on": True, "semitones": -5}}}]}}
    name, back, notes = savedvoices.read_code(savedvoices.share_code("Mine", effects))
    assert back["layers"]["stack"][0]["effects"]["pitch"]["semitones"] == -5
    assert back["layers"]["stack"][0]["amount"] == .5 and not notes
    # a version without layers reads "layers" as an effect it doesn't know
    old = {t: c for t, c in back.items() if t != "layers"}
    assert voicefx.clean_spec({"effects": old})["effects"] == {"echo": back["echo"]}


def test_a_layer_blends_by_its_amount_lined_up_for_its_delay(monkeypatch):
    class Delayed(voicefx.Effect):
        type = "test.delayed"
        name = "Delayed"

        def __init__(self, rate, values=None):
            super().__init__(rate, values)
            self.held = np.zeros(7, np.float32)

        def run(self, x, rate):
            joined = np.concatenate((self.held, x))
            self.held = joined[-7:].copy()
            return joined[:len(x)] * 2

        def latency(self):
            return 7 / self.rate

    monkeypatch.setitem(voicefx.REGISTRY, Delayed.type, Delayed)
    x = np.linspace(-.1, .1, 75, dtype=np.float32)
    for amount in (0, .5, 1):
        chain = voicefx.VoiceChain()
        chain.configure({"enabled": True, "effects": {"layers": {"stack": [
            {"voice": "", "on": True, "amount": amount,
             "effects": {Delayed.type: {"on": True}}}]}}})
        y = np.concatenate([chain.run_mono(x[i:i + 5], 48000) for i in range(0, len(x), 5)])
        if amount:
            assert np.allclose(y[7:], x[:-7] * (1 + amount))
        else:   # turned all the way down: it isn't there at all (no delay either)
            assert np.allclose(y, x)


def test_library_adds_with_one_click_and_stays_as_it_was(fx, qapp):
    """A tile adds its effect at once and selects it; the search and group stay, so the
    next one is a click away. The library lists every effect there's a row for."""
    a = fx.advanced_editor
    assert {t.etype for t in a.tiles} == set(a._eligible())
    assert "voice_eq" not in a._eligible()   # finishing touches: Advanced's
    i = a.category.findText("Animals")
    a.category.setCurrentIndex(i)
    assert {t.etype for t in a.tiles} <= set(CALLERS) and a.tiles
    a.search.setText("cat")
    tile(a, "cat").click()
    assert fx.rows["cat"].chk.isChecked() and a.selected == "cat"
    assert a.search.text() == "cat" and a.category.currentIndex() == i
    assert a.status.text() == "Added Cat"
    assert tile(a, "cat").accessibleName() == "Add Cat"


def test_a_second_copy_goes_to_extra_effects_and_a_third_says_it_is_there(fx, qapp):
    a = add(fx, "growl")
    a.controls["amount"][1].setValue(30)
    mine = fx.rows["growl"].state()
    tile(a, "growl").click()   # again: a copy of its own, selected, yours untouched
    assert a.layer == 0 and a.layer_fx == "growl" and fx.layers()[0]["voice"] == ""
    assert fx.rows["growl"].state() == mine
    assert a.status.text() == "Added Monster growl"
    a.target.setCurrentIndex(0)
    tile(a, "growl").click()   # a third: that copy is already there; shown, not added
    assert len(fx.layers()) == 1 and list(fx.layers()[0]["effects"]) == ["growl"]
    assert "already in" in a.status.text() and a.layer_fx == "growl"


def test_simple_shows_two_settings_and_the_rest_under_more_settings(fx, qapp):
    a = fx.advanced_editor
    fx.pick("Robot")
    a._select(("fx", "pitch"))
    fx.rows["pitch"].chk.setChecked(True)
    a.sync()
    params = voicefx.REGISTRY["pitch"].params
    assert a.more_pill.text() == f"More settings ({len(params) - 2})"
    shown = [k for k, (c, _n) in a.controls.items() if not a.more_box.isAncestorOf(c)]
    assert shown == [q.key for q in params[:2]]
    a._select(("fx", "echo"))
    fx.rows["echo"].chk.setChecked(True)
    a.sync()
    if len(voicefx.REGISTRY["echo"].params) <= 2:
        assert a.more_pill is None


def test_removing_selects_a_neighbour_and_the_last_leaves_the_library_reachable(fx, qapp):
    a = fx.advanced_editor
    fx.editor_modes.setCurrentIndex(1)
    for t in ("echo", "reverb", "chorus"):
        add(fx, t)
    a._select(("fx", "reverb"))
    a.sync()
    order = a._order()
    i = order.index("reverb")
    after = order[i + 1] if i + 1 < len(order) else order[i - 1]
    a._remove()
    assert a.selected == after and a.status.text() == "Removed Reverb"
    assert a.active.currentItem().data(Qt.ItemDataRole.UserRole) == f"fx|{after}"
    for row in fx.rows.values():
        row.chk.setChecked(False)
    a.selected = ""
    a.sync()
    assert a.active.count() == 0 and a.empty.isVisibleTo(a)
    a.open_library(False)
    assert a.btn_library.text() == "Add effect" and a.btn_library.isVisibleTo(a)
    a.btn_library.click()
    assert a.library.isVisibleTo(a)


def test_undo_of_an_added_effect_takes_it_off_the_list(fx, qapp):
    def listed():
        return ([a.active.item(i).text() for i in range(a.active.count())],
                a.count.text())
    fx.pick("Robot")
    a = fx.advanced_editor
    fx.editor_modes.setCurrentIndex(1)
    before = listed()
    add(fx, "echo")
    added = listed()
    assert any("Echo" in t for t in added[0]) and len(added[0]) == len(before[0]) + 1
    QTest.qWait(450)
    fx.undo()
    qapp.processEvents()
    assert listed() == before   # not still there as "Echo · Off"
    assert a._current() in [_key(a.active.item(i)) for i in range(a.active.count())]
    fx.redo()
    qapp.processEvents()
    assert listed() == added
    fx.undo()
    fx.undo()   # (nothing before it: stays as it was)
    qapp.processEvents()
    assert listed() == before
    fx.redo()
    a._select(("fx", "echo"))
    a.sync()
    a._remove()
    qapp.processEvents()
    assert listed() == before
    fx.undo()
    qapp.processEvents()
    assert listed() == added
