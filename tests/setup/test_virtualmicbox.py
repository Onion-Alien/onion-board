"""The picked mic is another app's virtual one: the box names the app, and each way on
runs (the real mic, again, anyway, the cable)."""
import pytest
from PySide6.QtWidgets import QLabel

from engine.mic import directmic as dm, micdiag
from soundboard.features.setup.devices import virtualmicbox
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

VIRTUAL, REAL = "Microphone (Voicemod)", "Microphone (USB Mic)"
OTHER = "Headset (Blue)"


def _endpoint(guid, name, enum, active=True):
    return {"guid": guid, "name": name, "active": active, "out": not active,
            "device": name.partition("(")[2].rstrip(")"), "bt": False, "enum": enum}


@pytest.fixture
def mics(monkeypatch, tmp_path):
    ends = [_endpoint("v", VIRTUAL, "ROOT"), _endpoint("r", REAL, "USB"),
            _endpoint("o", OTHER, "BTHENUM"), _endpoint("s", "Mic (Sonar)", "ROOT"),
            _endpoint("x", "Mic (Unplugged)", "USB", active=False)]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: ends)
    monkeypatch.setattr(dm, "endpoint_for", lambda n: next(
        (e["guid"] for e in ends if e["name"] == n and e["active"]), None))
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    return ends


def _ask(real, done):
    return virtualmicbox.ask(
        None, "Voicemod", VIRTUAL, real, use_mic=done.append,
        again=lambda: done.append("again"), anyway=lambda: done.append("anyway"),
        cable=lambda: done.append("cable"))


def test_the_box_names_the_app_and_runs_only_what_was_picked(qapp):
    done = []
    d = _ask([REAL], done)
    said = " ".join(lbl.text() for lbl in d.findChildren(QLabel))
    assert "Voicemod's mic" in said and d.mic_box.currentData() == REAL
    assert d.mic_button.isDefault()
    d.mic_button.click()
    for name in ("again", "anyway", "cable"):
        getattr(_ask([REAL], done), name + "_button").click()
    _ask([REAL], done).reject()
    assert done == [REAL, "again", "anyway", "cable"]


def test_several_real_mics_are_picked_from_and_none_hides_the_button(qapp):
    done = []
    d = _ask([REAL, OTHER], done)
    d.mic_box.setCurrentIndex(1)
    d.mic_button.click()
    assert done == [OTHER]
    d = _ask([], done)
    assert d.mic_button is None and d.again_button.isDefault()
    d.reject()


def test_the_real_mics_leave_out_virtual_and_unplugged_ones(mics):
    assert dm.real_mics(e["name"] for e in mics) == [REAL, OTHER]


def test_try_anyway_runs_the_set_up(mics, monkeypatch):
    ran = []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)
    err = dm.install(VIRTUAL)
    assert err is not None and dm.fail_kind(err) == "virtual-mic"
    assert "Voicemod" in err and not ran
    assert dm.install(VIRTUAL, force=True) is None and len(ran) == 1
    # it didn't work, as it usually doesn't: the app is named again
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.EFFECT_NOT_STARTED)
    err = dm.install(VIRTUAL, force=True)
    assert dm.fail_kind(err) == "code-8" and "Voicemod" in err


def _failed(w, **kw):
    """The set-up on the picked mic, its worker and answer run here."""
    w.micctl._mic_attached(*w.micctl._attach_mic_work(
        VIRTUAL, names=(VIRTUAL, REAL, OTHER), **kw))


def test_the_set_up_opens_the_box_and_the_repair_by_itself_doesnt(window, mics,  # noqa: F811
                                                                   monkeypatch):
    w, opened, attached = window, [], []
    monkeypatch.setattr(virtualmicbox, "ask", lambda *a, **k: opened.append((a, k)))
    _failed(w)
    (args, ways), = opened
    assert args[1:] == ("Voicemod", VIRTUAL, [REAL, OTHER])
    assert w.micctl._blocked is None   # used once
    monkeypatch.setattr(w.micctl, "attach_mic", lambda **k: attached.append(k))
    ways["again"]()
    ways["anyway"]()
    assert attached == [{"again": True}, {"force": True}]
    w.micctl._autofixing = True
    _failed(w, auto=True)
    assert len(opened) == 1


