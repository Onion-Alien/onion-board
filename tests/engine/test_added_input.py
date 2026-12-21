"""A recording device plugged in or enabled in Windows (a USB mic, Stereo Mix) while the
app runs shows up in the Your mic box by itself, without clicking Re-scan, and the mic
picked there stays picked. Nothing is asked of Windows while its devices don't change."""
import sys

import pytest

from engine.capture import appaudio
from engine.capture.appmics import EndpointWatch as RealWatch   # (before conftest swaps it)
from engine.playback import engine as eng
from soundboard.features.routing import devicecontrol
from conftest import process_events
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen

INS = ["Microphone (Gaming Headset)", "Microphone (Realtek Audio)"]
STEREO_MIX = "Stereo Mix (Realtek Audio)"


class Watch:
    """Windows' registry signal, by hand."""
    written = False

    def __init__(self, kind):
        assert kind == "input"

    def changed(self):
        was, Watch.written = Watch.written, False
        return was


@pytest.fixture
def window(main_window, monkeypatch):  # noqa: F811
    main_window._default_timer.stop()
    devs = [{"index": i, "name": n} for i, n in enumerate(INS)]
    monkeypatch.setattr(eng, "list_devices", lambda kind: devs if kind == "input" else [])
    monkeypatch.setattr(appaudio, "EndpointWatch", Watch)
    monkeypatch.setattr(devicecontrol, "INPUTS_SETTLE_S", 0.0)
    Watch.written = False
    main_window.devctl._inputs_watch = None
    main_window.devctl._inputs_tried = set()
    main_window.devs = devs
    main_window.cfg.mic_device = INS[1]   # picked by hand
    main_window.devctl._pick_devices()
    return main_window


def tick(w, qapp):
    """One timer tick, and the work it started on the device thread."""
    w.devctl._inputs_tick()
    process_events(qapp, lambda: not w.engine.devices.busy, timeout=8)


def test_a_device_enabled_in_windows_joins_the_mic_box(window, monkeypatch, qapp):
    windows = {"input": set(INS)}
    asked, scans = [], []
    monkeypatch.setattr(appaudio, "endpoint_names",
                        lambda kind: asked.append(kind) or set(windows[kind]))

    def rescan():
        scans.append(1)
        window.devs[:] = [{"index": i, "name": n} for i, n in enumerate([*INS, STEREO_MIX])]
        return True
    monkeypatch.setattr(eng, "rescan", rescan)
    for _ in range(5):
        tick(window, qapp)
    assert not asked and not scans                       # nothing changed: nothing asked
    windows["input"].add(STEREO_MIX)                     # enabled in Windows' sound settings
    Watch.written = True
    tick(window, qapp)
    assert asked == ["input"] and len(scans) == 1
    assert window.cb_mic.findData(STEREO_MIX) != -1      # in the box, no Re-scan clicked
    assert window.cfg.mic_device == INS[1]               # and the picked mic stays
    assert window.cb_mic.currentData() == INS[1]


def test_a_write_that_adds_nothing_doesnt_rescan(window, monkeypatch, qapp):
    """A volume or format change also writes Windows' device list: one look, no re-scan.
    Nor does a device PortAudio can't list get re-scanned for at every write."""
    windows = {"input": {*INS, "Line In (Odd Driver)"}}  # Windows lists it, PortAudio never
    scans = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: set(windows[kind]))
    monkeypatch.setattr(eng, "rescan", lambda: scans.append(1) or True)
    for _ in range(3):
        Watch.written = True
        tick(window, qapp)
    assert len(scans) == 1
    windows["input"] = set(INS)                          # disabled again...
    Watch.written = True
    tick(window, qapp)
    windows["input"].add("Line In (Odd Driver)")         # ...and enabled: looked for again
    Watch.written = True
    tick(window, qapp)
    assert len(scans) == 2


