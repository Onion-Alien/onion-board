"""The Autoplay tab: what's saved, when the next sound comes, and the rules."""
from datetime import datetime

import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from autoplay_board import board  # noqa: F401
from soundboard.sounds.library import Config
from soundboard.features.autoplay import model, picture, runner
from soundboard.features.autoplay.model import Autoplay


def add(w, **kw):
    a = Autoplay("Test", everything=True, when="same", gap=10)
    for k, v in kw.items():
        setattr(a, k, v)
    w.autoplay.add(a)
    return a


def due(w, a):
    """Its moment comes: one tick, and the sound it picked is read in."""
    a.due = True
    w.autoplay.run.tick()
    if a.now:
        sounds(w, a)


def sounds(w, a):
    until(lambda: (w.autoplay.run.tick(), a.now and a.now in w.engine.playing())[1])


def until(cond):
    for _ in range(300):
        if cond():
            return
        QTest.qWait(10)
    raise AssertionError("never happened")


def press(w, sid):
    w.playctl.play(sid, now=True)
    until(lambda: sid in w.engine.playing())


def test_settings_survive_and_damaged_ones_dont_hurt():
    a = model.preset("silence")
    a.picks, a.rules["hours"], a.running = ["Memes / Loud"], ["22:00", "02:00"], True
    b = Autoplay.from_raw(a.to_raw())
    assert b.to_raw() == a.to_raw() and not b.running
    assert Autoplay.from_raw("x") is None and Autoplay.from_raw({}) is None
    c = Autoplay.from_raw({"name": "x", "when": ["bad"], "lo": -4, "hi": "9", "times": ["25:00", 3],
                           "days": [9, 1], "picks": [1, "Memes"], "event": {},
                           "rules": {"count": 0, "busy": [], "new": 1, "hours": ["a", "b"]}})
    assert (c.when, c.lo, c.hi, c.times, c.days, c.picks) == ("random", 1, 20, [], [1], ["Memes"])
    assert c.rules == {"busy": "wait"} and c.event == "game"


def test_next_set_time():
    a = Autoplay("x", when="times", times=["18:00", "09:30"], days=[0, 1, 2, 3, 4])
    friday = datetime(2026, 1, 2, 10, 0)
    assert a.next_time(friday) == datetime(2026, 1, 2, 18, 0)
    assert a.next_time(datetime(2026, 1, 2, 18, 0)) == datetime(2026, 1, 5, 9, 30)
    a.days = [4]   # only today, and its times are over: next week
    assert a.next_time(datetime(2026, 1, 2, 19, 0)) == datetime(2026, 1, 9, 9, 30)


@pytest.mark.parametrize("hours, at, ok", [
    (("18:00", "23:00"), 18, True), (("18:00", "23:00"), 23, False),
    (("22:00", "02:00"), 1, True), (("22:00", "02:00"), 12, False)])
def test_hours_also_over_midnight(hours, at, ok):
    a = Autoplay("x", rules={"busy": "wait", "hours": hours})
    assert a.in_hours(datetime(2026, 1, 2, at)) is ok


def test_saved_and_follows_a_renamed_category(board):  # noqa: F811
    a = add(board, everything=False, picks=["Memes / Loud"])
    board.autoplay.run.start(a)
    board.catctl.rename_category("Memes", "Jokes")
    assert a.picks == ["Jokes / Loud"] and len(a.pool(board.cfg.sounds)) == 2
    back = model.Autoplay.from_raw(Config.from_raw(board.cfg.to_raw()).autoplays[0])
    assert back.picks == ["Jokes / Loud"] and not back.running
    board.tabctl.set_tab_on("autoplay", False)
    board.catctl.rename_category("Jokes", "Comedy")
    board.tabctl.set_tab_on("autoplay", True)
    assert board.tabctl.load_tab("autoplay").run.items[0].picks == ["Comedy / Loud"]


def test_the_tab_never_opened_leaves_saved_autoplays_as_they_were(board):  # noqa: F811
    """The tab is only made when first opened: until then playing by hand, by hotkey and
    Stop all work without it, nothing starts by itself, and what's saved stays saved."""
    saved = Autoplay("Mine", everything=True, when="event", event="play").to_raw()
    board.set_option("autoplays", [saved])
    board.tabctl._swap_tab("autoplay")   # as at a start
    assert not board.tabctl.loaded("autoplay")
    press(board, "s0")
    board.hkctl.on_hotkey("s1")
    until(lambda: "s1" in board.engine.playing())
    board.tickctl.tick()
    board._tick_achievements()
    board.playctl.stop_all()
    board._save_now()
    assert not board.tabctl.loaded("autoplay") and board.cfg.autoplays == [saved]
    # opened: it's there, stopped; started, it goes on with another tab open
    tab = board.tabctl.load_tab("autoplay")
    a, = tab.run.items
    assert a.to_raw() == saved and not a.running and not tab.run.timer.isActive()
    tab.cards[0].go.click()
    board.tabs.setCurrentWidget(board.sounds_page)
    assert a.running and not a.due
    board.hkctl.on_hotkey("s2")   # its event: a sound played by hand
    until(lambda: a.due or a.now)
    board.playctl.stop_all()
    assert not a.running


def test_pause_starts_when_the_sound_ended(board):  # noqa: F811
    a, run = add(board), board.autoplay.run
    run.start(a)
    assert a.left == 600
    due(board, a)
    assert a.now in board.engine.playing() and not a.due
    run.tick()
    assert a.now
    board.engine.stop(a.now)
    run.tick()
    assert not a.now and a.left == pytest.approx(600, abs=3)


def test_a_playing_sound_is_waited_for_skipped_or_played_over(board):  # noqa: F811
    a, run = add(board, everything=False, picks=["Music"]), board.autoplay.run
    run.start(a)
    press(board, "s0")
    due(board, a)
    assert a.held == "sound" and not a.now
    a.rules["busy"] = "skip"
    run.tick()
    assert not a.due and not a.now
    a.rules["busy"] = "over"
    due(board, a)
    assert a.now and {a.now, "s0"} <= set(board.engine.playing())