def test_the_box_is_no_failed_set_up(window, mics, monkeypatch):  # noqa: F811
    """The box comes before anything is tried: counted as itself, never as a failed set-up
    (a third of those were only this box), and with no log to send."""
    from soundboard.core.reports import usage
    from soundboard.online.services import micreport
    used, sent = [], []
    monkeypatch.setattr(usage, "used", lambda name, *a: used.append(name))
    monkeypatch.setattr(micreport, "send", lambda cfg, kind, mic, **k: sent.append(kind) or True)
    _failed(window)
    assert "virtual-mic-warning" in used and not sent
    assert not [n for n in used if "failed" in n] and window.micctl.fail_code == ""
    # Try anyway, and it didn't work: that one is
    used.clear()
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.EFFECT_NOT_STARTED)
    _failed(window, force=True)
    assert "mic-effect-failed-code-8" in used and sent == ["code-8"]


def test_virtual_desktops_mic_is_warned_about(mics):
    mics.append(_endpoint("d", "Mic (Virtual Desktop Audio)", "ROOT"))
    assert dm.blocking_app("d") == "Virtual Desktop"


@pytest.mark.parametrize("name, app", [("Mic (Krisp)", "Krisp"),
                                       ("AI Noise-cancelling Input (ASUS Utility)",
                                        "ASUS Utility")])
def test_a_mic_the_effect_never_started_on_is_warned_about(mics, name, app):
    """Their set-ups took 98 s and more and three audio restarts to say it didn't work."""
    mics.append(_endpoint("d", name, "ROOT"))
    assert dm.blocking_app("d") == app
    mics.append(_endpoint("e", name, "USB"))   # a real device that's called the same
    assert dm.blocking_app("e") == ""


def test_an_apps_mic_the_effect_has_run_on_isnt_warned_about(mics, monkeypatch, tmp_path):
    """Try anyway worked, and then every update and repair of it was stopped by the box:
    the mic kept an old set-up, or none."""
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    mics.append(_endpoint("{d}", "Microphone (NVIDIA Broadcast)", "ROOT"))
    assert dm.blocking_app("{d}") == "NVIDIA Broadcast"
    (tmp_path / "apo.log").write_text(_starts("{D}"), "utf-8")
    assert dm.blocking_app("{d}") == ""
    assert dm.mic_app("{d}") == "NVIDIA Broadcast"   # (a set-up that fails still names it)
    # the log is gone, and the set-up noted that it saw it start
    (tmp_path / "apo.log").unlink()
    assert dm.blocking_app("{d}") == "NVIDIA Broadcast"
    monkeypatch.setattr(dm.micstate, "started_on", lambda g: g == "{d}")
    assert dm.blocking_app("{d}") == ""


def test_an_older_versions_false_success_doesnt_count_as_having_run(mics, monkeypatch,
                                                                    tmp_path):
    """Two other mics filled the effect's log, so an older version noted NVIDIA Broadcast's
    mic as one it starts on (stream_only). It never did, and the box stayed away."""
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "installed_on", lambda: ["{a}", "{b}", "{d}"])
    monkeypatch.setattr(dm.micstate, "stream_only", lambda g: g == "{d}")
    monkeypatch.setattr(dm.micring, "effect_ever_ran", lambda *a: True)
    monkeypatch.setattr(micdiag, "runs_now", lambda g, on: False, raising=False)
    mics.append(_endpoint("{d}", "Microphone (NVIDIA Broadcast)", "ROOT"))
    (tmp_path / "apo.log").write_text(_starts("{A}", "{B}").partition("\n")[2], "utf-8")
    assert dm.blocking_app("{d}") == "NVIDIA Broadcast"
    monkeypatch.setattr(micdiag, "runs_now", lambda g, on: g in on)   # it runs there now
    assert dm.blocking_app("{d}") == ""


@pytest.mark.parametrize("only, on, ticks, runs", [
    ("{d}", ["{a}", "{d}"], (5, 9), True),
    ("{d}", ["{a}", "{d}"], (5, 5), False),    # opened, and the effect did nothing
    ("{a}", ["{a}", "{d}"], (5, 9), None),     # another mic's may be the one marking
    (None, ["{a}", "{d}"], (5, 9), None),
    (None, ["{d}"], (5, 9), True),
    ("{d}", ["{a}"], (5, 9), None)])
