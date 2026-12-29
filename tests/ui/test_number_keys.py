"""Play by number (Settings → Hotkeys): hold a key, type a sound's number, let go."""
import pytest
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QPushButton
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.control.hotkeys import winkeys
from soundboard.core.reports import usage
from soundboard.features.settings.settings import SettingsDialog
from soundboard.sounds import library
from soundboard.sounds.library import Config
from soundboard.ui.window import numberkeys


@pytest.fixture
def board(window, monkeypatch):  # noqa: F811
    """(the window, what was registered, what was played, the modifiers held)"""
    w = window
    w.registered, w.played, w.held = [], [], [0]
    monkeypatch.setattr(w.hotkeys, "register", lambda m: w.registered.append(dict(m)))
    monkeypatch.setattr(w.playctl, "press", w.played.append)
    monkeypatch.setattr(winkeys, "held_mods", lambda: w.held[0])
    return w


def type_number(w, digits: str):
    """The digits pressed with the key held, as the hotkey thread tells them, then let go."""
    w.held[0] = winkeys.parse(w.cfg.number_keys + "+0")[0]
    for d in digits:
        w.hkctl.on_hotkey(w.registered[-1][f"{w.cfg.number_keys}+{d}"])
        w.hkctl.numbers._look()
        assert w.played == []   # not while the key is still down
    w.held[0] = 0
    w.hkctl.numbers._look()


def test_off_by_default(board):
    w = board
    assert Config().number_keys == ""
    w.hkctl.register_hotkeys()
    assert not any(a.startswith(numberkeys.DIGIT) for a in w.registered[-1].values())
    assert [p.number for p in w.pads.values()] == [0, 0]


def test_the_sound_plays_when_the_key_is_let_go(board):
    w = board
    w.hkctl.numbers.set_held("alt")
    assert [w.pads[s].number for s in ("s0", "s1")] == [1, 2]
    type_number(w, "2")
    assert w.played == ["s1"]
    w.played.clear()
    type_number(w, "1")   # the last number is forgotten
    assert w.played == ["s0"]


def test_two_digits_are_one_number(board):
    w = board
    w.hkctl.numbers.renumber([f"x{n}" for n in range(1, 99)])
    w.hkctl.numbers.set_held("ctrl+shift")
    type_number(w, "56")
    assert w.played == ["x56"]


@pytest.mark.parametrize("digits", ["0", "3", "99", "123456789"])
def test_a_number_no_sound_has_plays_nothing(board, monkeypatch, digits):
    w, cues = board, []
    monkeypatch.setattr(w.playctl, "cue", cues.append)
    w.hkctl.numbers.set_held("alt")
    type_number(w, digits)
    assert w.played == [] and cues == ["fail"]


def test_the_number_follows_the_order_shown(board):
    w = board
    w.hkctl.numbers.set_held("alt")
    w.cfg.pad_sort = "name"   # Airhorn, Boom
    w._rebuild_pads()
    assert (w.pads["s1"].number, w.pads["s0"].number) == (1, 2)
    w.catctl.new_category(name="Memes")
    w.catctl.set_category("")
    w.meta("s0").tags = ["Memes"]
    w.catctl.set_category("Memes")   # each category counts from 1
    assert (w.pads["s0"].number, w.pads["s1"].number) == (1, 0)
    type_number(w, "1")
    assert w.played == ["s0"]
    w.played.clear()
    w.hkctl.step_category(-1)   # the Previous category hotkey, in a game: All again
    assert w.cfg.category == "" and w.pads["s0"].number == 2
    type_number(w, "1")
    assert w.played == ["s1"]


def test_all_has_no_gaps_when_a_category_is_hidden_from_it(board):
    w = board
    w.hkctl.numbers.set_held("alt")
    w.catctl.new_category(name="Memes")
    w.catctl.set_category("")
    w.meta("s0").tags = ["Memes"]
    w.catctl.set_hidden_from_all("Memes", True)
    assert (w.pads["s1"].number, w.pads["s0"].number) == (1, 0)   # s1 is all All shows
    type_number(w, "1")
    assert w.played == ["s1"]
    w._rebuild_pads()
    assert (w.pads["s1"].number, w.pads["s0"].number) == (1, 0)
    w.catctl.set_hidden_from_all("Memes", False)
    assert (w.pads["s0"].number, w.pads["s1"].number) == (1, 2)
    w.search.setText("airhorn")   # searching changes no numbers
    w.searchctl.flush_search()
    assert (w.pads["s0"].number, w.pads["s1"].number) == (1, 2)


