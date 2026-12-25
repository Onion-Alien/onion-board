import types
import pytest

from soundboard.control.hotkeys import winkeys as wk


@pytest.mark.parametrize("combo, mods, vk", [
    ("ctrl+alt+s", wk.MOD_CONTROL | wk.MOD_ALT, ord("S")),
    ("f5", 0, 0x74),
    ("shift+num 1", wk.MOD_SHIFT, 0x61),
    ("windows+esc", wk.MOD_WIN, 0x1B),
    ("Ctrl+Alt+S", wk.MOD_CONTROL | wk.MOD_ALT, ord("S")),     # case-insensitive
    ("control+escape", wk.MOD_CONTROL, 0x1B),                   # aliases
    ("ctrl+vk1b", wk.MOD_CONTROL, 0x1B),                        # raw vk fallback
    ("ctrl++", wk.MOD_CONTROL, 0xBB),                           # "+" key itself
])
def test_parse(combo, mods, vk):
    assert wk.parse(combo) == (mods, vk)


@pytest.mark.parametrize("combo", ["", "ctrl", "ctrl+", "nope", "ctrl+vkzz", "ctrl+alt"])
def test_parse_rejects_garbage(combo):
    assert wk.parse(combo) is None


@pytest.mark.parametrize("combo", ["ctrl+alt+s", "f5", "shift+num 1", "windows+esc",
                                   "alt+page down", "ctrl+alt+shift+windows+a", "=", "num ."])
def test_combo_name_round_trips(combo):
    mods, vk = wk.parse(combo)
    assert wk.combo_name(mods, vk) == combo


def test_unknown_vk_gets_hex_name_that_parses_back():
    name = wk.combo_name(wk.MOD_ALT, 0xE5)
    assert name == "alt+vke5"
    assert wk.parse(name) == (wk.MOD_ALT, 0xE5)


def test_every_letter_and_digit_is_a_key():
    for c in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert wk.parse(c) is not None


# ---------------------------------------------------------------- SendInput records

def test_key_sequence_orders_modifiers_around_the_key():
    down = wk.key_sequence("ctrl+shift+v", up=False)
    up = wk.key_sequence("ctrl+shift+v", up=True)
    assert down == [(0x11, False), (0x10, False), (ord("V"), False)]
    assert up == [(ord("V"), True), (0x10, True), (0x11, True)]
    assert wk.key_sequence("nope", up=False) is None


@pytest.mark.windows   # SendInput
def test_key_input_record_flags():
    plain = wk.key_input(ord("V"), up=False)
    assert plain.type == wk.INPUT_KEYBOARD and plain.ki.wVk == ord("V")
    assert plain.ki.dwFlags == 0 and plain.ki.wScan != 0
    ext_up = wk.key_input(0x2E, up=True)                  # Delete: extended key
    assert ext_up.ki.dwFlags == wk.KEYEVENTF_KEYUP | wk.KEYEVENTF_EXTENDEDKEY


# ---------------------------------------------------------------- live registration

def _registered(qapp, hk, mapping) -> dict:
    """Register `mapping` and wait for what the hotkey thread says of each combo."""
    from conftest import process_events
    got = []
    hk.failed_changed.connect(got.append)
    hk.register(mapping)
    assert process_events(qapp, lambda: got, 3)
    hk.failed_changed.disconnect(got.append)
    return got[-1]


@pytest.mark.windows   # RegisterHotKey
@pytest.mark.parametrize("share, grab, key", [(False, False, 18), (True, False, 19),
                                              (True, True, 20)])   # side by side: a key each
