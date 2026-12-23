"""Gamepads as hotkeys (soundboard.control.hotkeys.pads) and driving the overlay with one.
A fake pad stands in for real ones: no gamepad is read here."""
import time

import pytest
from PySide6.QtCore import QRectF

from conftest import process_events
from soundboard.control.hotkeys import pads, winkeys
from soundboard.control.hotkeys.pads import Matcher, PadIn, Reading, _Reader
from soundboard.features.settings.settings import HotkeyDialog, pretty_key
from soundboard.features.sounds.overlays import overlaypad
from soundboard.features.sounds.overlays.overlaysettings import OverlaySettings


class FakePads:
    """`now`: pad -> what it says. Taking one out unplugs it."""

    def __init__(self, *keys, maker=0):
        self.now = {k: Reading() for k in keys}
        self.scans = self.reads = 0
        self._maker = maker

    def scan(self):
        self.scans += 1
        return list(self.now)

    def read(self, key):
        self.reads += 1
        return self.now.get(key)

    def maker(self, _key):
        return self._maker

    def hold(self, *buttons, key="x0", **kw):
        self.now[key] = Reading(buttons, **kw)


@pytest.fixture(autouse=True)
def _xbox_names():
    pads.playstation = False
    yield
    pads.playstation = False


@pytest.fixture
def reader():
    """(the fake pads, look() -> what was told since the last one)"""
    fake, told = FakePads("x0"), []
    r = _Reader(fake, lambda b, down: told.append(("+" if down else "-") + b))
    clock = [0.0]

    def look(seconds=0.03):
        told.clear()
        clock[0] += seconds
        r.look(clock[0])
        return [t for t in told if t not in ("+xbox", "+ps") and t[1] != "#"]
    look()
    return fake, look


def test_combos_read_nicely_and_only_real_buttons_parse():
    assert pads.parse("pad:rt") == ("", "rt") and pads.parse("pad:view+rb") == ("view", "rb")
    for bad in ("ctrl+s", "pad:", "pad:zz", "pad:a+a", "pad:+a", "pad:a+", "pad:x+y+a",
                "pad:b0", "pad:b33", "pad:lup"):
        assert pads.parse(bad) is None, bad
    assert pretty_key("pad:view+rb") == "Gamepad View + RB"
    assert pads.short("pad:b5") == "Button 5"
    pads.playstation = True
    assert pads.short("pad:view+a") == "Share + Cross"


def test_a_saved_pad_hotkey_is_kept_and_a_broken_one_refused():
    assert winkeys.check("pad:view+rb") == ("pad:view+rb", "")
    good, why = winkeys.check("pad:nope")
    assert not good and why
    assert not winkeys.everyday("pad:a") and winkeys.from_device("pad:a")


def test_xbox_and_other_pads_give_the_same_buttons():
    # a PlayStation pad: Cross is winmm's second button, the hat up and right, the stick up
    r = pads.joy_reading(pads.SONY, 0b10, 4500, 0.5, 0.0)
    assert r.buttons == {"a", "up", "right"} and r.y == 1 and r.x == 0
    # A on a Switch pad is the one with A on it
    assert pads.joy_reading(pads.NINTENDO, 0b10, 0xFFFF, 0.5, 0.5).buttons == {"a"}
    # one nobody knows: numbers
    assert pads.joy_reading(0x1234, 0b10001, 0xFFFF, 0.5, 0.5).buttons == {"b1", "b5"}


def test_device_paths_by_cable_and_bluetooth():
    assert pads.usb_id(r"\\?\HID#VID_045E&PID_028E&IG_00#7&1&0&0000#{x}") == (0x045E, 0x028E)
    assert pads.usb_id(r"\\?\HID#{00001124-0000-1000-8000-00805f9b34fb}_VID&0002054c"
                       r"_PID&0ce6&Col01#8&2#{x}") == (0x054C, 0x0CE6)
    assert pads.usb_id(r"\\?\ACPI#VMBUS") is None