def test_a_subcategory_counts_from_1(board):
    w = board
    w.hkctl.numbers.set_held("alt")
    w.catctl.new_category(name="Memes")
    w.cfg.subcategories["Memes"] = ["Loud"]
    w.meta("s0").tags = ["Memes"]
    w.meta("s1").tags = ["Memes", library.sub_tag("Memes", "Loud")]
    w.catctl.set_category("Memes")
    w.searchctl.apply_filter("")
    assert (w.pads["s0"].number, w.pads["s1"].number) == (1, 2)
    w.catctl.set_subcategory("Loud")
    assert (w.pads["s0"].number, w.pads["s1"].number) == (0, 1)


def test_always_all_keeps_one_set_of_numbers(board):
    w = board
    w.hkctl.numbers.set_held("alt")
    w.catctl.new_category(name="Memes")
    w.catctl.set_category("")
    w.meta("s1").tags = ["Memes"]
    d = SettingsDialog(w, "hotkeys")
    where = next(c for c in d.findChildren(QComboBox)
                 if c.accessibleName() == "Number the sounds in")
    assert where.isEnabled() and where.currentText() == "The open category"
    where.setCurrentIndex(where.findData(True))
    d.close()
    assert w.cfg.number_all and Config.from_raw({"number_all": True}).number_all
    w.catctl.set_category("Memes")
    assert (w.pads["s0"].number, w.pads["s1"].number) == (1, 2)
    type_number(w, "1")   # plays though its tab isn't open
    assert w.played == ["s0"]
    w.catctl.set_category("")
    w.meta("s0").tags = ["Memes"]
    w.meta("s1").tags = []
    w.catctl.set_hidden_from_all("Memes", True)   # hidden from All: after the rest
    assert (w.pads["s1"].number, w.pads["s0"].number) == (1, 2)
    w.hkctl.numbers.set_all(False)
    assert (w.pads["s1"].number, w.pads["s0"].number) == (1, 0)


def test_a_hotkey_comes_before_a_digit_and_says_so(board, monkeypatch):
    w, said = board, []
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: said.append(k.get("key")))
    w.hkctl.numbers.set_held("alt")
    assert w.hkctl.numbers.clashes() == []
    w.hkctl.set_sound_hotkey("s0", "alt+5")
    assert w.registered[-1]["alt+5"] == "s0"
    assert w.registered[-1]["alt+6"] == numberkeys.DIGIT + "6"
    assert "hotkey-number" in said and w.hkctl.numbers.clashes() == ["alt+5"]
    said.clear()
    w.hkctl.set_sound_hotkey("s0", "f5")
    assert "hotkey-number" not in said


def test_ctrl_takes_the_number_pad_and_the_tabs_keys(board):
    w = board
    w.hkctl.numbers.set_held("alt")
    assert "alt+num 5" not in w.registered[-1]   # Alt+0233 types é
    keys = len(w.tabctl._key_shortcuts)
    w.hkctl.numbers.set_held("ctrl")
    assert w.registered[-1]["ctrl+num 5"] == numberkeys.DIGIT + "5"
    assert len(w.tabctl._key_shortcuts) == keys - 9
    w.hkctl.numbers.set_held("")
    assert len(w.tabctl._key_shortcuts) == keys


def test_every_digit_key_can_be_pressed():
    from soundboard.sounds.config import NUMBER_HOLDS
    for held in NUMBER_HOLDS:
        assert all(winkeys.check(c) == (c, "") for c in numberkeys.combos(held))