def test_a_hotkey_another_program_holds_is_watched_and_works(qapp, monkeypatch, share, grab,
                                                             key):
    """Windows shows a combo another program registered to nobody else, not even as raw
    input: the hotkey was dead. Whether its key is down can still be asked, so it's
    watched, in every mode, and goes back to normal once the other program lets go."""
    from conftest import process_events
    combo, vk = f"ctrl+alt+shift+f{key}", 0x6F + key      # nothing on a PC uses these
    down: set[int] = set()
    monkeypatch.setattr(wk, "is_down", lambda vk: vk in down)
    other, hk = wk.Hotkeys(), wk.Hotkeys()                # one thread can't take another's
    fired, released = [], []
    hk.fired.connect(fired.append)
    hk.released.connect(released.append)
    try:
        assert _registered(qapp, other, {combo: "x"}) == {combo: ""}
        hk.share, hk.grab = share, {combo} if grab else set()
        assert _registered(qapp, hk, {combo: "y"}) == {combo: ""}   # it works: nothing to say
        assert hk._watched == {(7, vk): "y"} and not hk._shared
        down.update({0x11, 0x12, 0x10, vk})
        assert process_events(qapp, lambda: fired, 3) and fired == ["y"]
        down.clear()
        assert process_events(qapp, lambda: released, 3) and released == ["y"]
        _registered(qapp, other, {})                      # the other program lets go
        assert _registered(qapp, hk, {combo: "y"}) == {combo: ""}
        assert not hk._watched and not hk._watch_timer
    finally:
        for h in (other, hk):
            _registered(qapp, h, {})
            h.stop()


@pytest.mark.windows   # RegisterHotKey
@pytest.mark.parametrize("share", [False, True])
def test_hotkeys_that_can_never_work_say_the_true_reason(qapp, share):
    """No other program is to blame for a key no keyboard has, or one Windows keeps."""
    hk = wk.Hotkeys()
    hk.share = share
    try:
        got = _registered(qapp, hk, {"foo": "a", "vk999": "b", "vk01": "c", "windows+l": "d",
                                     "ctrl+alt+delete": "e", "ctrl+alt+shift+f23": "f"})
        assert got == {"foo": "unreadable", "vk999": "unreadable", "vk01": "unreadable",
                       "windows+l": "windows", "ctrl+alt+delete": "windows",
                       "ctrl+alt+shift+f23": ""}
        assert all(wk.check(c)[1] for c, why in got.items() if why)   # words to show for each
    finally:
        _registered(qapp, hk, {})
        hk.stop()


def test_hotkey_thread_survives_a_failing_message_and_reports_its_end(qapp, monkeypatch):
    import time
    calls = []

    def boom(self, msg, actions):
        calls.append(msg.message)
        raise RuntimeError("bad message")

    monkeypatch.setattr(wk.Hotkeys, "_handle", boom)
    h = wk.Hotkeys()
    h.register({})
    h.register({})
    deadline = time.monotonic() + 3
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(calls) == 2 and h.alive                   # the first failure didn't end it
    h.stop()
    deadline = time.monotonic() + 3
    while h.alive and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not h.alive                                    # `alive` is false once it's gone


@pytest.mark.windows   # RegisterHotKey, PostThreadMessage
def test_hotkey_thread_that_ends_by_itself_starts_again_with_its_keys(qapp):
    """A quit message nobody asked for (or anything else) ending the thread used to
    leave hotkeys dead for the rest of the run, with only "can't reach the hotkey
    thread" in the log on every later register."""
    from conftest import process_events
    combo = "ctrl+alt+shift+f23"
    h = wk.Hotkeys()
    got = []
    h.failed_changed.connect(lambda f: got.append(f))
    broken = []
    h.broken.connect(lambda: broken.append(1))
    try:
        h.register({combo: "x"})
        assert process_events(qapp, lambda: got, 3)
        old = h._tid
        wk.user32.PostThreadMessageW(old, 0x0012, 0, 0)   # WM_QUIT, not from stop()
        assert process_events(qapp, lambda: h.alive and h._tid != old and len(got) >= 2, 3)
        assert got[-1] == {combo: ""} and not broken   # back, and it has the key again
        assert not wk._probe(*wk.parse(combo))              # ...really: nobody else can take it
    finally:
        h.stop()


