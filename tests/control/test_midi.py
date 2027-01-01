"""MIDI pad controllers as hotkeys (soundboard.control.hotkeys.midi): the combo format, decoding the
messages, which devices get opened, and pads firing / releasing hotkeys. A fake
winmm backend stands in for real devices."""
import pytest
from PySide6.QtWidgets import QApplication

from soundboard.control.hotkeys import midi, winkeys
from soundboard.features.settings.settings import HotkeyDialog, pretty_key


class FakeWinMM:
    def __init__(self, names=(), busy=()):
        self.names = list(names)
        self.busy = set(busy)
        self.opened: dict[int, str] = {}   # key -> name
        self.on_message = self.on_closed = lambda *_: None

    def devices(self):
        return list(self.names)

    def open(self, index, key):
        name = self.names[index]
        if name in self.busy:
            raise midi.Busy(4, "busy")
        self.opened[key] = name
        return key

    def close(self, handle):
        self.opened.pop(handle, None)

    def hit(self, name, msg):
        """A message from the device called `name` (as winmm would send it)."""
        for key, n in list(self.opened.items()):
            if n == name:
                self.on_message(key, msg)


def note_on(n, vel=100, ch=0):
    return 0x90 | ch | n << 8 | vel << 16


def listen(m):
    got = []
    m.pressed.connect(lambda c: got.append(("press", c)))
    m.released.connect(lambda c: got.append(("release", c)))
    return got


def test_combo_format_round_trips_and_reads_nicely():
    c = midi.make("note", 36, "LPD8")
    assert c == "midi:note 36:LPD8" and midi.is_midi(c)
    assert midi.parse(c) == ("note", 36, "LPD8")
    assert midi.parse("midi:cc 20:MPD218 Port A") == ("cc", 20, "MPD218 Port A")
    assert midi.parse("midi:note 36:Dev:with:colons") == ("note", 36, "Dev:with:colons")
    for bad in ("ctrl+s", "midi:", "midi:note x:LPD8", "midi:bend 3:LPD8", "midi:note 3:"):
        assert midi.parse(bad) is None
    assert pretty_key(c) == "LPD8 note 36"
    assert midi.pretty("midi:pc 3:X") == "X program 3"
    assert midi.short(c) == "♪36" and midi.short("midi:cc 7:X") == "CC7"
    assert not winkeys.parse(c)   # never mistaken for a key combo


def test_decoding_notes_control_changes_and_program_changes():
    assert midi.decode(note_on(36)) == ("press", "note", 36)
    assert midi.decode(note_on(36, ch=9)) == ("press", "note", 36)   # any channel
    assert midi.decode(note_on(36, vel=0)) == ("release", "note", 36)
    assert midi.decode(0x80 | 36 << 8) == ("release", "note", 36)
    assert midi.decode(0xB0 | 20 << 8 | 127 << 16) == ("press", "cc", 20)
    assert midi.decode(0xB0 | 20 << 8) == ("release", "cc", 20)
    assert midi.decode(0xC0 | 5 << 8) == ("press", "pc", 5)
    assert midi.decode(0xF8) is None            # clock
    assert midi.decode(0xD0 | 40 << 8) is None  # aftertouch


def test_only_the_devices_hotkeys_use_are_opened(qapp):
    fake = FakeWinMM(["LPD8", "Keystation 49"])
    m = midi.MidiIn(fake)
    assert fake.opened == {}                    # nothing wanted: nothing held open
    m.want({"LPD8"})
    assert list(fake.opened.values()) == ["LPD8"]   # the keyboard stays free for a DAW
    m.capture(True)                             # the hotkey dialog listens to every one
    assert sorted(fake.opened.values()) == ["Keystation 49", "LPD8"]
    m.capture(False)
    assert list(fake.opened.values()) == ["LPD8"]
    m.want(set())
    assert fake.opened == {} and not m._timer.isActive()


