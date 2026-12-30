"""A PC with an ARM processor (Snapdragon): Windows' audio engine there is an ARM program
and can't load the mic effect, built for x64. Two set-ups on one took 88 s and 202 s, with
several audio restarts, and ended the way they had to; then the app was uninstalled."""
from __future__ import annotations

import ctypes
import struct
import sys

import pytest
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from engine.mic import directmic as dm
from engine.mic import micring, processor
from engine.playback import engine as eng
from soundboard.core.reports import usage
from soundboard.features.setup.devices import cableconfirm
from soundboard.features.setup.devices.audiorecovery import RecoveryCard
from soundboard.features.setup.wizard.setupwizard import SetupWizard
from soundboard.online.services import micreport
from soundboard.sounds.config import Config

GUID = "{0f0f0f0f-0000-4000-8000-000000000001}"
CABLE_IN = "CABLE Input (VB-Audio Virtual Cable)"


@pytest.fixture
def arm(monkeypatch):
    monkeypatch.setattr(processor, "native", lambda: "arm64")


@pytest.fixture
def used(monkeypatch):
    names: list[str] = []
    monkeypatch.setattr(usage, "used", lambda n, *a, **k: names.append(n))
    monkeypatch.setattr(usage, "shown", lambda n, on: names.append(n) if on else None)
    return names


@pytest.mark.parametrize(("machine", "word"), [(0xAA64, "arm64"), (0x8664, "x64"),
                                               (0x014C, "x86"), (0, ""), (0x1234, "")])
def test_the_processors_name_is_windows_native_machine(monkeypatch, machine, word):
    monkeypatch.setattr(processor, "_native_machine", lambda: machine)
    assert processor.native.__wrapped__() == word


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own answer")
def test_windows_native_machine_is_asked_not_the_programs():
    """The second answer (the PC's), not the first (this program's: 0 when it isn't
    emulated as x86, which is what an x64 program on an ARM PC gets)."""
    said = processor._native_machine()
    assert said in processor.NAMES
    if struct.calcsize("P") == 8:
        assert said != 0x014C


def test_an_older_windows_without_the_question_says_nothing(monkeypatch):
    class Kernel:
        class GetCurrentProcess:
            restype = None
    monkeypatch.setattr(ctypes, "WinDLL", lambda _n: Kernel, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert processor._native_machine() == 0


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("clean", [False, True])
def test_no_admin_step_runs_on_an_arm_pc(monkeypatch, tmp_path, arm, clean, force):
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    ran = []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)
    err = dm.install_on(GUID, clean=clean, force=force)
    assert not ran
    assert err == dm.arm_pc() and dm.fail_kind(err) == "arm-pc"
    assert "ARM" in err and "virtual cable" in err


def test_where_the_effect_has_run_it_is_left_alone(monkeypatch, arm):
    """Proof beats the rule: a PC it ran on keeps its repairs and updates."""
    monkeypatch.setattr(micring, "effect_ever_ran", lambda path=None: True)
    assert not dm.wrong_processor()


def test_an_arm_build_of_the_effect_lifts_it(monkeypatch, arm):
    assert dm.wrong_processor()
    monkeypatch.setattr(dm, "EFFECT_PROCESSORS", ("x64", "arm64", ""))
    assert not dm.wrong_processor()


@pytest.mark.parametrize("word", ["x64", ""])
def test_other_pcs_are_set_up_as_ever(monkeypatch, word):
    monkeypatch.setattr(processor, "native", lambda: word)
    assert not dm.wrong_processor()


def _on_the_mic_route(w, monkeypatch, status="missing"):
    monkeypatch.setattr(dm, "status", lambda *a, **k: status)
    w.cfg.route = "mic"
    w.cfg.mic_device = "A mic"
    w.routectl._show_route()
    w.statusctl._update_status()


def _plugged_in(monkeypatch, *cables):
    """The virtual cables this PC has: the list the whole app asks, so a real one on the
    PC the tests run on doesn't count."""
    monkeypatch.setattr(eng, "virtual_outputs", lambda: list(cables))


def test_the_card_says_so_and_offers_only_the_cable(window, monkeypatch, arm, used):  # noqa: F811
    w = window
    _on_the_mic_route(w, monkeypatch)
    assert w.mic_line.text() == "The driver doesn't work on this PC"
    assert w.mic_reason.text() == dm.arm_pc()
    assert not w.btn_install.isHidden() and w.btn_install.text() == "Use the cable"
    assert w._install_icon == ("cable", "on_accent")   # (no shield: no admin prompt)
    assert w.btn_mic_cable.isHidden() and w.btn_micredo.isHidden()
    assert "mic-arm-pc" in used
    monkeypatch.setattr(w.micctl, "attach_mic", lambda *a, **k: pytest.fail("a set-up began"))
    w.btn_install.click()
    assert w.cfg.route == "cable"


def test_the_cables_card_never_sends_them_to_the_driver(window, monkeypatch, arm):  # noqa: F811
    w = window
    _on_the_mic_route(w, monkeypatch)
    _plugged_in(monkeypatch)
    w.routectl.use_cable()
    w.statusctl._update_status()
    assert w.statusctl.setup_state == "missing"
    assert "ARM processor" in w.mic_reason.text()
    assert "nothing to install" not in w.mic_reason.text()


CABLE = "CABLE Input (VB-Audio Virtual Cable)"
SPEAKERS = "Speakers (Some Audio)"
SENT_ELSEWHERE = {   # route, the device picked, the one it sends to, cable there, just removed
    "nobody": ("off", None, None, None, False),
    "own headphones": ("device", SPEAKERS, None, None, False),
    "a device that isn't open": ("device", SPEAKERS, SPEAKERS, None, False),
    "cable just removed": ("cable", None, None, None, True),
    "cable that isn't open": ("cable", None, CABLE, CABLE, False),
    "cable picked, sent to speakers": ("cable", SPEAKERS, SPEAKERS, CABLE, False),
}