def test_hotkey_thread_gives_up_and_says_so_after_its_restarts(qapp, monkeypatch):
    h = wk.Hotkeys()
    h.stop()
    import time
    deadline = time.monotonic() + 3
    while h.alive and time.monotonic() < deadline:
        time.sleep(0.01)
    h._stopping = False                       # as if it had died by itself
    monkeypatch.setattr(h, "_start", lambda: False)
    broken = []
    h.broken.connect(lambda: broken.append(1))
    for _ in range(wk.Hotkeys.RESTARTS + 2):
        h.register({"f13": "x"})
    assert broken == [1]                      # told once, not on every register
    assert h._restarts == 1                   # a thread that won't start isn't retried
    h._broken, h._restarts = False, wk.Hotkeys.RESTARTS
    h.register({"f13": "x"})                  # out of restarts: no new try, just broken
    assert h._restarts == wk.Hotkeys.RESTARTS and broken == [1, 1]


def _no_getmessage(monkeypatch, on):
    """GetMessage as on the few PCs where it fails for every thread while PeekMessage works."""
    import ctypes
    real = wk.user32.GetMessageW

    def get(*a):
        got = real(*a) if not on() else -1
        if on():   # (also for the message that was being waited for)
            ctypes.set_last_error(1400)
            return -1
        return got
    monkeypatch.setattr(wk.user32, "GetMessageW", get)


@pytest.mark.windows   # RegisterHotKey, the message queue
@pytest.mark.parametrize("share", [False, True])
@pytest.mark.parametrize("late", [False, True])
def test_hotkeys_go_on_when_getmessage_fails(qapp, monkeypatch, caplog, share, late):
    """It ended the thread, and every new one: hotkeys were dead until a restart of the app."""
    from conftest import process_events
    failing = [not late]
    _no_getmessage(monkeypatch, lambda: failing[0])
    combo = "ctrl+alt+shift+f23"
    h = wk.Hotkeys()
    h.share, h.grab = share, {combo}      # (kept, so it's a WM_HOTKEY either way)
    broken, fired = [], []
    h.broken.connect(lambda: broken.append(1))
    h.fired.connect(fired.append)
    try:
        assert _registered(qapp, h, {combo: "x"}) == {combo: ""}
        tid = h._tid
        failing[0] = True
        for n in (1, 2):                  # as Windows posts it for a press
            wk.user32.PostThreadMessageW(h._tid, wk.WM_HOTKEY, 1, 0)
            assert process_events(qapp, lambda n=n: len(fired) >= n - late, 3)
        assert _registered(qapp, h, {combo: "y"}) == {combo: ""}   # new keys work as well
        assert h.alive and h._tid == tid and not broken
    finally:
        h.stop()
    assert process_events(qapp, lambda: not h.alive, 3)   # and it still closes at once
    said = [r for r in caplog.records if "GetMessage failed" in r.getMessage()]
    assert [(r.why, r.code) for r in said] == [("refused", 1400)]   # once, with the number


@pytest.mark.windows   # the message queue
def test_hotkeys_come_back_by_themselves_after_the_quick_tries(qapp, monkeypatch, caplog):
    """Three restarts, then nothing until the app was restarted, whatever had passed since."""
    from conftest import process_events
    monkeypatch.setattr(wk.Hotkeys, "RETRY_MS", 50)
    bad = [True]
    _no_getmessage(monkeypatch, lambda: bad[0])
    peek = wk.user32.PeekMessageW
    monkeypatch.setattr(wk.user32, "PeekMessageW", lambda *a: 0 if bad[0] and a[4] else peek(*a))
    combo = "ctrl+alt+shift+f23"
    h = wk.Hotkeys()
    broken, got = [], []
    h.broken.connect(lambda: broken.append(1))
    h.failed_changed.connect(got.append)
    try:
        h.register({combo: "x"})
        assert process_events(qapp, lambda: broken, 5)
        assert {r.why for r in caplog.records if hasattr(r, "why")} == {"refused", "no-queue"}
        process_events(qapp, lambda: False, 0.3)          # a few slow tries, all in vain
        assert broken == [1] and not got                  # said once
        bad[0] = False
        assert process_events(qapp, lambda: got, 3)
        assert got[-1] == {combo: ""} and h.alive         # with its keys, nobody asked
    finally:
        h.stop()


