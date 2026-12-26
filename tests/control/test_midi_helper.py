"""Windows' MIDI service restarting under the app (soundboard.control.hotkeys.winmidi): the
app's own session with it is gone, so the pads are opened by the helper process. winmm is
faked on both sides; the helper process and its pipes are real."""
import sys
from pathlib import Path

import pytest

from conftest import process_events
from soundboard.control.hotkeys import midi, winmidi
from soundboard.core.runtime import helperexe

ROOT = Path(__file__).resolve().parents[2]

# the helper with a fake winmm: a pad "Busy" another program has, "Broken" that never opens,
# and one that is hit as soon as it's opened
CHILD = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
from soundboard.control.hotkeys import winmidi

class Fake:
    def devices(self):
        return ["Pads", "Busy", "Broken", "Pads"]
    def open(self, index, key):
        if index in (1, 2):
            raise OSError({{1: 4, 2: 7}}[index], "no")
        self.on_message(key, 0xF8)                          # the clock: not sent on
        self.on_message(key, 0x90 | (36 + index) << 8 | 100 << 16)
        return key
    def close(self, handle):
        pass
winmidi.WinMM = lambda helper: Fake()
sys.exit(winmidi.child_main())
"""


class Dll:
    """winmm in the app: opens nothing once the service it knows is gone, as Windows does."""

    def __init__(self, names):
        self.names, self.lost, self.opened = names, False, []

    def midiInGetNumDevs(self):
        return len(self.names)

    def midiInGetDevCapsW(self, i, caps, _size):
        caps._obj.szPname = self.names[i]
        return 0

    def midiInOpen(self, _h, index, *_):
        if self.lost:
            return 1
        self.opened.append(index)
        return 0

    def midiInStart(self, _h):
        return 0
    midiInStop = midiInReset = midiInClose = midiInStart


@pytest.fixture
def service(monkeypatch):
    """Windows' MIDI service: service[0] is its process."""
    pid = [100]
    monkeypatch.setattr(winmidi, "service_pid", lambda: pid[0])
    return pid


@pytest.fixture
def pads(monkeypatch, tmp_path, service, qapp):
    script = tmp_path / "helper.py"
    script.write_text(CHILD, encoding="utf-8")
    started = []

    def command(arg):
        started.append(arg)
        return [sys.executable, str(script)]
    monkeypatch.setattr(helperexe, "command", command)
    mm = winmidi.WinMM()
    mm.slow = False
    mm._dll = Dll(["Pads", "Busy", "Broken", "Pads"])
    m = midi.MidiIn(mm)
    m.started = started
    yield m
    m.close_all()
    process_events(qapp, lambda: mm._helper._proc is None, 5)


def _lose(m, service):
    service[0] += 1
    m.backend.dll.lost = True


def test_pads_work_again_after_windows_midi_service_restarted(qapp, pads, service):
    m = pads
    m.want({"Pads"})
    assert m.backend.dll.opened == [0] and m.started == []   # no helper till it's needed
    key = m._open["Pads"][0]
    got = []
    m.pressed.connect(got.append)
    _lose(m, service)
    m.backend.on_closed(key)                                 # (winmm: the device went away)
    m.sync()
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    assert isinstance(m._open["Pads"][1], winmidi.Port) and m.failed == []
    m.want({"Pads", "Pads (2)"})                             # its twin, told apart
    assert process_events(qapp, lambda: "Pads (2)" in m._open, 10)
    assert m.started == [winmidi.ARG]                        # one helper for both


def test_a_hit_reaches_the_app_through_the_helper(qapp, pads, service):
    m = pads
    m.backend.devices()
    _lose(m, service)
    helper = m.backend._helper
    helper.on = True
    got = []
    m.pressed.connect(got.append)
    m.want({"Pads"})
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    port = m._open["Pads"][1]
    helper._message(port.id, 0x90 | 40 << 8 | 100 << 16)
    assert process_events(qapp, lambda: got, 5) and got == ["midi:note 40:Pads"]


def test_a_second_restart_starts_a_new_helper(qapp, pads, service):
    m = pads
    m.backend.devices()
    _lose(m, service)
    m.want({"Pads"})
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    service[0] += 1
    m.want(set())
    m.want({"Pads"})
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    assert m.started == [winmidi.ARG] * 2


def test_the_helper_dying_opens_them_again(qapp, pads, service):
    m = pads
    m.backend.devices()
    _lose(m, service)
    m.want({"Pads"})
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    first = m._open["Pads"][0]
    m.backend._helper._proc.kill()
    assert process_events(qapp, lambda: first in m._dead, 10)
    m.sync()
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    assert m._open["Pads"][0] != first


def test_busy_and_broken_through_the_helper_dont_flicker(qapp, pads, service):
    m = pads
    m.backend.devices()
    _lose(m, service)
    busy, failed = [], []
    m.busy_changed.connect(busy.append)
    m.failed_changed.connect(failed.append)
    m.want({"Busy", "Broken"})
    assert process_events(qapp, lambda: m.busy == ["Busy"] and "Broken" in m._failed, 10)
    m._retry_failed_now()
    m.sync()
    assert process_events(qapp, lambda: m.failed == ["Broken"], 10)
    for _ in range(3):
        m._retry_failed_now()
        m.sync()
        process_events(qapp, lambda: not m.backend._helper._ports, 5)
    assert busy == [["Busy"]] and failed == [["Broken"]]
    assert m._failed["Broken"][0] == "[Errno 7] midiInOpen failed (7)"


def test_a_helper_that_wont_start_is_a_device_that_wont_open(qapp, pads, service, monkeypatch):
    monkeypatch.setattr(helperexe, "command", lambda arg: [str(ROOT / "no-such-program")])
    m = pads
    m.backend.devices()
    _lose(m, service)
    m.want({"Pads"})
    assert process_events(qapp, lambda: "Pads" in m._failed, 10)
    assert midi.open_fail(winmidi.NO_HELPER) == "no-helper"


def test_no_helper_when_the_service_is_the_same(qapp, pads, service):
    """A device that won't open for a reason of its own: a new process wouldn't help."""
    m = pads
    m.backend.devices()
    m.backend.dll.lost = True
    m.want({"Pads"})
    assert "Pads" in m._failed and m.started == []


def test_the_dialog_closing_lets_go_of_what_was_being_opened(qapp, pads, service):
    m = pads
    m.backend.devices()
    _lose(m, service)
    m.capture(True)
    m.capture(False)
    assert process_events(qapp, lambda: not m.backend._helper._ports, 10)


def test_an_idle_helper_goes(qapp, pads, service, monkeypatch):
    monkeypatch.setattr(winmidi, "HELPER_IDLE_S", 0.05)
    m = pads
    m.backend.devices()
    _lose(m, service)
    m.want({"Pads"})
    assert process_events(qapp, lambda: "Pads" in m._open, 10)
    m.want(set())
    assert process_events(qapp, lambda: m.backend._helper._proc is None, 5)