def _setup_says(w, monkeypatch, state):
    """What Setup's mic card says in one of SENT_ELSEWHERE: the status box and the hint."""
    route, picked, main, cable, gone = SENT_ELSEWHERE[state]
    w.cfg.route, w.cfg.main_device = route, picked
    w.cfg.mon_device = None if main else picked
    monkeypatch.setattr(w.routectl, "_main_name", lambda: main)
    monkeypatch.setattr(w.routectl, "_cable_out", lambda: cable)
    monkeypatch.setattr(w.devctl, "cable_mic_off", lambda _dev: None)
    monkeypatch.setattr(w.engine, "main_stream", None)
    monkeypatch.setattr(w, "_cable_gone", gone)
    w.statusctl._update_status()
    return w.mic_reason.text() + "\n" + w.setup_hint.text()


@pytest.mark.parametrize("state", SENT_ELSEWHERE)
def test_no_hint_in_setup_sends_an_arm_pc_to_the_driver(window, monkeypatch, state):  # noqa: F811
    monkeypatch.setattr(processor, "native", lambda: "x64")
    assert "<b>Driver</b> " in _setup_says(window, monkeypatch, state)   # (any other PC)
    monkeypatch.setattr(processor, "native", lambda: "arm64")
    said = _setup_says(window, monkeypatch, state)
    assert "Driver" not in said
    assert "irtual cable" in said   # the way that works there
    if state == "cable picked, sent to speakers":
        # (Virtual cable is picked already: no "pick it above" either)
        assert window.setup_hint.text().endswith("only you will hear the sounds.</span>")


def test_the_driver_card_doesnt_send_an_arm_pc_to_it(window, monkeypatch, arm):  # noqa: F811
    window.cfg.route = "cable"
    card = RecoveryCard(window)
    card._rebuild()
    assert not card.not_mic.isVisibleTo(card)
    card.deleteLater()


@pytest.mark.parametrize("auto", [False, True])
def test_a_click_that_would_set_it_up_only_says_why(window, monkeypatch, arm, auto):  # noqa: F811
    w, told = window, []
    _on_the_mic_route(w, monkeypatch)
    monkeypatch.setattr(dm, "install", lambda *a, **k: pytest.fail("a set-up began"))
    monkeypatch.setattr(micreport, "send", lambda *a, **k: pytest.fail("a log was sent"))
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append((a, k)))
    w.tabs.setCurrentWidget(w.setup_page)
    w.micctl.attach_mic(auto=auto)
    assert not told   # (the card there says it already)
    w.tabs.setCurrentWidget(w.sounds_page)
    w.micctl.attach_mic(auto=auto)
    assert not w._attaching
    if auto:   # (nobody clicked: nothing pops up)
        assert not told
        return
    (_title, text, _tone), said = told[0]
    assert text == dm.arm_pc() and said["action"][0] == "Use the cable"


def test_the_guide_goes_straight_to_the_cable(window, monkeypatch, arm):  # noqa: F811
    w = window
    _on_the_mic_route(w, monkeypatch)
    _plugged_in(monkeypatch)
    wiz = SetupWizard(w)
    try:
        wiz.go(wiz.send_index)
        wiz.recheck_cable(rescan=False)
        assert w.cfg.route == "cable"
        assert wiz.btn_attach.isHidden() and wiz.btn_mic_instead.isHidden()
        assert not wiz._mic_action()   # (Next isn't "Install driver")
        assert not wiz.btn_cable.isHidden()
        assert "ARM processor" in wiz.cable_status.text()
    finally:
        wiz.timer.stop()
        wiz.discord_timer.stop()
        wiz.deleteLater()


def test_the_guide_has_nothing_to_install_where_the_cable_is(window, monkeypatch, arm):  # noqa: F811
    w = window
    _on_the_mic_route(w, monkeypatch)
    _plugged_in(monkeypatch, CABLE_IN)
    wiz = SetupWizard(w)
    try:
        monkeypatch.setattr(wiz, "_open_cable", lambda: None)
        wiz.go(wiz.send_index)
        wiz.recheck_cable(rescan=False)
        assert w.cfg.route == "cable" and w.cfg.main_device == CABLE_IN
        assert wiz.route_ok()
        assert wiz.btn_cable.isHidden()
        assert wiz.btn_attach.isHidden() and wiz.btn_mic_instead.isHidden()
        assert "Installed and connected" in wiz.cable_status.text()
    finally:
        wiz.timer.stop()
        wiz.discord_timer.stop()
        wiz.deleteLater()


def test_the_cable_installs_without_the_box_that_talks_them_out_of_it(arm):
    did = []
    assert cableconfirm.ask(None, lambda: did.append("cable"),
                            lambda: did.append("mic")) is None
    assert did == ["cable"]


def test_arm_pcs_are_counted_by_a_fixed_name(monkeypatch, arm):
    assert "arm-pc" in usage.features_now(Config())
    monkeypatch.setattr(processor, "native", lambda: "x64")
    assert "arm-pc" not in usage.features_now(Config())
    assert {"arm-pc", "mic-arm-pc", "mic-effect-not-running-arm-pc"} <= set(usage.FEATURES)


@pytest.mark.parametrize(("word", "line"), [("arm64", "processor: arm64"),
                                            ("", "processor: unknown")])
def test_the_mic_log_names_the_processor(monkeypatch, word, line):
    monkeypatch.setattr(processor, "native", lambda: word)
    assert line in micreport.build("code-8", "Microphone", GUID).split("\n\n")[0].splitlines()