def test_no_room_for_a_hotkey_thread_is_tried_again_later(qapp, monkeypatch):
    from conftest import process_events
    monkeypatch.setattr(wk.Hotkeys, "RETRY_MS", 50)
    real = wk.threading.Thread.start
    full = [True]

    def start(self):
        if full[0] and self.name == "hotkeys":
            raise RuntimeError("can't start new thread")
        real(self)
    monkeypatch.setattr(wk.threading.Thread, "start", start)
    h = wk.Hotkeys()                      # doesn't raise: the app still opens
    broken = []
    h.broken.connect(lambda: broken.append(1))
    try:
        h.register({})
        assert broken == [1] and not h.alive
        full[0] = False
        assert process_events(qapp, lambda: h.alive, 3)
    finally:
        h.stop()


def test_a_thread_that_ran_a_while_gets_its_quick_tries_back(qapp, monkeypatch):
    from conftest import process_events
    h = wk.Hotkeys()
    h.stop()
    assert process_events(qapp, lambda: not h.alive, 3)
    h._stopping, h._broken, h._restarts = False, True, wk.Hotkeys.RESTARTS
    h._since -= wk.Hotkeys.STEADY_S + 1
    try:
        assert h._revive("test") and h.alive
        assert h._restarts == 1 and not h._broken
    finally:
        h.stop()


@pytest.mark.windows   # RegisterHotKey
def test_a_thread_that_comes_up_late_takes_the_keys_itself(qapp, monkeypatch):
    """Windows can hold a new thread up for 10 s and more (a DLL loading from a slow
    disk). The keys set meanwhile are its to take: no second thread, no "broken"."""
    import threading

    from conftest import process_events
    up, loops, real = threading.Event(), [], wk.Hotkeys._loop

    def late(self):
        loops.append(1)
        up.wait(10)
        real(self)
    monkeypatch.setattr(wk.Hotkeys, "_loop", late)
    monkeypatch.setattr(wk.Hotkeys, "UP_S", 0.05, raising=False)
    h = wk.Hotkeys()
    got, broken = [], []
    h.failed_changed.connect(got.append)
    h.broken.connect(lambda: broken.append(1))
    try:
        h.register({"ctrl+shift+f21": "a"})
        h._try_again()
        assert not h.alive and not broken and loops == [1]
        up.set()
        assert process_events(qapp, lambda: got, 5)
        assert h.alive and list(got[-1]) == ["ctrl+shift+f21"] and loops == [1]
    finally:
        up.set()
        h.stop()


@pytest.mark.windows
def test_one_that_comes_up_after_stop_ends_by_itself(qapp, monkeypatch):
    import threading
    up, ended, real = threading.Event(), threading.Event(), wk.Hotkeys._loop

    def late(self):
        up.wait(10)
        real(self)
        ended.set()
    monkeypatch.setattr(wk.Hotkeys, "_loop", late)
    monkeypatch.setattr(wk.Hotkeys, "UP_S", 0.05, raising=False)
    h = wk.Hotkeys()
    h.stop()
    up.set()
    assert ended.wait(5) and not h.alive


@pytest.mark.windows
def test_a_windows_function_with_a_jump_in_front_is_seen():
    import ctypes
    assert not wk.rewritten(wk.user32.GetMessageW)
    for code, out in ((b"\xe9\0\0\0\0", True), (b"\xff\x25\0\0", True),
                      (b"\x48\xb8\0\0", True), (b"\x40\x53\x48\x83", False),
                      (b"\x48\x89\x5c\x24", False)):
        buf = ctypes.create_string_buffer(code)
        assert wk.rewritten(buf) is out
    assert not wk.rewritten(lambda: 0)