def test_the_effect_running_on_a_mic_now_is_told_per_mic(monkeypatch, tmp_path, only, on, ticks,
                                                         runs):
    import struct
    from engine.capture import appaudio
    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)

    def write(tick):
        data = bytearray(micring.new_ring_bytes())
        struct.pack_into("<Q", data, 72, tick)
        struct.pack_into("<I", data, 112, micring.mic_hash(only))
        ring.write_bytes(data)
    write(ticks[0])
    got = {"opens": True, "frames": 480}
    monkeypatch.setattr(appaudio, "mic_open_report", lambda g, wait: write(ticks[1]) or got)
    assert micdiag.ring_says("{d}", on) is runs
    write(ticks[0])
    assert micdiag.runs_now("{d}", on) is bool(runs)
    if runs is False:   # no sound came, or it didn't open: nothing for the effect to mark
        for said in ({"opens": True, "frames": 0}, {"opens": True}, {"opens": False}):
            got.clear()
            got.update(said)
            assert micdiag.ring_says("{d}", on) is None


@pytest.mark.parametrize("device, word", [
    ("NVIDIA Broadcast", "nvidia-broadcast"), ("Voicemod Virtual Audio Device (WDM)", "voicemod"),
    ("SteelSeries Sonar Virtual Audio Device", "sonar"), ("Pat's own thing", "other")])
def test_whose_virtual_mic_it_is_as_a_fixed_word(mics, device, word):
    from soundboard.core.reports import usagenames
    mics.append({**_endpoint("{d}", f"Microphone ({device})", "ROOT"), "device": device})
    assert dm.virtual_app(f"Microphone ({device})") == word
    assert {f"mic-effect-on-virtual-{word}", f"mic-effect-code-8-on-virtual-{word}"} \
        <= set(usagenames.FEATURES)
    assert {*dm.VIRTUAL_APPS.values(), "other"} == set(usagenames.VIRTUAL_MIC_APPS)
    mics.append({**_endpoint("{e}", "A real mic", "USB"), "device": device})
    assert dm.virtual_app("A real mic") == ""


FOCUSRITE = "Analogue 1 + 2 (Focusrite USB Audio)"


@pytest.fixture
def focusrite(mics, monkeypatch, tmp_path):
    """A Focusrite mic on its own driver; returns the effect's log file (not there yet)."""
    mics.append(_endpoint("{f0c}", FOCUSRITE, "FOCUSRITEUSB"))
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    return tmp_path / "apo.log"


def _starts(*guids):
    """A whole log (never full) with a start on each of `guids`."""
    lines = ["dll loaded in AUDIODG.EXE",
             *(f"initialize: endpoint {g}, 56 bytes" for g in guids)]
    return "".join(f"2026-01-01 00:00:00 pid 1: {x}\r\n" for x in lines)


def test_a_focusrite_gets_the_cable_box_with_nothing_tried(window, focusrite,  # noqa: F811
                                                           monkeypatch):
    """The set-up took 2 minutes and up to five audio restarts to fail on all of them."""
    from soundboard.core.reports import usage
    from soundboard.online.services import micreport
    w, ran, used, sent, went = window, [], [], [], []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)
    monkeypatch.setattr(usage, "used", lambda name, *a: used.append(name))
    monkeypatch.setattr(micreport, "send", lambda cfg, kind, mic, **k: sent.append(kind) or True)
    monkeypatch.setattr(w.routectl, "use_cable", lambda *a: went.append("cable"))
    monkeypatch.setattr(w.micctl, "attach_mic", lambda **k: went.append(k))
    boxes, real_ask = [], virtualmicbox.ask_driver
    monkeypatch.setattr(virtualmicbox, "ask_driver",
                        lambda *a, **k: boxes.append(real_ask(*a, **k)) or boxes[-1])

    def failed():
        w.micctl._mic_attached(*w.micctl._attach_mic_work(FOCUSRITE, names=(FOCUSRITE, REAL)))
    failed()
    box = boxes[-1]
    said = " ".join(lbl.text() for lbl in box.findChildren(QLabel))
    assert "Focusrite" in said and "virtual cable" in said and "real mic" not in said
    assert box.cable_button.isDefault() and not ran
    box.cable_button.click()
    failed()
    boxes[-1].anyway_button.click()
    assert went == ["cable", {"force": True}]
    assert [n for n in used if n.startswith("driver-mic")] == [
        "driver-mic-warning", "driver-mic-use-cable",
        "driver-mic-warning", "driver-mic-try-anyway"]
    assert not sent and not [n for n in used if "failed" in n]


def test_try_anyway_on_a_focusrite_runs_the_set_up(focusrite, monkeypatch):
    ran = []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or dm.EFFECT_NOT_STARTED)
    err = dm.install(FOCUSRITE, force=True)
    assert len(ran) == 1 and dm.fail_kind(err) == "code-8"
    assert err.startswith(dm.driver_mic("Focusrite"))