def test_rules_hold_it_back(board, monkeypatch):  # noqa: F811
    a, run = add(board), board.autoplay.run
    full = [False]
    monkeypatch.setattr(runner.tips, "fullscreen_in_front", lambda: full[0])
    a.rules["game"] = True
    run.start(a)
    due(board, a)
    assert a.held == "game"
    full[0], run._game_look = True, 0.0
    run.tick()
    sounds(board, a)
    a.rules.update(count=1)   # that was the only one
    board.engine.stop(a.now)
    run.tick()
    assert not a.running and not run.timer.isActive()


def test_not_while_talking_and_after(board, monkeypatch):  # noqa: F811
    e, run, clock = board.engine, board.autoplay.run, [1000.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(e, "mic_stream", object())
    a = add(board)
    a.rules["talking"] = True
    b = add(board, when="event", event="talk")
    run.start(a)
    run.start(b)
    for _ in range(6):   # 1.5 s of talking
        e.level_mic = 0.5
        a.due = True
        run.tick()
        clock[0] += 0.25
    assert a.held == "talking" and not b.due
    e.level_mic = 0.0
    run.stop(a)
    for _ in range(8):
        run.tick()
        clock[0] += 0.25
    assert b.now
    e.mic_stream = None


def test_its_own_sound_in_the_mic_isnt_talking(board, monkeypatch):  # noqa: F811
    """On speakers the mic hears the sound it played: that set it off again, forever."""
    e, run, clock = board.engine, board.autoplay.run, [1000.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(e, "mic_stream", object())
    a = add(board, when="event", event="talk")
    run.start(a)

    def mic(level, seconds):
        e.level_mic = level
        for _ in range(int(seconds * 4)):
            run.tick()
            clock[0] += 0.25
    mic(0.5, 2)
    mic(0.0, 2)
    sounds(board, a)
    mic(0.5, 1)   # (the mic hears it)
    board.engine.stop(a.now)
    mic(0.5, 0.5)
    assert a.played == 1 and not a.now
    mic(0.0, 4)
    assert a.played == 1
    mic(0.5, 2)   # you talk again
    mic(0.0, 2)
    assert a.played == 2
    e.mic_stream = None


def test_events(board, monkeypatch):  # noqa: F811
    run, full = board.autoplay.run, [True]
    monkeypatch.setattr(runner.tips, "fullscreen_in_front", lambda: full[0])
    game = add(board, when="event", event="game")
    mic = add(board, when="event", event="mic")
    mine = add(board, when="event", event="play")
    for a in (game, mic, mine):
        a.rules["busy"] = "over"
        run.start(a)
    run.tick()
    assert not game.now   # it was already open
    full[0], run._game_look = False, 0.0
    run.tick()
    full[0], run._game_look, run._game_gone = True, 0.0, -1000.0
    run.tick()
    assert game.now and not mic.now and not mine.now
    board.engine.mic_enabled = False
    run.tick()
    board.engine.mic_enabled = True
    run.tick()
    assert mic.now and not mine.now
    # A pad already playing automatically is deliberately ignored by Runner.pressed.
    press(board, next(m.id for m in board.cfg.sounds if m.id not in (game.now, mic.now)))
    run.tick()
    assert mine.now


def test_only_in_my_headphones_at_its_own_volume(board, monkeypatch):  # noqa: F811
    got = []
    monkeypatch.setattr(board.engine, "play",
                        lambda sid, data, gain, **kw: got.append((gain, kw)) or object())
    a = add(board, everything=False, picks=["Music"])
    m = next(m for m in board.cfg.sounds if "Music" in m.tags)
    for x in board.cfg.sounds:
        x.loop = True
    a.rules.update(ears=True, volume=50)
    board.autoplay.run.start(a)
    board.autoplay.run.next_now(a)
    until(lambda: (board.autoplay.run.tick(), got)[1])
    gain, kw = got[-1]
    assert kw["only"] == "mon" and not kw.get("loop")   # a pad that loops plays once
    assert gain == pytest.approx(board.gain_for(m) * 0.5)


def test_stops_and_says_so_when_nothing_can_play(board, monkeypatch):  # noqa: F811
    monkeypatch.setattr(board.playctl, "play_auto", lambda *a, **k: "no")
    said, run = [], board.autoplay.run
    run.note.connect(said.append)
    a = add(board)
    run.start(a)
    for _ in range(8):
        a.due = True
        run.tick()
    assert not a.running and len(said) == 1


def test_stop_all_and_the_chip(board):  # noqa: F811
    a, run = add(board), board.autoplay.run
    board.show()
    run.start(a)
    QTest.qWait(50)
    assert board.playing_row.isVisible()
    run.next_now(a)
    sounds(board, a)
    sid = a.now
    board.playctl.stop_all()
    assert not a.running and sid not in board.engine.playing()


@pytest.mark.parametrize("board", ["native"], indirect=True)
@pytest.mark.parametrize("private", [False, True])
def test_autoplay_mixes_the_selected_sound_and_stops(board, private):  # noqa: F811
    """Read the actual engine output without needing the user's sound devices."""
    import numpy as np

    from enginemix import block
    from engine.playback.enginedevices import LaneOut

    e = board.engine
    if e.native is None:
        pytest.skip("native mixer unavailable")
    e.main_stream, e.mon_stream = LaneOut(), LaneOut()
    e.names.update(main="send", mon="monitor")
    a = add(board, order="order")
    if private:
        a.rules["ears"] = True
    card = board.autoplay.cards[0]
    card.go.click()
    card.skip.click()
    sounds(board, a)
    assert a.now == "s0"
    outputs = ("main", "mon")
    frames = {out: [] for out in outputs}
    for _i in range(100):
        for out in outputs:
            frames[out].append(block(e, out))
    send, monitor = (np.concatenate(frames[out])[:, 0] for out in outputs)
    assert np.max(np.abs(monitor)) > 0.001
    assert np.argmax(np.abs(np.fft.rfft(monitor))) == 440
    assert (np.max(np.abs(send)) < 1e-6) == private
    card.go.click()
    for _i in range(30):
        for out in outputs:
            block(e, out)
    assert all(np.max(np.abs(block(e, out))) < 1e-6 for out in outputs)


def test_hiding_autoplay_stops_and_keeps_settings(board):  # noqa: F811
    tab = board.autoplay
    a = tab.add_preset("all")
    tab.cards[0].go.click()
    assert a.running
    board.tabctl.set_tab_on("autoplay", False)
    assert not a.running and not tab.run.timer.isActive()
    board.tabctl.set_tab_on("autoplay", True)
    restored, = board.tabctl.load_tab("autoplay").run.items
    assert restored.to_raw() == a.to_raw() and not restored.running


def test_preset_editor_keyboard_and_options(board, qapp):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton

    import uicheck

    tab = board.autoplay
    board.resize(1100, 760)
    board.show()
    board.tabs.setCurrentWidget(tab)
    qapp.processEvents()
    QTest.keyClick(tab.tiles[0], Qt.Key.Key_Return)
    qapp.processEvents()
    card, = tab.cards
    card.go.click()
    assert not card.error.isHidden() and not card.a.running

    def click(text):
        next(b for b in card.findChildren(QPushButton)
             if b.isVisible() and b.text().startswith(text)).click()
        QTest.qWait(40)

    from PySide6.QtCore import QTimer
    from soundboard.features.autoplay.soundpick import CategoryPicker

    def choose():
        dlg = board.findChild(CategoryPicker)
        dlg.search.setText("Memes")
        QTest.keyClick(dlg.search, Qt.Key.Key_Return)
        dlg.accept()

    QTimer.singleShot(0, choose)
    click("Categories")
    click("More options")
    click("In order")
    click("Play over it")
    click("Sound limit")
    assert card.a.rules == {"busy": "over", "count": 20}
    click("Fewer options")
    assert card.a.order == "order" and card.a.picks == ["Memes"]
    assert card.a.simple and card.error.isHidden()
    card.go.click()
    assert card.a.running and card.skip.accessibleName() and card.foldbtn.accessibleName()
    uicheck.assert_breathing_room(tab)
    # At narrow widths the header and scheduling choices can both wrap.
    # Capping a card at its size hint used to clip the second row of buttons.
    board.resize(710, 720)
    card._rename()
    card.edit.setText("LongName" * 5)
    card._renamed()
    click("On an event")
    # The new sections settle over a few queued layout passes (21 px short until then):
    # a fixed short wait could end first on a busy PC. A real clip never settles.
    for _ in range(300):   # (up to 3 s)
        if card.height() >= card.heightForWidth(card.width()):
            break
        QTest.qWait(10)
    assert card.height() >= card.heightForWidth(card.width())


def test_saved_choices_and_new_picker(board, qapp):  # noqa: F811
    from soundboard.features.autoplay.parts import Options

    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    saved = Autoplay.from_raw({"name": "Mix", "everything": True, "order": "random",
                               "when": "event", "event": "talk", "rules": {"busy": "over"}})
    before = saved.to_raw()
    card = tab.add(saved)
    qapp.processEvents()
    groups = card.findChildren(Options)
    assert [next(k for k, b in g.buttons.items() if b.isChecked()) for g in groups] == [
        "random", "event", "talk", "over"]
    tab.new.click()
    assert tab.empty.isVisible()
    tab.new.click()
    assert not tab.empty.isVisible() and saved.to_raw() == before
    groups[2].buttons["mic"].click()
    groups[3].buttons["wait"].click()
    restored = Autoplay.from_raw(saved.to_raw())
    assert restored.event == "mic" and restored.rules == {"busy": "wait"}
    assert restored.order == "random" and restored.when == "event"


def test_picking_the_same_event_again_keeps_it_waiting(board, qapp):  # noqa: F811
    from soundboard.features.autoplay.parts import Options

    a = add(board, when="event", event="talk", simple=False)
    card, = board.autoplay.cards
    card.go.click()
    a.due = True   # (its moment came: it's held up by a rule)
    events = next(g for g in card.findChildren(Options) if "talk" in g.buttons)
    events.buttons["talk"].click()
    assert a.due
    events.buttons["mic"].click()
    assert a.event == "mic" and not a.due


def test_arrow_keys_walk_through_the_schedules(board, qapp):  # noqa: F811
    from PySide6.QtCore import Qt

    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    board.activateWindow()
    a = add(board, when="random", simple=False)
    card, = tab.cards
    qapp.processEvents()
    card.modes.buttons["random"].setFocus()
    for key in ("same", "times"):   # (each pick makes the card's settings again)
        QTest.keyClick(qapp.focusWidget(), Qt.Key.Key_Right)
        QTest.qWait(40)
        assert a.when == key and card.modes.buttons[key].hasFocus()


def test_picker_shuts_with_escape_and_with_the_last_card(board, qapp):  # noqa: F811
    from PySide6.QtCore import Qt

    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    a = add(board)
    qapp.processEvents()
    tab.new.click()
    QTest.keyClick(tab.tiles[0], Qt.Key.Key_Escape)
    assert tab.empty.isHidden() and tab.new.text() == "New autoplay"
    tab.new.click()
    tab.delete(a)
    assert not tab.empty.isHidden()   # (nothing left: the presets are the page)
    tab.undo.undo()
    assert tab.empty.isHidden() and tab.new.text() == "New autoplay"


def test_bar_lines_up_with_the_cards(board, qapp):  # noqa: F811
    from PySide6.QtCore import QPoint

    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    add(board)
    for width in (1100, 1700):
        board.resize(width, 760)
        QTest.qWait(60)
        ends = [(w.mapTo(tab, QPoint(0, 0)).x(), w.mapTo(tab, QPoint(w.width(), 0)).x())
                for w in (tab.top, tab.cards[0])]
        assert ends[0] == ends[1]


def test_a_wide_window_is_filled(board, qapp):  # noqa: F811
    """No empty sides: the bar and cards take the width, Rules moves beside the rest."""
    import uicheck
    from PySide6.QtCore import QPoint

    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    add(board)
    card = tab.cards[0]
    where = lambda w: w.mapTo(card, QPoint(0, 0))
    for width, beside in ((1200, False), (1920, True), (1200, False)):
        board.resize(width, 900)
        QTest.qWait(60)
        assert tab.width() - card.width() < 40 and tab.width() - tab.top.width() < 40
        sounds, schedule, rules = card.blocks
        assert where(schedule).x() == where(sounds).x()
        assert (where(rules).x() > where(sounds).x()) == beside
        assert (where(rules).y() == where(sounds).y()) == beside
        if beside:   # its settings together at the top, not spread over the height
            assert rules.body.geometry().height() <= rules.body.sizeHint().height() + 2
        uicheck.assert_breathing_room(card)


def test_narrow_banner_keeps_its_name(board, qapp):  # noqa: F811
    tab = board.autoplay
    add(board)
    add(board)
    tab.resize(480, 700)
    tab.refresh()
    assert not tab.heading.isHidden() and tab.bun.isHidden() and tab.stop_btn.isHidden()
    for c in tab.cards:
        c.go.click()
    assert tab.heading.isHidden() and not tab.stop_btn.isHidden()
    assert tab.top.minimumSizeHint().width() <= 480
    tab.run.stop_all()
    assert not tab.heading.isHidden()


def test_choices_are_one_size_with_their_words_in_the_middle(qapp):
    from soundboard.features.autoplay.parts import OPTION_H, Options

    long = "Play each sound once before repeating, then start all over again."
    box = Options([("a", "play", "Shuffle", long), ("b", "play", "Random", "Allow repeats."),
                   ("c", "play", "In order", "Follow board order.")], "a", lambda key: None)
    for width in (330, 480, 1000):
        box.resize(width, 400)
        box.show()
        QTest.qWait(20)
        assert len({b.height() for b in box.buttons.values()}) == 1
        for b in box.buttons.values():
            assert b.height() >= OPTION_H
            above, below = b.label.y(), b.height() - b.detail.geometry().bottom() - 1
            assert above >= 9 and abs(above - below) <= 4
    box.close()


def test_long_choices_take_fewer_columns(qapp):
    from PySide6.QtCore import Qt

    from soundboard.features.autoplay.parts import Options

    box = Options([(str(i), "play", "Benachrichtigungseinstellungen", "") for i in range(5)],
                  "0", lambda key: None)
    first, *_rest, last = box.buttons.values()
    box.show()
    seen = []
    word = first.body.minimumSize().width()   # (as wide as this PC's font makes it)
    widths = [n * (word + 8) for n in (5, 3, 2, 1)]
    for width in widths + widths[-2::-1]:
        box.resize(width, 400)
        qapp.processEvents()
        assert box.width() == width   # (its choices never hold it wider)
        assert all(b.width() >= b.body.minimumSize().width() for b in box.buttons.values())
        seen.append(len({b.x() for b in box.buttons.values()}))
    assert seen == [5, 3, 2, 1, 2, 3, 5]
    assert first.x() < last.x()
    box.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    box.resize(widths[0] + 10, 400)
    qapp.processEvents()
    assert first.x() > last.x()


def test_new_settings_never_show_squashed_choices(board, qapp):  # noqa: F811
    """Picking a preset flashed its choices as thin strips, one under the other."""
    from PySide6.QtCore import QEvent, QObject

    from soundboard.features.autoplay.parts import Option

    class Watch(QObject):
        squashed = painted = 0

        def eventFilter(self, w, ev):
            if ev.type() == QEvent.Type.Paint and type(w) is Option:
                self.painted += 1
                self.squashed += w.height() < w.heightForWidth(w.width())
            return False

    tab = board.autoplay
    board.resize(1180, 1000)
    board.show()
    board.tabs.setCurrentWidget(tab)
    add(board, simple=False)
    QTest.qWait(100)
    watch = Watch()
    qapp.installEventFilter(watch)
    try:
        tab.new.click()
        QTest.qWait(60)
        tab.add_preset("all")
        board.grab()   # (a paint before the next event loop pass)
        QTest.qWait(100)
        tab.cards[0].put("when", "event")
        QTest.qWait(100)
    finally:
        qapp.removeEventFilter(watch)
    assert watch.painted and not watch.squashed


def test_schedule_rebuild_leaves_no_blank_frame(board, qapp):  # noqa: F811
    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    a = add(board, simple=False)
    qapp.processEvents()
    card, = tab.cards
    a.when = "times"
    card.fill()
    # A paint can arrive immediately, before the next event loop pass.
    assert all(card.parts.itemAt(i).widget().isVisible() for i in range(card.parts.count()))


def test_typing_a_pause_leaves_the_other_box_alone(board, qapp):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QSpinBox

    a = add(board, when="random", lo=5, hi=20)
    _lo, hi = board.autoplay.cards[0].findChildren(QSpinBox)
    hi.selectAll()
    QTest.keyClicks(hi, "15")
    QTest.keyClick(hi, Qt.Key.Key_Return)
    assert (a.lo, a.hi) == (5, 15)


def test_coming_back_shows_a_changed_sound(board, qapp):  # noqa: F811
    tab, sound = board.autoplay, board.cfg.sounds[0]
    add(board, everything=False, ids=[sound.id])
    card, = tab.cards
    sound.name = "New name"
    tab.hide()
    board.show()
    board.tabs.setCurrentWidget(tab)
    tab.show()
    qapp.processEvents()
    assert "New name" in card.said.text()


def test_invalid_time_restores_last_valid_edit(qapp):
    from soundboard.features.autoplay.parts import time_box

    saved = []
    box = time_box("12:00", saved.append)
    for text in ("16:30", "25:99"):
        box.setText(text)
        box.editingFinished.emit()
    assert box.text() == "16:30" and saved == ["16:30"]


def test_single_sounds_play_alone_or_with_a_category(board):  # noqa: F811
    w = board
    a = add(w, everything=False, ids=["s3", "gone"])
    assert a.wrong(w.cfg.sounds) == "" and a.pool(w.cfg.sounds) == ["s3"]
    assert a.what(w.cfg.sounds) == w.meta("s3").name
    back = model.Autoplay.from_raw(a.to_raw())
    assert back.ids == ["s3", "gone"]   # (a deleted sound can be brought back)
    for _ in range(2):   # it's the only one: the same sound every time
        w.autoplay.run._fire(a)
        assert a.now == "s3"
    a.picks = ["Animals"]
    assert a.pool(w.cfg.sounds)[0] == "s3" and len(a.pool(w.cfg.sounds)) == 5
    a.ids, a.picks = ["gone"], []
    assert a.wrong(w.cfg.sounds) == "There are no sounds in what you picked."


def test_the_sound_picker(board, qapp):  # noqa: F811
    from PySide6.QtCore import Qt

    from soundboard.features.autoplay.soundpick import SoundPicker

    sounds = board.cfg.sounds
    board.resize(710, 510)   # the smallest window: it fits without a scrollbar of its own
    board.show()
    d = SoundPicker(board, sounds, ["s5"])
    d.show()
    qapp.processEvents()
    assert d.frame.height() >= d.frame.sizeHint().height() and d.frame.height() <= 510
    assert d.ids() == ["s5"] and d.list.item(0).data(Qt.ItemDataRole.UserRole) == "s5"

    def shown():
        return [it for it in d.rows() if not it.isHidden()]
    QTest.keyClicks(d.search, "AIRHORN")
    assert [it.text().split("  ")[0] for it in shown()] == ["Airhorn"]
    QTest.keyClick(d.search, Qt.Key.Key_Return)   # Enter ticks it, and doesn't close
    horn = shown()[0]
    assert horn.checkState() == Qt.CheckState.Checked and d.isVisible()
    at = d.list.visualItemRect(horn)
    for x in (at.left() + 20, at.center().x()):   # on its box, and on its words
        before = horn.checkState()
        QTest.mouseClick(d.list.viewport(), Qt.MouseButton.LeftButton,
                         pos=at.topLeft() + type(at.topLeft())(x - at.left(), at.height() // 2))
        assert horn.checkState() != before
    d.search.setText("zzz")
    assert d.list.isHidden() and not d.none.isHidden()
    assert len(d.ids()) == 2   # (the ones the search hides stay ticked)
    d.close()


def test_toggle_stop_does_not_trigger_autoplay(board, monkeypatch):  # noqa: F811
    a = add(board, when="event", event="play")
    board.autoplay.run.start(a)
    board.meta("s0").mode = "toggle"
    until(lambda: "s0" in board.audio)
    monkeypatch.setattr(board.engine, "play", lambda *args, **kw: None)
    board.playctl.press("s0")
    assert not a.due


@pytest.mark.parametrize("action", ["stop", "manual", "continue"])
def test_rendered_autoplay_respects_stop_and_rules(board, monkeypatch, action):  # noqa: F811
    live, run = board.livesetups, board.autoplay.run
    a = add(board, everything=False, ids=["s0"])
    a.rules["volume"] = 50
    m = board.meta("s0")
    m.loop = True
    until(lambda: "s0" in board.audio)
    monkeypatch.setattr(live, "_ai", {"id": "bear"})
    monkeypatch.setattr(live, "_key", lambda sid: "test-voice")
    monkeypatch.setattr(live, "_next_job", lambda: None)
    calls = []
    monkeypatch.setattr(board.engine, "play",
                        lambda sid, data, gain, **kw: calls.append((gain, kw)) or object())
    run.start(a)
    run.next_now(a)
    sid, at = live._jobs.pop()
    live._job = (1, sid, at)
    if action == "manual":
        board.playctl.press(sid)
    elif action == "stop":
        run.stop(a)
    live._on_rendered(1, sid, board.audio[sid], "")
    run.tick()
    if action == "stop":
        assert not calls
    elif action == "manual":
        assert len(calls) == 1 and calls[0][1]["loop"]
    else:
        (gain, kw), = calls
        assert gain == pytest.approx(board.gain_for(m) * 0.5)
        assert not kw.get("loop") and kw["mode"] == "restart"


def picture_file(folder, colour="#2fbf71", size=(300, 200)):
    img = QImage(*size, QImage.Format.Format_RGB32)
    img.fill(QColor(colour))
    f = folder / f"{colour[1:]}.png"
    assert img.save(str(f))
    return f


def middle(tile):
    return tile.grab().toImage().pixelColor(tile.width() // 2, tile.height() // 2).name()


def test_picture_dialog_waits_for_menu_and_ignores_deleted_tile(qapp, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent

    tile = picture.PictureTile("image")
    calls = []

    def choose(*args):
        calls.append("opened")
        tile.deleteLater()
        QCoreApplication.sendPostedEvents(tile, QEvent.Type.DeferredDelete)
        return "picture.png", ""

    monkeypatch.setattr(picture.filewindow.QFileDialog, "getOpenFileName", choose)
    monkeypatch.setattr(tile, "_get", lambda *a: calls.append("read"))
    menu = tile.menu()
    menu.actions()[0].trigger()
    assert not calls
    until(lambda: calls)
    assert calls == ["opened"]


def test_picture_menu_drops_pending_dialog_when_tile_goes_away(qapp, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent

    tile = picture.PictureTile("image")
    opened = []
    monkeypatch.setattr(tile, "from_file", lambda: opened.append(True))
    menu = tile.menu()
    menu.actions()[0].trigger()
    tile.deleteLater()
    QCoreApplication.sendPostedEvents(tile, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
    assert not opened


def test_its_own_picture_from_a_file_or_a_link(board, monkeypatch, tmp_path):  # noqa: F811
    w = board
    a = add(w)
    tile = w.autoplay.cards[0].art
    f = picture_file(tmp_path)
    monkeypatch.setattr(picture.filewindow.QFileDialog, "getOpenFileName",
                        lambda *a, **k: (str(f), ""))
    tile.from_file()
    until(lambda: a.pic)
    first = picture.path(a.pic)
    assert first.is_file() and middle(tile) == "#2fbf71"
    assert Autoplay.from_raw(w.cfg.autoplays[0]).pic == a.pic   # saved at once

    asked = []
    monkeypatch.setattr(picture.modalframe, "ask_text", lambda *a, **k: "https://example.com/a.png")
    monkeypatch.setattr(picture.thumbs, "fetch", lambda url, *a: (
        asked.append(url), QImage(str(picture_file(tmp_path, "#ff6b6b"))))[1])
    tile.from_link()
    until(lambda: picture.path(a.pic) != first)
    assert asked == ["https://example.com/a.png"] and middle(tile) == "#ff6b6b"
    assert not first.exists()   # the one it had isn't left behind

    last = picture.path(a.pic)
    tile.remove()
    assert a.pic == "" and not last.exists() and not tile.pixmap().isNull()   # its icon again


def test_a_bad_picture_says_so_and_changes_nothing(board, monkeypatch, tmp_path):  # noqa: F811
    w, said = board, []
    a = add(w)
    tile = w.autoplay.cards[0].art
    f = tmp_path / "x.png"
    f.write_bytes(b"not a picture")
    monkeypatch.setattr(picture.filewindow.QFileDialog, "getOpenFileName",
                        lambda *a, **k: (str(f), ""))
    monkeypatch.setattr(picture.busy, "toast", lambda _w, text, *a, **k: said.append(text))
    tile.from_file()
    until(lambda: said)
    assert "x.png" in said[0] and a.pic == ""
    folder = picture.path("0" * 12).parent
    assert not folder.exists() or not list(folder.iterdir())


def test_duplicates_and_undo_keep_the_picture(board, monkeypatch, tmp_path):  # noqa: F811
    w = board
    a = add(w)
    monkeypatch.setattr(picture.filewindow.QFileDialog, "getOpenFileName",
                        lambda *a, **k: (str(picture_file(tmp_path)), ""))
    w.autoplay.cards[0].art.from_file()
    until(lambda: a.pic)
    f = picture.path(a.pic)
    w.autoplay.duplicate(a)
    w.autoplay.cards[0].art.remove()
    assert f.is_file() and middle(w.autoplay.cards[1].art) == "#2fbf71"
    w.autoplay.delete(w.autoplay.run.items[1])
    assert f.is_file()
    w.autoplay.undo.undo()
    assert middle(w.autoplay.cards[1].art) == "#2fbf71"
    w.autoplay.delete(w.autoplay.run.items[1])
    w.autoplay.undo.finish()   # its Undo is gone
    assert not f.exists()


def test_a_missing_or_odd_picture_shows_the_icon(board):  # noqa: F811
    assert Autoplay.from_raw({"name": "x", "pic": "../../secret"}).pic == ""
    assert Autoplay.from_raw({"name": "x", "pic": 3}).pic == ""
    add(board, pic="0123456789ab")   # its file is gone
    tile = board.autoplay.cards[0].art
    assert not tile.pixmap().isNull()
    assert [x.text() for x in tile.menu().actions()][0] == "From a file…"


@pytest.mark.parametrize("order", ["shuffle", "random", "order"])
def test_what_it_says_comes_next_is_what_plays(board, order):  # noqa: F811
    a, run = add(board, order=order), board.autoplay.run
    run.start(a)
    said = run.coming(a)
    assert len(said) == runner.COMING
    heard = []
    for _ in said:
        run.next_now(a)
        heard.append(a.now)
    assert heard == said
    if order == "order":
        assert said == [m.id for m in board.cfg.sounds][:runner.COMING]


def test_a_shuffle_plays_all_once_with_its_next_ones_picked_ahead(board):  # noqa: F811
    a, run = add(board, order="shuffle"), board.autoplay.run
    run.start(a)
    heard = []
    for i in range(len(board.cfg.sounds)):
        if i == 5:   # stopped and started again: it goes on, no sound comes back early
            run.stop(a)
            run.start(a)
        run.next_now(a)
        heard.append(a.now)
    assert sorted(heard) == sorted(m.id for m in board.cfg.sounds)


def test_next_ones_follow_the_settings_and_the_board(board):  # noqa: F811
    a, run = add(board, order="shuffle"), board.autoplay.run
    assert run.coming(a) == []   # stopped: nothing comes
    run.start(a)
    run.coming(a)
    a.everything, a.picks = False, ["Animals"]
    ids = {m.id for m in board.cfg.sounds if "Animals" in m.tags}
    assert set(run.coming(a)) == ids
    a.rules["count"] = 3
    assert len(run.coming(a)) == 3
    for _ in range(3):
        run.next_now(a)
    assert run.coming(a) == [] and run.up_next() == []
    assert "coming" not in a.to_raw() and a.duplicate().coming == []


def test_next_list_plays_removes_and_moves(board, qapp):  # noqa: F811
    from soundboard.ui.player.upnext import UpNextPopup

    board.resize(1180, 720)
    board.show()
    a, tab, run = add(board, order="random"), board.autoplay, board.autoplay.run
    board.tabs.setCurrentWidget(tab)
    card = tab.cards[0]
    assert card.list.isHidden()
    run.start(a)
    assert card.list.isVisible()
    card.list.click()
    pop = tab.coming.popup
    assert isinstance(pop, UpNextPopup) and pop.isVisible() and pop.clear.isHidden()
    a.coming = [f"s{i}" for i in range(runner.COMING)]   # (no two the same)
    run.changed.emit()
    rows = pop._rows
    assert [r[2].text for r in rows] == [m.name for m in board.cfg.sounds[:runner.COMING]]
    out = rows[0][2]
    out.on_x()
    out.on_x()   # a double click takes out one, not two
    assert a.coming[:2] == ["s1", "s2"] and len(a.coming) == runner.COMING
    pop._rows[0][2].on_move(1)
    assert a.coming[:2] == ["s2", "s1"]
    assert run.up_next()[0][1][0] == "s2"
    pop._rows[2][2].on_play()
    assert a.now == "s3" and a.coming[:2] == ["s2", "s1"]
    assert pop.isVisible()
    run.stop(a)
    assert not pop.isVisible() and card.list.isHidden()


def test_next_list_is_in_the_menu_of_a_narrow_card(board, qapp):  # noqa: F811
    tab, run = board.autoplay, board.autoplay.run
    a = Autoplay("Test", everything=True, when="same", order="random")
    tab.add(a, opened=False)
    board.resize(440, 720)
    board.show()
    board.tabs.setCurrentWidget(tab)
    run.start(a)
    qapp.processEvents()
    card = tab.cards[0]
    assert card.list.isHidden()
    assert card.width() <= tab.area.viewport().width()   # (nothing past the window's edge)
    card._menu()
    menu = qapp.activePopupWidget()
    act = next(x for x in menu.actions() if x.text() == "See what plays next")
    menu.close()
    act.trigger()
    assert tab.coming.popup.isVisible()
    tab.coming.popup.close()


def test_up_next_says_the_next_sounds_and_opens_the_list(board, qapp):  # noqa: F811
    a, run, chip = add(board, order="shuffle"), board.autoplay.run, board._up_next_chip
    board.resize(1180, 720)
    board.show()
    run.start(a)

    def coming():
        qapp.processEvents()
        return [board.meta(s).name for s in a.coming]
    assert list(chip.names) == coming() and len(chip.names) == runner.COMING
    assert chip.shown()[1] == chip.names[0]
    # said once: the autoplay's own chip doesn't name it too
    assert not any(b.text().startswith("Next: ") for b in
                   board.playing_row.findChildren(QPushButton))
    chip.click()
    pop = board._up_next_popup
    assert pop.isVisible() and pop.clear.isHidden() and pop.count.text() == a.name
    assert [r[2].text for r in pop._rows] == coming()
    run.next_now(a)
    board.playctl._update_chips(board.engine.playing())
    assert list(chip.names) == coming() == [r[2].text for r in pop._rows]
    pop._rows[2][2].on_x()
    assert list(chip.names) == coming() == [r[2].text for r in pop._rows]
    board.resize(1180, 640)   # the row moves up: the list goes with it, never over it
    qapp.processEvents()
    board.playctl._fit_up_next()   # (what the row calls when it moves)
    assert pop.geometry().bottom() < chip.mapToGlobal(chip.rect().topLeft()).y()
    board.playctl._queue = ["s0"]   # yours first, then its own; Clear leaves those
    board.playctl._update_chips(board.engine.playing())
    assert list(chip.names) == [board.meta("s0").name, *coming()]
    assert pop.clear.isVisible() and pop.count.text() == f"1 · {a.name}"
    pop.clear.click()
    assert list(chip.names) == coming()
    a.rules["count"] = a.played + 2   # its last two: no "…" after them
    run.changed.emit()
    assert chip.total == 2
    run.stop(a)
    qapp.processEvents()
    qapp.processEvents()
    assert chip.names == () and chip.said == "Nothing waiting"


def test_up_next_of_several_autoplays_is_the_next_one_of_each(board, qapp):  # noqa: F811
    run = board.autoplay.run
    a, b = add(board, order="random"), add(board, order="random")
    run.start(a)
    run.start(b)
    a.left, b.left = 90.0, 30.0
    board.playctl._update_chips(board.engine.playing())
    assert list(board._up_next_chip.names) == [
        board.meta(x.coming[0]).name for x in (b, a)]   # the soonest first


@pytest.mark.parametrize("size", [(1180, 720), (960, 700)])
def test_start_and_stop_keep_card_layout_steady(board, qapp, size):  # noqa: F811
    import uicheck

    tab = board.autoplay
    board.resize(*size)
    board.show()
    board.tabs.setCurrentWidget(tab)
    tab.add(Autoplay("Second autoplay", everything=True, when="random", lo=1, hi=16), opened=False)
    tab.add(Autoplay("A fairly long autoplay name that might wrap", everything=False,
                     picks=["Memes", "Music"], when="random", lo=5, hi=20, simple=False),
            opened=True)
    QTest.qWait(60)
    top, bottom = tab.cards[0], tab.cards[1]

    def snap():
        qapp.processEvents()
        return (top.geometry(), top.name.geometry(), top.said.geometry(),
                top.body.geometry(), top.go.geometry(), bottom.geometry())

    before = snap()
    top.go.click()
    QTest.qWait(60)
    assert top.a.running and top._progress_on
    assert snap() == before
    uicheck.assert_breathing_room(top)
    top.go.click()
    QTest.qWait(60)
    assert not top.a.running and not top._progress_on
    assert snap() == before

    # Collapsed card starting/stopping must not shift the list either.
    bottom_before = bottom.geometry()
    bottom.go.click()
    QTest.qWait(60)
    assert bottom.a.running and bottom.geometry() == bottom_before
    uicheck.assert_breathing_room(bottom)
    bottom.go.click()
    QTest.qWait(60)
    assert not bottom.a.running and bottom.geometry() == bottom_before


def test_many_categories_and_switching_cards(board, qapp):  # noqa: F811
    from PySide6.QtCore import Qt

    from soundboard.features.autoplay.soundpick import CategoryPicker

    tab = board.autoplay
    board.show()
    board.tabs.setCurrentWidget(tab)
    first = tab.add(Autoplay("One", picks=["Memes"]))
    second = tab.add(Autoplay("Two"), opened=False)
    QTest.qWait(60)
    before = first.body.height()
    board.cfg.categories.extend(f"Group {i}" for i in range(100))
    first.fill()
    QTest.qWait(60)
    assert first.body.height() == before
    d = CategoryPicker(first, tab.run.counts(), first.a.picks)
    d.show()
    qapp.processEvents()
    assert d.list.verticalScrollBar().maximum() > 0
    for query in ("group 99", "loud", "classic"):
        d.search.setText(query)
        QTest.keyClick(d.search, Qt.Key.Key_Return)
    assert set(d.ids()) == {"Group 99", "Memes / Loud", "Memes / Classic"}
    d.search.setText("memes")
    QTest.keyClick(d.search, Qt.Key.Key_Return)
    assert set(d.ids()) == {"Group 99", "Memes"}
    d.reject()
    assert first.a.picks == ["Memes"]
    QTest.mouseClick(second.name, Qt.MouseButton.LeftButton)
    assert second.opened and not first.opened
    QTest.mouseClick(second.said, Qt.MouseButton.LeftButton)
    assert not second.opened


@pytest.mark.parametrize("width", [920, 1360])
def test_folding_keeps_headers_aligned_on_every_paint(board, qapp, width):  # noqa: F811
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QPushButton

    tab = board.autoplay
    tab.setFixedSize(width, 440)
    board.resize(width + 360, 800)
    board.show()
    board.tabs.setCurrentWidget(tab)
    first = tab.add(Autoplay("One", simple=False, picks=["Games"], ids=["s2"]), opened=False)
    tab.add(Autoplay("Two"), opened=False, at=1)
    QTest.qWait(60)
    bar = tab.area.verticalScrollBar()
    assert not bar.isVisible()

    def positions():
        return tuple(w.mapTo(tab, w.rect().center()).x()
                     for w in (first.foldbtn, first.go, first.more))

    class Paints(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Paint:
                frames.append(positions())
            return False

    initial = positions()
    frames = []
    observer = Paints()
    first.installEventFilter(observer)
    for _ in range(3):
        QTest.mouseClick(first.name, Qt.MouseButton.LeftButton)
        QTest.qWait(60)
        assert bar.isVisible()
        buttons = first.blocks[0].findChildren(QPushButton)
        actions = [next(b for b in buttons if b.text().startswith(label))
                   for label in ("All sounds", "Categories", "Pick sounds")]
        assert len({(b.mapTo(first, b.rect().topLeft()).y(), b.height()) for b in actions}) == 1
        assert all(not b.icon().isNull() for b in actions)
        QTest.mouseClick(first.said, Qt.MouseButton.LeftButton)
        QTest.qWait(60)
        assert not bar.isVisible()
    first.removeEventFilter(observer)
    assert frames and set(frames) == {initial}


@pytest.mark.parametrize("width", [440, 920, 1700])
def test_the_scroll_bar_goes_without_moving_the_cards(board, qapp, width):  # noqa: F811
    """Qt widens the page first, then hides the bar: the room it leaves counted one event
    later, and a paint in between drew every card 10 px too wide. Each layout step by itself,
    in Qt's order: the cards stay where they are after every one."""
    from PySide6.QtCore import QEvent

    tab = board.autoplay
    tab.setFixedSize(width, 440)
    board.resize(width + 360, 800)
    board.show()
    board.tabs.setCurrentWidget(tab)
    card = tab.add(Autoplay("One", simple=False, picks=["Games"], ids=["s2"]), opened=False)
    tab.add(Autoplay("Two"), opened=False, at=1)
    QTest.qWait(60)
    area, bar = tab.area, tab.area.verticalScrollBar()
    before = card.width(), card.more.mapTo(tab, card.more.rect().center()).x()
    assert not bar.isVisible()
    for opened in (True, False, True, False):
        card.open(opened)
        for _ in range(3):
            for w in (card, card.parentWidget(), area.widget(), area.viewport()):
                qapp.sendPostedEvents(w, QEvent.Type.LayoutRequest)
                now = card.width(), card.more.mapTo(tab, card.more.rect().center()).x()
                assert now == before
        assert bar.isVisible() == opened


def test_only_after_quiet(board, monkeypatch):  # noqa: F811
    """With the quiet rule it waits until no other sound has played for its minutes."""
    run, clock = board.autoplay.run, [1000.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    a = add(board, everything=False, picks=["Music"])
    a.rules.update(busy="over", quiet=2)
    run.start(a)
    press(board, "s0")
    board.engine.stop("s0")
    clock[0] += 60
    a.due = True
    run.tick()
    assert a.held == "quiet" and not a.now
    clock[0] += 61
    sounds(board, a)
    assert a.played == 1
    loud = a.loud
    run.tick()   # its own sound isn't noise: the next one can come right after
    board.engine.stop(a.now)
    run.tick()
    assert a.loud == loud and not a.now
    a.due = True
    run.tick()
    assert a.played == 2
    back = Autoplay.from_raw(a.to_raw())
    assert back.rules["quiet"] == 2 and Autoplay.from_raw(
        {"name": "x", "rules": {"quiet": 0}}).rules.get("quiet") is None