@pytest.mark.windows   # RegisterHotKey
def test_two_spellings_of_one_key_are_not_another_program(qapp):
    from conftest import process_events
    h = wk.Hotkeys()
    got = []
    h.failed_changed.connect(lambda f: got.append(f))
    try:
        h.register({"ctrl+shift+f22": "a", "Shift+Ctrl+F22": "b"})
        assert process_events(qapp, lambda: got, 3)
        assert not any(got[-1].values()) and not h._watched
    finally:
        h.stop()


def test_numpad_plus_round_trips():
    """Its old name "num +" contained the separator, so it could never be registered."""
    vk = wk.VK["num +"]
    name = wk.combo_name(wk.MOD_CONTROL, vk)
    assert "+" not in name.split("+", 1)[1]
    assert wk.parse(name) == (wk.MOD_CONTROL, vk)
    assert wk.parse("ctrl+num +") == (wk.MOD_CONTROL, vk)   # saved by 0.x


@pytest.mark.windows   # the window in front
def test_foreground_monitor_info_shape():
    """Device name plus the monitor's native rectangle; the old name-only call still works."""
    name, rect = wk.foreground_monitor_info()
    assert isinstance(name, str)
    assert rect is None or (len(rect) == 4 and all(isinstance(v, int) for v in rect))
    if rect is not None:
        assert rect[2] > 0 and rect[3] > 0
    assert wk.foreground_monitor() == name


@pytest.mark.parametrize("combo, out", [("f12", True), ("F12", True), ("alt+f12", False),
                                        ("f11", False), ("", False)])
def test_bare_f12_is_windows_own(combo, out):
    assert wk.reserved(combo) is out


def test_bare_f12_is_watched_not_refused(qapp):
    """F12 alone can't be a RegisterHotKey, so it's watched: it works and isn't reported
    as taken (it used to warn on every start)."""
    from conftest import process_events
    from soundboard.control.hotkeys import midi
    from test_midi import FakeWinMM
    hk = wk.Hotkeys(midi.MidiIn(FakeWinMM([])))
    got = []
    hk.failed_changed.connect(got.append)
    try:
        hk.register({"f12": "sound:a", "f11": "sound:b"})
        assert process_events(qapp, lambda: got)
        assert not any(got[-1].values()) and hk._watched == {(0, 0x7B): "sound:a"}
        assert hk._watch_timer
        hk.register({"f11": "sound:b"})
        assert process_events(qapp, lambda: len(got) > 1)
        assert not hk._watched and not hk._watch_timer
    finally:
        hk.stop()


def test_a_watched_key_fires_alone_and_releases(qapp, monkeypatch):
    from PySide6.QtCore import QObject
    hk = wk.Hotkeys.__new__(wk.Hotkeys)
    QObject.__init__(hk)
    hk._watched, hk._watch_seen, hk._watch_down = {(0, 0x7B): "sound:a"}, set(), {}
    down: set[int] = set()
    monkeypatch.setattr(wk, "is_down", lambda vk: vk in down)
    fired, released = [], []
    hk.fired.connect(fired.append)
    hk.released.connect(released.append)
    down.add(0x7B)
    hk._poll_watched()
    hk._poll_watched()                  # still held: once only
    assert fired == ["sound:a"] and not released
    down.clear()
    hk._poll_watched()
    assert released == ["sound:a"]
    down.update({0x11, 0x7B})           # Ctrl+F12 is another hotkey: not this one
    hk._poll_watched()
    down.clear()
    hk._poll_watched()
    assert fired == ["sound:a"] and released == ["sound:a"]


def test_a_watched_letter_types_in_the_boards_text_boxes(monkeypatch):
    hk, held, fired = _shared(monkeypatch, {}, own_front=True, text_focus=True)
    hk._watched, hk._watch_seen, hk._watch_down = {(0, 0x57): "sound:a"}, set(), {}
    held.add(0x57)
    hk._poll_watched()
    assert fired == []
    held.clear()
    hk._poll_watched()
    hk.text_focus = False
    held.add(0x57)
    hk._poll_watched()
    assert fired == ["sound:a"]


# ---------------------------------------------------------------- shared keys (raw input)