def test_buttons_triggers_and_the_stick_go_down_and_up_once(reader):
    fake, look = reader
    fake.hold("a")
    assert look() == ["+a"] and look() == []
    fake.hold(rt=0.6)
    assert look() == ["-a", "+rt"]
    fake.hold(rt=0.4)   # a trigger wavering round the middle isn't a second press
    assert look() == []
    fake.hold(x=0.9, y=0.3)
    assert look() == ["-rt", "+lright"]
    fake.hold(x=0.5)
    assert look() == []
    fake.hold(x=0.1)
    assert look() == ["-lright"]


def test_unplugged_while_held_lets_go_and_it_works_again_after(reader):
    fake, look = reader
    fake.hold("rb")
    assert look() == ["+rb"]
    fake.now.clear()
    assert look() == ["-rb"]
    fake.hold("rb")          # back, with the button still held: that's not a press
    assert look(pads.SCAN_S) == [] and look() == []
    fake.hold()
    look()
    fake.hold("rb")
    assert look() == ["+rb"]


def test_two_pads_seeing_one_press_is_one_press(reader):
    """A PlayStation pad and the pretend Xbox one some programs make of it."""
    fake, look = reader
    fake.now["j0"] = Reading()
    look(pads.SCAN_S)
    fake.hold("a")
    fake.hold("a", key="j0")
    assert look() == ["+a"]
    fake.hold()
    assert look() == []
    fake.hold(key="j0")
    assert look() == ["-a"]


def test_no_pad_connected_is_only_looked_for_now_and_then():
    fake = FakePads()
    r = _Reader(fake, lambda *_: None)
    for i in range(200):
        r.look(i * 0.03)
    assert fake.scans == 2 and fake.reads == 0


def test_nothing_runs_until_a_hotkey_uses_a_pad(qapp):
    fake = FakePads("x0")
    pad = PadIn(fake)
    hk = winkeys.Hotkeys(pads_in=pad)
    fired, let_go = [], []
    hk.fired.connect(fired.append)
    hk.released.connect(let_go.append)
    try:
        hk.register({"f9": "x"})
        time.sleep(0.1)
        assert not pad.running and fake.scans == 0
        hk.register({"pad:rt": "boom"})
        assert process_events(qapp, lambda: pad.count == 1, timeout=3) is not False
        fake.hold(rt=1.0)
        process_events(qapp, lambda: fired, timeout=3)
        fake.hold()
        process_events(qapp, lambda: let_go, timeout=3)
        assert fired == ["boom"] and let_go == ["boom"]
        hk.register({"f9": "x"})
        time.sleep(0.1)
        reads = fake.reads
        time.sleep(0.15)
        assert fake.reads == reads and not pad.running   # the thread ended
    finally:
        hk.stop()


def test_stopping_lets_go_of_a_held_button(qapp):
    fake = FakePads("x0")
    pad, got = PadIn(fake), []
    pad.pressed.connect(lambda b: got.append("+" + b))
    pad.released.connect(lambda b: got.append("-" + b))
    pad.want(True)
    process_events(qapp, lambda: pad.count, timeout=3)
    fake.hold("a")
    process_events(qapp, lambda: got, timeout=3)
    pad.close_all()
    assert got == ["+a", "-a"]


def test_a_broken_driver_doesnt_end_it(qapp, monkeypatch):
    monkeypatch.setattr(pads, "SCAN_S", 0.02)
    fake = FakePads("x0")
    good, fake.scan = fake.scan, lambda: 1 / 0
    pad = PadIn(fake)
    pad.want(True)
    time.sleep(0.1)
    fake.scan = good
    process_events(qapp, lambda: pad.count, timeout=3)
    assert pad.count == 1
    pad.close_all()


# ---------------------------------------------------------------------- pairs
def test_a_pair_goes_before_the_button_on_its_own():
    m = Matcher()
    m.set({"pad:view+rb": "overlay", "pad:rb": "boom"})
    assert m.press("view") == [] and m.press("rb") == ["overlay"]
    assert m.release("rb") == ([], ["overlay"])
    m.release("view")
    assert m.press("rb") == ["boom"]