def test_pads_press_and_release(qapp):
    fake = FakeWinMM(["LPD8"])
    m = midi.MidiIn(fake)
    got = listen(m)
    m.want({"LPD8"})
    fake.hit("LPD8", note_on(36))
    fake.hit("LPD8", note_on(36, vel=0))
    fake.hit("LPD8", 0xF8)                      # ignored
    assert got == [("press", "midi:note 36:LPD8"), ("release", "midi:note 36:LPD8")]


def test_a_held_cc_pad_fires_once(qapp):
    fake = FakeWinMM(["Pads"])
    m = midi.MidiIn(fake)
    got = listen(m)
    m.want({"Pads"})
    for v in (127, 100, 90, 0, 0, 127):         # pressure-sensitive pads repeat values
        fake.hit("Pads", 0xB0 | 20 << 8 | v << 16)
    assert [g[0] for g in got] == ["press", "release", "press"]


def test_a_device_another_program_has_is_reported_and_retried(qapp):
    fake = FakeWinMM(["LPD8"], busy={"LPD8"})
    m = midi.MidiIn(fake)
    seen = []
    m.busy_changed.connect(seen.append)
    m.want({"LPD8"})
    assert m.busy == ["LPD8"] and seen == [["LPD8"]] and fake.opened == {}
    assert m._timer.isActive()                  # looked for again
    fake.busy.clear()                           # the DAW closed
    m.sync()
    assert list(fake.opened.values()) == ["LPD8"] and m.busy == [] and seen[-1] == []


def test_unplugged_and_plugged_back_in(qapp):
    fake = FakeWinMM(["LPD8"])
    m = midi.MidiIn(fake)
    got = listen(m)
    m.want({"LPD8"})
    (key,) = fake.opened
    fake.on_closed(key)                         # winmm: the device went away
    fake.names = []
    m.sync()
    assert fake.opened == {}
    fake.names = ["LPD8"]
    m.sync()
    fake.hit("LPD8", note_on(40))
    assert got == [("press", "midi:note 40:LPD8")]


def test_closing_a_device_lets_go_of_the_pads_held_on_it(qapp):
    """Turned off (or no longer wanted) while a hold-to-play pad is down: no note-off
    will ever come, so closing it releases what was held."""
    fake = FakeWinMM(["LPD8"])
    m = midi.MidiIn(fake)
    got = listen(m)
    m.want({"LPD8"})
    fake.hit("LPD8", note_on(36))
    fake.hit("LPD8", note_on(37))
    fake.hit("LPD8", note_on(37, vel=0))
    fake.hit("LPD8", 0xC0 | 5 << 8)             # program change: nothing to release
    (key,) = fake.opened
    fake.on_closed(key)                         # switched off
    fake.names = []
    m.sync()
    assert got[-1] == ("release", "midi:note 36:LPD8")
    assert [g for g in got if g[0] == "release"] == [("release", "midi:note 37:LPD8"),
                                                     ("release", "midi:note 36:LPD8")]


def test_two_of_the_same_controller_are_told_apart(qapp):
    fake = FakeWinMM(["LPD8", "LPD8"])
    m = midi.MidiIn(fake)
    assert m.devices() == ["LPD8", "LPD8 (2)"]
    got = listen(m)
    m.want({"LPD8 (2)"})
    assert len(fake.opened) == 1
    (key,) = fake.opened
    fake.on_message(key, note_on(36))
    assert got == [("press", "midi:note 36:LPD8 (2)")]


def test_hotkeys_fire_and_release_actions_from_pads(qapp):
    fake = FakeWinMM(["LPD8"])
    hk = winkeys.Hotkeys(midi.MidiIn(fake))
    try:
        fired, released = [], []
        hk.fired.connect(fired.append)
        hk.released.connect(released.append)
        hk.register({"midi:note 36:LPD8": "sound1", "midi:note 37:Other": "sound2"})
        assert list(fake.opened.values()) == ["LPD8"]
        fake.hit("LPD8", note_on(36))
        fake.hit("LPD8", note_on(38))           # not a hotkey
        fake.hit("LPD8", note_on(36, vel=0))
        assert fired == ["sound1"] and released == ["sound1"]
        hk.pause()                              # the hotkey dialog: pads stop firing
        assert fake.opened == {}
    finally:
        hk.stop()