@pytest.mark.parametrize("vkey, scan, flags, numlock, out", [
    (0x23, 0x4F, 0, True, 0x61),                # numpad 1 with Num Lock on: Num 1
    (0x23, 0x4F, 0, False, 0x23),               # ...off: End, as Windows says
    (0x23, 0x4F, wk.RI_KEY_E0, True, 0x23),     # the End key itself
    (0x61, 0x4F, 0, True, 0x61),                # already the digit
    (0x57, 0x11, 0, True, 0x57),                # W is W
])
def test_raw_keys_are_named_like_registered_ones(vkey, scan, flags, numlock, out):
    assert wk.raw_vk(vkey, scan, flags, numlock) == out


def _shared(monkeypatch, mapping, down=(), own_front=False, text_focus=False):
    from PySide6.QtCore import QObject
    hk = wk.Hotkeys.__new__(wk.Hotkeys)
    QObject.__init__(hk)
    hk._held, hk._timer = {}, 1                 # a timer already running: none started
    hk._shared = {wk.parse(c): a for c, a in mapping.items()}
    hk.text_focus = text_focus
    held = set(down)
    monkeypatch.setattr(wk, "is_down", lambda vk: vk in held)
    monkeypatch.setattr(wk, "own_window_in_front", lambda: own_front)
    fired = []
    hk.fired.connect(fired.append)
    return hk, held, fired


def test_a_shared_key_fires_once_while_held(monkeypatch):
    hk, held, fired = _shared(monkeypatch, {"w": "sound:a", "ctrl+w": "sound:b"})
    held.add(0x57)
    hk._key_down(0x57)
    hk._key_down(0x57)                          # Windows repeats a held key: once only
    assert fired == ["sound:a"] and hk._held == {0x57: "sound:a"}
    held.clear()
    hk._held.clear()                            # (the held-key timer lets it go)
    held.add(0x11)
    hk._key_down(0x57)                          # Ctrl+W is its own hotkey
    hk._key_down(0x11)                          # a modifier alone is nothing
    assert fired == ["sound:a", "sound:b"]


def test_a_shared_key_needs_its_exact_modifiers(monkeypatch):
    hk, held, fired = _shared(monkeypatch, {"ctrl+f1": "sound:a"})
    hk._key_down(0x70)                          # F1 without Ctrl
    held.update({0x11, 0x10})
    hk._key_down(0x70)                          # Ctrl+Shift+F1
    assert fired == []


def test_typing_in_the_board_itself_doesnt_play_shared_letters(monkeypatch):
    """Shared keys reach the window in front too: in the board's search box, W types."""
    hk, held, fired = _shared(monkeypatch, {"w": "sound:a", "f1": "sound:b",
                                            "ctrl+q": "sound:c"}, own_front=True,
                              text_focus=True)
    hk._key_down(0x57)
    hk._key_down(0x70)                          # F1 doesn't type: it plays
    held.add(0x11)
    hk._key_down(0x51)                          # nor does Ctrl+Q
    assert fired == ["sound:b", "sound:c"]


def test_shared_letters_play_in_the_board_away_from_text_boxes(monkeypatch):
    """The board in front with a pad or tab focused: W plays, as with a grabbed key."""
    hk, held, fired = _shared(monkeypatch, {"w": "sound:a"}, own_front=True)
    hk._key_down(0x57)
    assert fired == ["sound:a"]


def test_text_focus_follows_the_cursor(qapp):
    """Only a text box that takes typing counts: not a button, not a read-only box."""
    from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QPushButton, QSpinBox
    hk = wk.Hotkeys.__new__(wk.Hotkeys)
    ro = QPlainTextEdit()
    ro.setReadOnly(True)
    for w, typing in ((QLineEdit(), True), (QSpinBox(), True), (QPlainTextEdit(), True),
                      (ro, False), (QPushButton(), False), (None, False)):
        hk._focus_changed(w)
        assert hk.text_focus is typing, w