def test_a_focusrite_the_effect_has_run_on_is_set_up_as_ever(focusrite, monkeypatch):
    """One it does work on: an update or a repair isn't stopped by the box."""
    assert dm.blocking_driver("{F0C}") == "Focusrite"
    focusrite.write_text(_starts("{other}"), "utf-8")   # it ran, on another mic
    monkeypatch.setattr(dm, "installed_on", lambda: ["{f0c}"])
    monkeypatch.setattr(micdiag, "runs_now", lambda g, on: g in on)
    assert dm.blocking_driver("{f0c}") == "Focusrite"
    focusrite.write_text(_starts("{other}", "{F0C}"), "utf-8")
    assert dm.blocking_driver("{f0c}") == ""
    focusrite.write_text("", "utf-8")   # a new log: it runs there now
    assert dm.blocking_driver("{f0c}") == ""
    monkeypatch.setattr(micdiag, "runs_now", lambda g, on: False, raising=False)
    assert dm.blocking_driver("{f0c}") == "Focusrite"


def test_a_log_that_started_afresh_doesnt_say_it_never_ran(focusrite, monkeypatch):
    """The effect's log starts afresh once it's full: with only another mic named since, a
    Focusrite it does run on got the box, and its repairs stopped."""
    monkeypatch.setattr(dm, "installed_on", lambda: ["{f0c}", "{other}"])
    monkeypatch.setattr(micdiag, "runs_now", lambda g, on: g in on)
    whole = _starts("{other}")
    afresh = whole.partition("\n")[2]
    focusrite.write_text(afresh + whole, "utf-8")   # (loaded again since)
    assert dm.blocking_driver("{f0c}") == ""
    focusrite.write_text(whole, "utf-8")
    assert dm.blocking_driver("{f0c}") == "Focusrite"
    focusrite.write_text(afresh, "utf-8")   # not on it: nothing to keep going
    monkeypatch.setattr(dm, "installed_on", lambda: ["{other}"])
    assert dm.blocking_driver("{f0c}") == "Focusrite"


def test_a_focusrite_on_windows_own_driver_is_set_up(focusrite, mics):
    mics.append(_endpoint("{f0d}", "Microphone (Scarlett Solo USB)", "USB"))
    assert dm.blocking_driver("{f0d}") == "" and dm.blocking_driver("nope") == ""


def test_again_with_the_apps_mic_gone_sets_up_windows_default(window, mics,  # noqa: F811
                                                               monkeypatch):
    """They turned the app off and its mic went with it: no dead end about a mic that's off."""
    ran = []
    mics[0]["active"] = False
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)
    monkeypatch.setattr(dm, "mic_lookup", lambda n: (None, "off"))
    monkeypatch.setattr(dm, "fallback_mic", lambda n: REAL)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    mic, err = window.micctl._attach_mic_work(VIRTUAL)
    assert mic == VIRTUAL and err and not ran   # (a plain set-up keeps the picked mic)
    mic, err = window.micctl._attach_mic_work(VIRTUAL, again=True)
    assert (mic, err) == (REAL, "") and len(ran) == 1


def test_use_my_real_mic_picks_it_and_sets_it_up(window, monkeypatch):  # noqa: F811
    w, attached = window, []
    monkeypatch.setattr(w.micctl, "attach_mic", lambda **k: attached.append(w.cfg.mic_device))
    monkeypatch.setattr(dm, "status", lambda *a, **k: "missing")
    monkeypatch.setattr(w.devctl, "_device_job", lambda *a, **k: None)
    w.routectl._fill_combo(w.cb_mic, [VIRTUAL, REAL], VIRTUAL)
    w.cfg.mic_device = VIRTUAL
    w.routectl.use_real_mic(REAL)
    assert attached == [REAL] and w.cb_mic.currentData() == REAL
    # on it already: no set-up, the sounds just go there
    routes, picks = [], []
    monkeypatch.setattr(dm, "status", lambda *a, **k: "ready")
    monkeypatch.setattr(w.routectl, "set_route", lambda r, **k: routes.append(r))
    w.routectl.use_real_mic(REAL)
    assert routes == ["mic"] and attached == [REAL]
    # unplugged meanwhile: the mic box, and nothing changed
    monkeypatch.setattr(w.micctl, "_pick_mic", lambda: picks.append(1))
    w.routectl.use_real_mic("gone")
    assert picks == [1] and w.cfg.mic_device == REAL