def test_the_hotkey_dialog_takes_a_pad_hit(qapp):
    fake = FakeWinMM(["LPD8"])
    hk = winkeys.Hotkeys(midi.MidiIn(fake))
    try:
        d = HotkeyDialog(hk)
        assert "LPD8" in d.pads_note.text()
        d.show()
        fake.hit("LPD8", note_on(36))
        assert d.result_combo == "midi:note 36:LPD8" and d.result() == d.DialogCode.Accepted
        assert fake.opened == {}                # listening stopped with the dialog

        d = HotkeyDialog(hk, pads=False)
        d.show()
        assert fake.opened == {} and d.pads_note.isHidden()
        d.reject()
    finally:
        hk.stop()


def test_the_hotkey_dialog_says_when_a_pad_is_busy(qapp):
    fake = FakeWinMM(["LPD8"], busy={"LPD8"})
    hk = winkeys.Hotkeys(midi.MidiIn(fake))
    try:
        d = HotkeyDialog(hk)
        assert "another program" in d.pads_note.text()
        d.reject()
    finally:
        hk.stop()


def test_a_slow_device_list_doesnt_block_the_ui(qapp):
    """winmm can take seconds to list devices (it froze the hotkey dialog): the real
    backend is read on a thread, and the device opens once the list comes back."""
    import threading
    import time

    from conftest import process_events
    gate = threading.Event()

    class Slow(FakeWinMM):
        slow = True

        def devices(self):
            gate.wait(5)
            return super().devices()

    w = Slow(["LPD8"])
    m = midi.MidiIn(w)
    t = time.monotonic()
    m.capture(True)
    assert time.monotonic() - t < 0.5 and not w.opened
    gate.set()
    assert process_events(qapp, lambda: w.opened, 5)
    m.capture(False)


def test_the_hotkey_dialog_takes_bare_f12(qapp):
    """F12 alone is a usual soundboard key: Windows won't register it, so winkeys
    watches it instead, and the picker takes it like any other key."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    hk = winkeys.Hotkeys(midi.MidiIn(FakeWinMM([])))
    try:
        d = HotkeyDialog(hk, pads=False)
        d.show()
        QApplication.sendEvent(d, QKeyEvent(QEvent.KeyPress, Qt.Key_F12, Qt.NoModifier,
                                            0, 0x7B, 0))
        assert d.result_combo == "f12"
    finally:
        hk.stop()


# --- devices that won't open

class WontOpen(FakeWinMM):
    """winmm lists it, and says error 1 when it's opened."""
    error = 1

    def open(self, index, key):
        if self.error:
            raise OSError(self.error, f"midiInOpen failed ({self.error})")
        return super().open(index, key)


def _again(m):
    """The next try, without its wait."""
    m._retry_failed_now()
    m.sync()


def test_a_device_that_wont_open_is_said_and_let_go_of(qapp):
    fake = WontOpen(["LPD8"])
    m = midi.MidiIn(fake)
    seen = []
    m.failed_changed.connect(seen.append)
    m.want({"LPD8"})
    assert seen == []                           # it may only just have been plugged in
    _again(m)
    assert m.failed == ["LPD8"] and seen == [["LPD8"]] and m.busy == []
    m.sync()                                    # (waiting for its next try: still so)
    _again(m)
    assert seen == [["LPD8"]]                   # said once
    fake.error = 0
    _again(m)
    assert m.failed == [] and seen[-1] == [] and list(fake.opened.values()) == ["LPD8"]


def test_the_hotkey_dialog_says_when_a_pad_wont_open(qapp):
    hk = winkeys.Hotkeys(midi.MidiIn(WontOpen(["LPD8 <b>"])))
    try:
        d = HotkeyDialog(hk)
        _again(hk.midi)
        text = d.pads_note.text()
        assert "can't open LPD8 &lt;b&gt;" in text and "hit a pad" not in text
        d.reject()
    finally:
        hk.stop()