@pytest.mark.windows   # RegisterHotKey and raw input
def test_shared_keys_are_read_not_registered_and_grabbed_ones_still_taken(qapp):
    from conftest import process_events
    shared, grabbed = "ctrl+alt+shift+f22", "ctrl+alt+shift+f21"   # nothing uses these
    a, b = wk.Hotkeys(), wk.Hotkeys()
    got = {"a": None, "b": None}
    a.failed_changed.connect(lambda f: got.__setitem__("a", f))
    b.failed_changed.connect(lambda f: got.__setitem__("b", f))
    try:
        a.share, a.grab = True, {grabbed}
        a.register({shared: "x", grabbed: "y"})
        assert process_events(qapp, lambda: got["a"] is not None, 3)
        assert not any(got["a"].values()) and a._raw_on and set(a._shared.values()) == {"x"}
        b.register({shared: "z", grabbed: "w"})   # b takes keys the old way
        assert process_events(qapp, lambda: got["b"] is not None, 3)
        assert set(b._watched.values()) == {"w"}  # a still holds the grabbed one, not the other
        got["a"] = None
        a.register({shared: "x"})   # b owns it now: watched
        assert process_events(qapp, lambda: got["a"] is not None, 3)
        assert set(a._watched.values()) == {"x"} and not a._shared
        got["a"] = None
        a.share = False
        a.register({})
        assert process_events(qapp, lambda: got["a"] is not None, 3)
        assert not a._raw_on and not a._shared
    finally:
        for h in (a, b):
            h.register({})
        process_events(qapp, lambda: False, 0.2)
        a.stop()
        b.stop()


def test_mouse_button_is_never_an_ordinary_hotkey():
    good, why = wk.check("mouse 4")
    assert good == "" and why
    assert wk.parse("mouse 4") is None   # never handed to RegisterHotKey


def test_shared_combos_with_ctrl_alt_or_windows_are_the_ones_that_can_type():
    """Only a shared combo held with Ctrl, Alt or Windows reaches the board as a
    character (Ctrl+Alt is AltGr); grabbed and registered keys never reach it."""
    m = {"ctrl+alt+num 7": "sound:a", "w": "sound:b", "shift+q": "sound:c",
         "ctrl+alt+s": "stop", "alt+f2": "sound:d", "midi:1:60": "sound:e", "": "x"}
    got = wk.typing_combos(m, share=True)
    assert got == {wk.parse("ctrl+alt+num 7"), wk.parse("ctrl+alt+s"), wk.parse("alt+f2")}
    assert wk.typing_combos(m, share=True, grab={"ctrl+alt+s"}) == got - {wk.parse("ctrl+alt+s")}
    assert wk.typing_combos(m, share=False) == frozenset()


def test_a_ctrl_alt_hotkey_doesnt_also_type_into_the_search_box(qapp, monkeypatch):
    """A Ctrl+Alt+Num 7 hotkey pressed while the search box had the cursor played its sound
    and typed "7" too (on a Polish keyboard the default Stop all, Ctrl+Alt+S, types "ś"):
    the search then hid every pad. The hotkey's character isn't typed; AltGr characters
    that aren't a hotkey (@ on a German keyboard) and Ctrl+C still work."""
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QLineEdit, QPushButton
    hk = wk.Hotkeys.__new__(wk.Hotkeys)
    QObject.__init__(hk)
    hk._typing_combos = wk.typing_combos({"ctrl+alt+num 7": "sound:a", "ctrl+alt+s": "stop"}, True)
    altgr = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    monkeypatch.setattr(wk, "held_mods", lambda: wk.MOD_CONTROL | wk.MOD_ALT)
    box = QLineEdit()

    def press(vk, key, text, mods=altgr, target=box):
        ev = QKeyEvent(QEvent.Type.KeyPress, key, mods, 0, vk, 0, text)
        return hk.eventFilter(target, ev)
    assert press(0x67, Qt.Key.Key_7, "7")                  # the hotkey: not typed
    assert press(0x53, Qt.Key.Key_S, "ś")                  # Stop all on a Polish keyboard
    assert not press(0x51, Qt.Key.Key_Q, "@")              # AltGr+Q, no hotkey: types
    assert not press(0x67, Qt.Key.Key_7, "7", target=QPushButton())   # not a text box
    monkeypatch.setattr(wk, "held_mods", lambda: wk.MOD_CONTROL)
    hk._typing_combos = wk.typing_combos({"ctrl+c": "sound:a"}, True)
    assert not press(0x43, Qt.Key.Key_C, "\x03", Qt.KeyboardModifier.ControlModifier)   # copy
    monkeypatch.setattr(wk, "held_mods", lambda: 0)
    hk._typing_combos = wk.typing_combos({"ctrl+alt+num 7": "sound:a"}, True)
    assert not press(0x67, Qt.Key.Key_7, "7", Qt.KeyboardModifier.NoModifier)   # plain 7 types