def test_a_button_that_starts_a_pair_fires_on_its_own_when_let_go():
    m = Matcher()
    m.set({"pad:view": "overlay", "pad:view+a": "boom"})
    assert m.press("view") == []
    assert m.release("view") == (["overlay"], ["overlay"])
    m.press("view")
    assert m.press("a") == ["boom"]
    assert m.release("a") == ([], ["boom"]) and m.release("view") == ([], [])


def test_a_hotkey_that_lasts_while_held_starts_at_once():
    m = Matcher()
    m.set({"pad:view": "voice", "pad:view+a": "boom"}, holds={"voice"})
    assert m.press("view") == ["voice"] and m.release("view") == ([], ["voice"])


def test_a_button_still_works_while_the_game_holds_others():
    m = Matcher()
    m.set({"pad:a": "boom"})
    m.press("lt")
    assert m.press("a") == ["boom"]


def test_a_release_is_told_after_the_hotkeys_changed():
    m = Matcher()
    m.set({"pad:rt": "boom"})
    m.press("rt")
    m.set({})
    assert m.release("rt") == ([], ["boom"])


# ---------------------------------------------------------------------- the dialog
def test_the_hotkey_dialog_takes_a_button_and_a_pair(qapp):
    fake = FakePads("x0")
    hk = winkeys.Hotkeys(pads_in=PadIn(fake))
    try:
        for held, want in ((["rt"], "pad:rt"), (["view", "rb"], "pad:view+rb")):
            fake.hold()
            d = HotkeyDialog(hk, gamepad_only=True)
            d.show()
            process_events(qapp, lambda: hk.pads.count, timeout=3)
            for i in range(len(held)):
                fake.hold(*held[:i + 1])
                process_events(qapp, lambda d=d, n=i + 1: len(d._pad_down) == n, timeout=3)
            assert d.result_combo is None       # not until it's let go
            fake.hold()
            process_events(qapp, lambda d=d: d.result_combo, timeout=3)
            assert d.result_combo == want
            assert not hk.pads.running
    finally:
        hk.stop()


def test_a_tabs_own_key_cant_be_a_gamepad(qapp):
    hk = winkeys.Hotkeys(pads_in=PadIn(FakePads("x0")))
    try:
        d = HotkeyDialog(hk, pads=False)
        assert not hk.pads.running
        d.reject()
    finally:
        hk.stop()


# ---------------------------------------------------------------------- settings
def test_overlay_settings_keep_good_buttons_and_drop_junk():
    preset = {"id": "p", "name": "P", "cols": 2, "rows": 1, "slots": ["s0", "s1"],
              "pads": {"0": "pad:rt", "1": "pad:rt", "7": "pad:x", "x": "pad:y", "2": 5}}
    s = OverlaySettings.from_dict({"presets": [preset], "pad_play": "pad:rs",
                                   "pad_close": "f9"})
    assert s.presets[0]["pads"] == {"0": "pad:rt"}
    assert (s.pad_play, s.pad_close) == ("pad:rs", "pad:b")
    assert OverlaySettings.from_dict(s.to_dict()) == s
    same = OverlaySettings.from_dict({"pad_play": "pad:b"})
    assert (same.pad_play, same.pad_close) == ("pad:a", "pad:b")


def test_step_goes_to_the_nearest_that_way_and_stays_at_the_edge():
    t = {f"{x}{y}": QRectF(x * 10, y * 10, 8, 8) for x in range(3) for y in range(3)}
    assert overlaypad.step(t, "00", "right") == "10"
    assert overlaypad.step(t, "00", "down") == "01"
    assert overlaypad.step(t, "00", "left") == "00"
    del t["11"]                         # a gap (an empty tile) is stepped over
    assert overlaypad.step(t, "01", "right") == "21"