@pytest.mark.parametrize("lang", ["en", "de"])
def test_the_hotkey_dialog_gets_each_new_height_in_one_go(qapp, lang):
    """Its words change while it's open (a pad turns busy, won't open, is unplugged; a key
    that needs a warning). Qt's layout gave it a height without what wrapped words need, then
    it got the right one (Windows: "Unable to set geometry"), and it never got shorter."""
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtGui import QKeyEvent
    from soundboard import i18n
    was = i18n.current()
    i18n.set_language(lang)
    long = ["Akai Professional MPD218 Port A Studio", "Novation Launchkey Mini MK3 MIDI 2"]
    fake = WontOpen()
    fake.error = 0
    hk = winkeys.Hotkeys(midi.MidiIn(fake))
    heights = []

    class Heights(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Resize:
                heights.append(ev.size().height())
            return False
    watch = Heights()

    def settle():
        for _ in range(10):
            qapp.processEvents()

    def right(d):
        """At most one resize, to what its words need."""
        settle()
        assert d.height() == d.layout().totalHeightForWidth(d.width())
        assert heights in ([], [d.height()])
        heights.clear()
        return d.height()
    try:
        d = HotkeyDialog(hk)
        d.show()
        opened = right(d)
        d.installEventFilter(watch)
        fake.names, fake.busy = long, set(long)
        hk.midi.sync()
        assert right(d) > opened
        fake.busy, fake.error = set(), 1       # in one go: not busy any more...
        hk.midi.sync()
        right(d)
        _again(hk.midi)                        # ...and they won't open
        assert right(d) > opened
        fake.names, fake.error = ["LPD8"], 0
        fake.busy = {"LPD8"}                   # busy, and nothing that won't open: both lists
        hk.midi.sync()
        assert right(d) > opened
        fake.names = []
        hk.midi.sync()
        assert right(d) == opened              # shorter again
        QApplication.sendEvent(d, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F,
                                            Qt.KeyboardModifier.NoModifier, 0, 0x46, 0))
        assert "<b>F</b>" in d.hint.text() and right(d) > opened
        d.reject()
    finally:
        i18n.set_language(was)
        hk.stop()


def test_a_pad_opening_after_error_seven_reports_recovery(qapp, monkeypatch):
    sent = []
    monkeypatch.setattr(midi.usage, "used_once", sent.append)
    fake = WontOpen(["Private pad"])
    fake.error = 7
    m = midi.MidiIn(fake)
    try:
        m.want({"Private pad"})
        _again(m)
        assert m.failed == ["Private pad"] and not m.busy and not sent
        fake.error = 0
        _again(m)
        assert m._open and not m.failed
        assert sent == ["midi-open-recovered"]
        assert sent[0] in midi.usage.FEATURES
    finally:
        m.close_all()


def test_why_it_wont_open_is_counted_as_a_fixed_word(qapp, monkeypatch):
    from soundboard.core.reports import usage
    sent = []
    monkeypatch.setattr(midi.usage, "failed", lambda *a: sent.append(a))
    fake = WontOpen(["My secret pad"])
    m = midi.MidiIn(fake)
    m.want({"My secret pad"})
    _again(m)
    fake.error = 7
    _again(m)
    fake.error = 1234
    _again(m)
    assert sent == [("midi-open", "error"), ("midi-open", "no-memory"), ("midi-open", "other")]
    assert "midi-open" in usage.FAILED
    assert all(usage._DETAIL.fullmatch(w) for w in midi.OPEN_FAILS.values())
    from pathlib import Path
    doc = (Path(__file__).parents[2] / "SECURITY.md").read_text(encoding="utf-8")
    assert all(f"`{w}`" in doc or f"`{w}`:" in doc for w in ("midi-open", "other",
                                                             *midi.OPEN_FAILS.values()))