def test_the_hotkeys_filter_is_on_the_focused_text_box_only(qapp, monkeypatch):
    """Through Qt's own delivery: the real Hotkeys object keeps a hotkey's character out of
    the focused text box, and the box still takes other typing. The filter is on that box
    only, never the whole app: there it ran Python for every event the app had, which
    freeze reports from PCs short of memory kept landing in."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget
    hk = wk.Hotkeys()
    win = QWidget()
    lay = QVBoxLayout(win)
    box, other, button = QLineEdit(), QLineEdit(), QPushButton("x")
    for w in (box, other, button):
        lay.addWidget(w)
    win.show()
    seen = []   # which objects' events the filter got
    real = wk.Hotkeys.eventFilter

    def counting(self, obj, ev):
        seen.append(obj)
        return real(self, obj, ev)
    monkeypatch.setattr(wk.Hotkeys, "eventFilter", counting)
    try:
        box.setFocus()
        qapp.processEvents()
        hk._set_typing(wk.typing_combos({"ctrl+alt+num 7": "sound:a"}, True))
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        assert button not in seen                    # another widget's events: not seen
        assert hk._typing_box is box
        monkeypatch.setattr(wk, "held_mods", lambda: wk.MOD_CONTROL | wk.MOD_ALT)
        altgr = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        QApplication.sendEvent(box, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_7, altgr,
                                              0, 0x67, 0, "7"))
        monkeypatch.setattr(wk, "held_mods", lambda: 0)
        QApplication.sendEvent(box, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A,
                                              Qt.KeyboardModifier.NoModifier, 0, 0x41, 0, "a"))
        assert box.text() == "a" and seen and all(o is box for o in seen)
        seen.clear()
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        QApplication.sendEvent(win, QEvent(QEvent.Type.UpdateRequest))
        assert all(o is box for o in seen)           # (its repaint) never another widget
        other.setFocus()                             # the filter follows the cursor
        qapp.processEvents()
        assert hk._typing_box is other
        button.setFocus()                            # not a text box: off everything
        qapp.processEvents()
        assert hk._typing_box is None
        other.setFocus()
        qapp.processEvents()
        hk._set_typing(frozenset())                  # none left: the filter comes off again
        assert hk._typing_box is None
    finally:
        hk.stop()
        win.deleteLater()


# ---------------------------------------------------------------- a window to the front

@pytest.mark.windows
@pytest.mark.parametrize("answers", [True, False])
def test_to_front_never_joins_a_program_that_isnt_answering(monkeypatch, answers):
    """Joined to the input of a hung game, BringWindowToTop waited for as long as the game
    hung, and the board's window with it."""
    joined, asked = [], []
    monkeypatch.setattr(wk, "user32", types.SimpleNamespace(
        GetForegroundWindow=lambda: 77, SetForegroundWindow=lambda h: False,
        GetWindowThreadProcessId=lambda h, p: 4242, BringWindowToTop=lambda h: True,
        SendMessageTimeoutW=lambda *a: asked.append(a) or int(answers),
        AttachThreadInput=lambda mine, other, on: joined.append(on) or True))
    wk.to_front(5)
    assert joined == ([True, False] if answers else [])
    assert len(asked) == 1 and asked[0][5] <= 500   # and asking can't hang either