def test_a_busy_device_thread_waits_for_the_next_tick(window, monkeypatch, qapp):
    windows = {"input": {*INS, STEREO_MIX}}
    scans = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: set(windows[kind]))
    monkeypatch.setattr(eng, "rescan", lambda: scans.append(1) or True)
    assert window.engine.devices.claim()                 # a recovery is running
    Watch.written = True
    tick(window, qapp)
    assert not scans
    window.engine.devices.release()
    tick(window, qapp)                                   # the write isn't forgotten
    assert len(scans) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' registry")
def test_the_real_watch_opens_and_closes():
    w = RealWatch("input")
    try:
        assert w.changed() in (True, False)
    finally:
        w.close()
    assert w.changed() is False


def _rescan_to(window, scans, windows):
    """eng.rescan that leaves PortAudio listing what Windows has now."""
    def rescan():
        scans.append(1)
        window.devs[:] = [{"index": i, "name": n} for i, n in enumerate(sorted(windows["input"]))]
        return True
    return rescan


def test_a_device_disabled_in_windows_leaves_the_mic_box(window, monkeypatch, qapp):
    """Switched off in Windows' sound settings (Stereo Mix): out of the box by itself,
    the picked mic stays, and one re-scan per change, not one at every write."""
    windows = {"input": {*INS, STEREO_MIX}}
    window.devs[:] = [{"index": i, "name": n} for i, n in enumerate([*INS, STEREO_MIX])]
    window.devctl._pick_devices()
    scans = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: set(windows[kind]))
    monkeypatch.setattr(eng, "rescan", _rescan_to(window, scans, windows))
    assert window.cb_mic.findData(STEREO_MIX) != -1
    windows["input"].discard(STEREO_MIX)                 # disabled in Windows
    Watch.written = True
    tick(window, qapp)
    assert len(scans) == 1
    assert window.cb_mic.findData(STEREO_MIX) == -1      # gone, no Re-scan clicked
    assert window.cfg.mic_device == INS[1]               # and the picked mic stays
    assert window.cb_mic.currentData() == INS[1]
    for _ in range(3):                                   # more writes: nothing to drop
        Watch.written = True
        tick(window, qapp)
    assert len(scans) == 1


def test_a_device_portaudio_wont_drop_is_rescanned_for_once(window, monkeypatch, qapp):
    """PortAudio still lists it after the re-scan: no re-scan at every write after."""
    windows = {"input": set(INS)}
    window.devs[:] = [{"index": i, "name": n} for i, n in enumerate([*INS, STEREO_MIX])]
    scans = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: set(windows[kind]))
    monkeypatch.setattr(eng, "rescan", lambda: scans.append(1) or True)
    for _ in range(3):
        Watch.written = True
        tick(window, qapp)
    assert len(scans) == 1


def test_the_picked_mic_switched_off_stays_picked(window, monkeypatch, qapp):
    """The picked mic itself switched off: as with one unplugged, it stays picked (its
    name shown greyed), and comes back when it's switched on again."""
    windows = {"input": {INS[0]}}
    scans = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: set(windows[kind]))
    monkeypatch.setattr(eng, "rescan", _rescan_to(window, scans, windows))
    Watch.written = True
    tick(window, qapp)
    assert len(scans) == 1
    assert window.cfg.mic_device == INS[1]
    assert window.cb_mic.findData(INS[1]) == -1 and window.cb_mic.placeholderText() == INS[1]
    windows["input"].add(INS[1])                         # on again
    Watch.written = True
    tick(window, qapp)
    assert len(scans) == 2 and window.cb_mic.currentData() == INS[1]


def test_a_name_mme_cut_short_isnt_taken_for_gone(window, monkeypatch, qapp):
    """Without WASAPI PortAudio's names are MME's, cut at 31 characters."""
    full = "Microphone (USB Gaming Headset Pro Wireless)"
    windows = {"input": {*INS, full}}
    window.devs[:] = [{"index": i, "name": n} for i, n in enumerate([*INS, full[:31]])]
    scans = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: set(windows[kind]))
    monkeypatch.setattr(eng, "rescan", lambda: scans.append(1) or True)
    for _ in range(2):   # neither taken for gone nor for a new one
        Watch.written = True
        tick(window, qapp)
    assert not scans