def test_settings_switch_and_warning(board):
    w = board
    w.meta("s0").hotkey = "alt+5"
    d = SettingsDialog(w, "hotkeys")
    on = next(b for b in d.findChildren(QCheckBox)
              if b.text() == "Play sounds by typing their number")
    pick = next(c for c in d.findChildren(QComboBox) if c.accessibleName() == "Key to hold")
    clash = d.findChild(QLabel, "numberclash")
    assert not on.isChecked() and clash.isHidden()
    assert pick.isVisibleTo(d) and not pick.isEnabled()   # shown, so you know it's there
    on.click()
    assert pick.isEnabled()
    assert w.cfg.number_keys == "alt" and "Alt+5" in clash.text()
    pick.setCurrentIndex(pick.findData("ctrl"))
    assert w.cfg.number_keys == "ctrl" and clash.isHidden()
    on.click()
    assert w.cfg.number_keys == ""
    d.close()


def test_a_bad_saved_key_is_off_and_it_is_counted():
    assert Config.from_raw({"number_keys": "shift"}).number_keys == ""
    assert Config.from_raw({"number_keys": "ctrl"}).number_keys == "ctrl"
    assert "number-keys" not in usage.features_now(Config())
    now = usage.features_now(Config(number_keys="ctrl"))
    assert {"number-keys", "number-keys-other-hold"} <= set(now) <= set(usage.FEATURES)


def test_the_goose_behind_the_i(board, monkeypatch):
    """The card's ⓘ clicked five times fast: one goose, which goes away by itself."""
    from soundboard.features.settings import goose
    from soundboard.ui.kit import toast
    used = []
    monkeypatch.setattr(goose.usage, "used", used.append)
    d = SettingsDialog(board, "hotkeys")
    card = next(c for c in d.findChildren(QCheckBox)
                if c.text() == "Play sounds by typing their number").parentWidget()
    button = next(b for b in card.findChildren(QPushButton) if b.property("folds"))
    for _n in range(goose.CLICKS - 1):
        button.click()
    assert d.findChild(goose.Goose) is None
    button.click()
    walk = d.findChild(goose.Goose)
    assert walk is not None and used.count("number-goose") == 1
    # the whole walk, though animations are off here: it once only stood there for 2 s
    assert not toast.animations_on()
    assert walk.t < 1 and walk._run.endValue() == goose.TOTAL
    assert walk._run.duration() == int(goose.TOTAL * 1000)
    for _n in range(goose.CLICKS):   # more clicks: still the one
        button.click()
    assert len(d.findChildren(goose.Goose)) == 1
    stop = [goose.WALK_IN + n / 10 for n in range(45)]
    for t in (0.0, 1.0, *stop, goose.TOTAL):   # it draws all the way along
        walk._at(t)
        assert not walk.grab().isNull()
    gone = []
    walk.destroyed.connect(lambda: gone.append(1))
    walk._run.finished.emit()
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert gone
    d.deleteLater()


def test_the_digits_can_come_before_the_hotkeys(board):
    """Settings' "My hotkeys come first": on, a sound's own Alt+Shift+5 plays that sound;
    off, it types a 5. Stop everything never loses its key."""
    w = board
    w.meta("s0").hotkey = "alt+shift+5"
    w.cfg.stop_hotkey = "alt+shift+1"
    w.hkctl.numbers.set_held("alt+shift")
    assert w.cfg.number_hotkeys_first and w.registered[-1]["alt+shift+5"] == "s0"
    w.hkctl.on_hotkey(w.registered[-1]["alt+shift+5"])
    assert w.played == ["s0"]
    d = SettingsDialog(w, "hotkeys")
    first = next(b for b in d.findChildren(QCheckBox) if b.text() == "My hotkeys come first")
    clash = d.findChild(QLabel, "numberclash")
    assert first.isChecked() and "Already a hotkey" in clash.text()
    first.click()
    assert w.registered[-1]["alt+shift+5"] == numberkeys.DIGIT + "5"
    assert w.registered[-1]["alt+shift+1"] == "__stop__"
    assert "Alt+Shift+5" in clash.text() and "Alt+Shift+1" not in clash.text()
    first.click()
    assert w.registered[-1]["alt+shift+5"] == "s0"
    d.close()


def test_a_new_hotkey_on_a_digit_says_it_wont_work(board, monkeypatch):
    w, said = board, []
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: said.append(text))
    w.hkctl.numbers.set_held("alt")
    w.hkctl.numbers.set_hotkeys_first(False)
    w.hkctl.set_sound_hotkey("s0", "alt+5")
    assert any("this hotkey won't work" in t for t in said)


def test_the_list_shows_what_the_number_can_become(board):
    w = board
    numbers = w.hkctl.numbers
    numbers.set_held("alt")
    numbers.renumber([f"x{n}" for n in range(1, 156)])
    assert [n for n, _sid in numbers.matches("15")] == [15, *range(150, 156)]
    assert numbers.matches("15")[1] == (150, "x150")
    assert [n for n, _sid in numbers.matches("05")] == [5, *range(50, 60)]
    assert numbers.matches("0") == numbers.matches("99999") == []
    type_number(w, "15")
    assert numbers.list is None   # off by default
    w.played.clear()
    numbers.set_list(True)
    w.held[0] = winkeys.parse("alt+0")[0]
    w.hkctl.on_hotkey(numberkeys.DIGIT + "1")
    shown = numbers.list
    assert shown.isVisible() and not shown.isActiveWindow()
    assert shown.more == 1 + 10 + 56 - len(shown.rows)
    w.hkctl.on_hotkey(numberkeys.DIGIT + "5")
    assert [n for n, _name in shown.rows] == [15, *range(150, 156)] and shown.more == 0
    assert not shown.grab().isNull()
    w.hkctl.on_hotkey(numberkeys.DIGIT + "9")
    assert shown.rows == [] and shown.isVisible()   # it says no sound has it
    w.held[0] = 0
    numbers._look()
    assert shown.isHidden()
    numbers.shutdown()
    assert numbers.list is None


def test_the_list_opens_beside_the_overlay():
    from PySide6.QtCore import QRect

    from soundboard.ui.window.numberlist import beside
    room, ov = QRect(0, 0, 1920, 1080), QRect(700, 36, 500, 400)
    for at in (QRect(800, 36, 320, 370), QRect(36, 36, 320, 370)):
        moved = beside(at, ov, room)
        assert room.contains(moved) and not moved.intersects(ov)
    assert beside(QRect(36, 36, 320, 370), ov, room) == QRect(36, 36, 320, 370)
    right = beside(QRect(1564, 36, 320, 370), QRect(1384, 36, 500, 400), room)
    assert right.right() < 1384


def test_the_new_switches_are_saved_and_counted():
    cfg = Config.from_raw({"number_keys": "alt", "number_list": True,
                           "number_hotkeys_first": False})
    now = set(usage.features_now(cfg))
    assert {"number-list", "number-digits-first"} <= now <= set(usage.FEATURES)
    assert not {"number-list", "number-digits-first"} & set(
        usage.features_now(Config(number_keys="alt")))


@pytest.fixture
def own(board, monkeypatch):
    """`board` with F13 as the key to hold; w.down is what's pressed."""
    w = board
    w.down = set()
    monkeypatch.setattr(winkeys, "is_down", lambda vk: vk in w.down)
    w.hkctl.numbers.set_own_key("f13")
    return w


def test_a_key_of_your_own_to_hold(own):
    w = own
    numbers, f13 = w.hkctl.numbers, winkeys.parse("f13")[1]
    assert w.cfg.number_keys == "custom" and w.registered[-1]["f13"] == numberkeys.HOLD
    assert "5" not in w.registered[-1]   # bare digits are the game's until it's held
    numbers.renumber([f"x{n}" for n in range(1, 60)])
    w.down.add(f13)
    w.hkctl.on_hotkey(numberkeys.HOLD)
    times = len(w.registered)
    w.hkctl.on_hotkey_released(numberkeys.HOLD)   # registering can say so: it's still down
    w.hkctl.on_hotkey(numberkeys.HOLD)            # ...and down again
    assert len(w.registered) == times
    keys = w.registered[-1]
    assert keys["5"] == keys["num 5"] == numberkeys.DIGIT + "5" and "5" in w.hotkeys.grab
    for d in "56":
        w.hkctl.on_hotkey(keys[d])
        numbers._look()
    assert w.played == []
    w.down.clear()
    numbers._look()
    assert w.played == ["x56"] and "5" not in w.registered[-1] and "5" not in w.hotkeys.grab
    w.down.add(f13)   # held and let go with nothing typed: nothing plays, nothing beeps
    w.hkctl.on_hotkey(numberkeys.HOLD)
    w.down.clear()
    numbers._look()
    assert w.played == ["x56"] and "5" not in w.registered[-1]


def test_a_gamepad_button_to_hold(own):
    w = own
    w.hkctl.numbers.set_own_key("pad:rb")
    assert w.cfg.number_hotkey == "pad:rb"
    w.hkctl.on_hotkey(numberkeys.HOLD)
    w.hkctl.on_hotkey(numberkeys.DIGIT + "2")
    w.hkctl.numbers._look()
    assert w.played == []
    w.hkctl.on_hotkey_released(numberkeys.HOLD)
    w.hkctl.numbers._look()
    assert w.played == ["s1"]


def test_your_own_key_does_one_thing(own, monkeypatch):
    w = own
    w.meta("s0").hotkey = "f14"
    w.hkctl.numbers.set_own_key("f14")   # taken off the sound
    assert w.meta("s0").hotkey == "" and w.registered[-1]["f14"] == numberkeys.HOLD
    w.hkctl.set_sound_hotkey("s1", "f14")   # and back
    assert w.cfg.number_hotkey == "" and w.registered[-1]["f14"] == "s1"
    w.cfg.stop_hotkey = "f15"
    w.hkctl.numbers.set_own_key("f15")
    assert w.cfg.number_hotkey == "" and w.registered[-1]["f15"] == "__stop__"


def test_your_own_key_goes_before_the_open_overlay(own, monkeypatch):
    w = own
    monkeypatch.setattr(w.overlay, "layer", lambda: {"5": "__ov:slot:4", "q": "__ov:prev"})
    w.hkctl.register_hotkeys()
    assert w.registered[-1]["5"] == "__ov:slot:4"
    w.down.add(winkeys.parse("f13")[1])
    w.hkctl.on_hotkey(numberkeys.HOLD)
    assert w.registered[-1]["5"] == numberkeys.DIGIT + "5"
    assert w.registered[-1]["q"] == "__ov:prev"


def test_own_combos_keep_the_keys_ctrl_and_alt():
    assert numberkeys.own_combos("ctrl+x")["ctrl+num 5"] == numberkeys.DIGIT + "5"
    assert "alt+5" in numberkeys.own_combos("alt+x")
    assert "alt+num 5" not in numberkeys.own_combos("alt+x")
    assert "5" not in numberkeys.own_combos("5")   # (it can't be typed while it's held)
    for key in ("caps lock", "x", "ctrl+x", "alt+x", "pad:rb"):
        assert all(winkeys.check(c) == (c, "") for c in numberkeys.own_combos(key)), key


def test_settings_custom_key(board, monkeypatch):
    from soundboard.features.settings import keys
    w, answer = board, ["f13"]

    class Picker:
        def __init__(self, *a, **k):
            self.result_combo = answer[0]

        def exec(self):
            return bool(self.result_combo)
    monkeypatch.setattr(keys, "HotkeyDialog", Picker)
    w.hkctl.numbers.set_held("alt")
    d = SettingsDialog(w, "hotkeys")
    pick = next(c for c in d.findChildren(QComboBox) if c.accessibleName() == "Key to hold")
    own = pick.parentWidget().findChild(QPushButton, "hkbtn")
    assert own.isHidden()
    pick.setCurrentIndex(pick.findData("custom"))   # asks for the key straight away
    assert not own.isHidden() and own.text() == "F13" and w.cfg.number_hotkey == "f13"
    answer[0] = ""   # Cancel keeps the one it had
    own.click()
    assert w.cfg.number_hotkey == "f13" and w.registered[-1]["f13"] == numberkeys.HOLD
    pick.setCurrentIndex(pick.findData("ctrl"))
    assert own.isHidden() and "f13" not in w.registered[-1]
    d.close()
    now = usage.features_now(Config(number_keys="custom", number_hotkey="f13"))
    assert "number-keys-custom" in now and set(now) <= set(usage.FEATURES)
    cfg = Config.from_raw({"number_keys": "custom", "number_hotkey": "f13"})
    assert (cfg.number_keys, cfg.number_hotkey) == ("custom", "f13")
