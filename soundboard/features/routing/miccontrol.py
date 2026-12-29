"""Straight into the mic and the virtual cable, in the main window: the mic effect's status
on the Setup tab, putting it on the mic (and back on by itself when Windows takes it
off), the mic helper, noticing when it stops working and falling back to the cable;
the cable's install, removal and sample-rate fix; opening Windows' mic settings.

MainWindow makes one ``MicControl`` (``MainWindow.micctl``); everything here runs on the
UI thread except the jobs it hands to workers."""
from __future__ import annotations

import html
import logging
import subprocess
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QPushButton

from engine.mic import (directmic, michelper, micprobe, micring, processor, sonarkeep,
                        voicemeeter)
from soundboard.core.community import achievements
from soundboard.ui.kit.appearance import theme
from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.core.runtime.pollthread import PollThread
from soundboard.online.services import micreport
from soundboard.online.network import net
from engine.playback import engine as eng
from engine.playback.devicelist import virtual_mic_for
from soundboard.i18n import _
from soundboard.win import systools
from soundboard.ui.kit import busy, reveal, worker
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs import modalframe, pcrestart
from soundboard.features.setup.devices import virtualmicbox
from soundboard.ui.window.controller import Controller
from soundboard.features.routing.routecontrol import MIC_FAILED

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

NEEDS_CLICK = "mic-needs-click"   # the toast key of _tell_click
HELPER_RETRY_S = 60.0   # a mic helper check that failed is tried again after this long
# The mic check after a set-up (probe_mic) is only counted for now: how often the probe
# goes missing on mics nobody here could test (a headset brand's own effect on the mic)
# decides whether the card's Repair is switched on.
PROBE_SHOWS = False
# The probe is as quiet as a room, so a song going out to others at the same time drowns
# it (it scores like "not there"). While one plays the probe waits, trying again after:
PROBE_WAIT_S = 3.0
MIXER_BACK_S = 4.0   # Voicemeeter's audio engine told to restart: sound again after this


class MicControl(Controller):
    """The mic effect and the virtual cable of one MainWindow (``mw``)."""

    _mic_updating = False   # attach_mic was started from it (its own result messages)
    # the app whose mic it is and the real mics, or a brand and None (blocking_driver)
    _blocked: tuple[str, list[str] | None] | None = None
    _autofixing = False     # attach_mic(auto=True): the app's own repair, nobody clicked
    _autofix_err = ""       # that repair failed: the card asks for a click until it works
    fail_code = ""          # the last set-up failed: its short code, for the report button
    _not_running_sent = False   # "Not running" on the mic card: its log went this launch
    not_started = False     # the last set-up said the effect didn't start: logged already
    _ran_again = True       # ...and it runs again since (or never stopped): counted once
    _repair_since = False   # a set-up or repair was started since it stopped
    # the card said no sound comes from the mic: (its count's name, the mic), or None
    _said_silent: tuple[str, str | None] | None = None
    _no_sound_since: float | None = None   # mic_no_sound: the mic is open, nothing comes
    _sound_since: float | None = None      # ...and since when it does again
    _log_sent = False       # a log of a failure is on its way: the card says so
    _mic_fail_kind = ""     # the last set-up's directmic.FAIL_KINDS word, for the count
    _autofix_tried = False  # it ran since the mic last worked (once per time it's off)
    _declined = False       # the last set-up's Windows prompt got a No
    _raised = None          # exit code 1: directmic.raised_why() of that set-up
    _fallback = None        # directmic.helper_fallback() of that set-up
    _stuck = ""             # exit code 6: directmic.stuck_why() of that set-up
    _unstarted = ""         # exit code 8: directmic.unstarted_why() of that set-up
    _unstarted_on = ""      # ...and directmic.mic_kind() of its mic
    _stream_slot = False    # set up in the mic's stream slot: its endpoint slot never ran
    _on_virtual = False     # set up on a virtual mic another app makes
    _virtual_app = ""       # ...or not started on one: whose, as a fixed word
    _fell_back = False      # the picked mic was gone: Windows' default one was set up
    _helper_checking = False
    _helper_failed = False  # the last check raised: the next waits HELPER_RETRY_S
    _helper_check_at = 0.0  # when the last check started (time.monotonic())
    _helper_switching = False   # switch_helper(False) is removing it
    helper_removed = Signal(bool)    # (that job's answer: it's gone)
    helper_switched = Signal(bool)   # the helper's switch ended up on (True) or off
    _following_effect = False
    _not_run_on: str | None = None   # the mic the effect is on, but not run by Windows
    _cable_counted = False   # ...and the cable carries the sounds: counted once a launch
    _alive_before: frozenset = frozenset()   # other mics with sound before the set-up
    _probe_due = False      # a set-up worked: probe_mic once it's running
    _probing = False
    _probe_waiting = False  # a sound was playing: probe_mic is tried again (PROBE_WAIT_S)
    cut_off_found = Signal(object)   # _cut_off_work's answer
    _unblock_tried = False  # Voice Clarity or "enhancements off" undone by itself this run
    _click_told: frozenset[str] = frozenset()   # _tell_click: said this run, by reason
    _click_up = False       # ...and its card was put up, not taken down yet
    _unblocked = ""         # ...what that repair undoes ("clarity"/"enh-off"), while it runs
    _probe_missing = False  # the probe didn't come out of the mic: the card says so

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.cable_bad = []               # cable ends not at 48 kHz (_check_cable_format)
        # Smart App Control blocks the effect, or this PC's processor can't run it: only
        # the cable carries sounds (_show_mic_status)
        self.only_cable = False
        # SteelSeries Sonar's devices, set back after Windows' audio restarts (keep_sonar)
        self.sonar = sonarkeep.SonarKeep(directmic.sonar_devices, directmic.sonar_set_back)
        self.sonar_poll = PollThread("sonar-keep")
        self.helper_removed.connect(self._helper_removed)
        self.cut_off_found.connect(self._cut_off_told)

    def keep_sonar(self):
        """About once a second: while the mic is SteelSeries Sonar's, its devices are
        noted, and set back when an audio restart moved them (engine.mic.sonarkeep).
        Not during the mic effect's own steps: they set Sonar back themselves."""
        mw = self.mw
        mic = mw.cfg.mic_device or ""
        on = mic.startswith(directmic.SONAR_MIC) and not mw._attaching
        do = self.sonar.tick(time.monotonic(), on, mw.engine.mic_live())
        if do == "note":
            self.sonar_poll.run(lambda: self.sonar.note(time.monotonic()))
        elif do == "back":
            self.sonar_poll.run(lambda: self.sonar.back(time.sleep, time.monotonic))

    def _mic_update_due(self) -> bool:
        mw = self.mw
        cfg = mw.cfg
        return (cfg.route == "mic" and bool(cfg.mic_device) and not mw._attaching
                and directmic.status(cfg.mic_device) == "outdated")

    def _accept_mic_update(self):
        """Setup's Update now: the mic, the route or the part may have changed since the
        banner was drawn, so check again before Windows is asked."""
        mw = self.mw
        if not self._mic_update_due():
            cfg = mw.cfg
            if cfg.route == "mic" and directmic.works(directmic.status(cfg.mic_device)):
                mw.toast(_("Your mic is already up to date."), "ok")
            else:
                mw.toast(_("Nothing to update now: your mic settings changed."))
            return
        log.info("updating the mic part (asked)")
        self._mic_updating = True
        mw.toast(_("Updating Onion Board's part of your mic so every app hears your "
                     "sounds: click Yes when Windows asks.") if michelper.will_ask() else
                   _("Updating Onion Board's part of your mic so every app hears your sounds."))
        self.attach_mic(clean=True)

    def _check_cable_format(self):
        """Note which ends of the cable in use aren't at 48 kHz (shown on the Setup tab)."""
        mw = self.mw
        main = mw.routectl._main_name()
        self._set_cable_bad(self._cable_ends(main, eng.virtual_mic_for(main)))

    @staticmethod
    def _cable_ends(main: str | None, vm: str | None) -> list:
        """The ends of the cable `main` -> `vm` with their formats (a COM call: any thread)."""
        from engine.mic import cableformat
        try:
            return cableformat.pair(cableformat.cable_ends(), main, vm) if vm else []
        except Exception:  # noqa: BLE001 - only a hint
            log.debug("cable format check failed", exc_info=True)
            return []

    def _set_cable_bad(self, ends: list):
        self.cable_bad = [x for x in ends if not x.ok]
        if self.cable_bad:
            log.info("cable not at 48 kHz: %s",
                     ", ".join(f"{x.name} @ {x.rate}" for x in self.cable_bad))

    def fix_cable_format(self, quiet: bool = False, then=None, failed=None):
        """Put both ends of the cable on 48 kHz, then reopen the streams at the new rate,
        all on the device thread (a stuck driver takes seconds, or hangs). then(it
        worked) runs on the UI thread afterwards; failed() if a step raised."""
        mw = self.mw
        dev = mw.devctl
        from engine.mic import cableformat

        def start():
            try:
                main = mw.routectl._main_name()
                vm = eng.virtual_mic_for(main)
            except Exception:   # (PortAudio's list; _dev_pump lets the claim go)
                if failed is not None:
                    failed()
                raise

            def change():
                ends = self._cable_ends(main, vm)
                return ends, cableformat.fix(ends)   # (only the ones not on 48 kHz)
            dev._off_ui(change, changed, failed)

        def changed(result):
            ends, ok = result or (self.cable_bad, False)   # (None: it raised, logged)
            self._set_cable_bad(ends)
            if mw._shut_down or not self.cable_bad:   # quit meanwhile, or nothing to fix
                mw.engine.devices.release()
                if then is not None and not mw._shut_down:
                    then(True)
                return
            # the rates changed: rescan and reopen (re-checks cable_bad too)
            dev._refresh_off_ui(lambda _msg: reopened(ok), failed=failed)

        def reopened(ok):
            if mw._shut_down:
                return
            if not quiet:
                if ok and not self.cable_bad:
                    msg, kind = _("✓ The cable is on 48 kHz both ends now. If Discord goes "
                                  "quiet, rejoin the voice channel."), "ok"
                else:
                    msg, kind = _("Couldn't change the cable's format. Set it by hand: Sound "
                                  "settings → the cable → Advanced → 48000 Hz."), "warn"
                mw.toast(msg, kind)
            if then is not None:
                then(ok)
        dev._when_devices_free(start)

    def fix_cable_clicked(self):
        """Setup's Fix the cable: the button says what it's doing, then how it went."""
        btn = self.mw.btn_cablefix
        if busy.is_busy(btn):
            return
        release = busy.hold(btn, _("Switching the cable to 48 kHz…"))
        self.fix_cable_format(
            then=lambda ok: release(_("✓ Done") if ok and not self.cable_bad
                                    else _("Couldn't, see below")),
            failed=lambda: release(_("Didn't work, try again")))

    @staticmethod
    def declined_text() -> str:
        """The set-up's Windows prompt got a No: said in the card, whatever the route."""
        return _("You clicked <b>No</b>, so nothing changed. Try again and click "
                 "<b>Yes</b> when Windows asks.")

    def _show_mic_status(self, direct: str, state: str, settling: bool,
                         step: str) -> tuple[str, str | None]:
        """Straight into the mic, on the Setup tab: fills the status box and the pill,
        and gives (the reason the user is needed or "", the one button's words or
        None). One rule: the card asks for a click only when the app can't go on
        without one (the first set-up, a No, no usable mic helper, a repair that
        failed); otherwise it's the status box, and Windows taking it off the mic is
        fixed by itself. `step`: what the old card said for this state."""
        from soundboard.features.setup.devices import audiorecovery
        mw = self.mw
        e = mw.engine
        ask = michelper.will_ask()
        if michelper.known() is None:
            self._check_helper()   # once, at start: the texts follow its answer
        name = mw.cfg.mic_device or _("your mic")
        needed_no = self.declined_text()
        said = ""   # a usage count's name for what the card says, or ""
        click = ""   # what one click on Repair fixes, said outside this tab too (_tell_click)

        def needed(reason):   # a No beats every other reason: it's what just happened
            return needed_no if self._declined else reason

        if directmic.works(direct):
            self._autofix_tried = False   # working: the next time it's off is fixed again
            self._keep_worked()
        no_mic = not mw.cfg.mic_device
        # set up, its stream open, the effect never ran, and Smart App Control on
        sac = (state == "unrouted" and e.main_stream is not None and not mw._attaching
               and directmic.smart_app_control_on())
        no_sound = self.mic_no_sound()
        sac = sac and not no_sound
        arm = state != "ok" and directmic.wrong_processor()
        self.only_cable = sac or arm
        # (tone, icon, headline, pill, reason, button)
        if mw._attaching and self._autofixing:
            look = ("warn", "reload", _("Fixing your mic…"), _("Fixing…"),
                    _("Windows took Onion Board off your mic. It's going back on: your "
                      "sound drops out for a second."), None)
        elif mw._attaching and audiorecovery.taking_off(mw):
            off = audiorecovery.taking_off(mw)   # (Remove: never "Setting up…")
            look = ("warn", "reload", off, off, step, None)
        elif mw._attaching:
            look = ("warn", "reload", _("Setting up…"), _("Setting up…"), step, None)
        elif arm:
            # before "No mic found" and Repair: neither a mic nor a repair changes it
            said = "mic-arm-pc"
            look = ("error", "warn", _("The driver doesn't work on this PC"),
                    _("Not working"), directmic.arm_pc(), _("Use the cable"))
        elif state == "missing" and settling:
            look = ("warn", "reload", _("Starting…"), _("Setting up…"), step, None)
        elif no_mic:
            # no mic for the sounds to go into, so never the green "they go into your mic"
            look = (("warn", "mic", _("No mic picked"), _("No mic"), _(
                "Pick your mic and your sounds go into it."), None) if mw.cb_mic.count() else
                    ("warn", "mic", _("No mic found"), _("No mic"), _(
                        "Plug one in. Or restart your PC and install the virtual cable again: "
                        "it works without a mic.") if mw._cable_gone else _(
                        "Plug one in, or pick <b>Virtual cable</b> above: it works without "
                        "a mic."), None))
        elif self.mic_unplugged() and (headset := directmic.sound_only(mw.cfg.mic_device)):
            # a Bluetooth headset still playing with its mic half dropped (AirPods): "is
            # it plugged in?" read as the app being wrong, it was connected
            said = "mic-unplugged"
            look = ("warn", "mic", _("Your headset's mic is off"), _("Mic off"), _(
                "The mic on <b>{headset}</b> disconnected. Reconnect it and your sounds go "
                "out again.", headset=html.escape(headset)), None)
        elif self.mic_unplugged():
            # Windows still knows it, it's just not there: nothing to repair or set up
            said = "mic-unplugged"   # the card said so (never which mic)
            look = ("warn", "mic", _("Is your headset plugged in?"), _("Unplugged"), _(
                "Windows can't find <b>{mic}</b> right now. Plug it in, or switch it on if "
                "it's wireless. No mic at all? Pick <b>Virtual cable</b> above: it works "
                "without one.", mic=html.escape(name)), None)
        elif directmic.needs_repair(direct):
            # (an older one will do, unless it's too old for this mic: directmic._via_helper)
            known = michelper.known(False) and directmic.helper_undoes(mw.cfg.mic_device)
            if known and self._autofix_tried and not self._autofix_err:
                # fixed, and Windows took it off again: no loop of audio restarts
                self._autofix_err = _("Windows took it off again")
            if known and not self._autofix_err:
                QTimer.singleShot(0, mw, lambda: self._auto_fix(direct))
                look = ("warn", "reload", _("Fixing your mic…"), _("Fixing…"),
                        _("Windows took Onion Board off your mic. It's going back on: "
                          "your sound drops out for a second."), None)
            elif known is None:
                look = ("", "reload", _("Checking your mic…"), _("Setting up…"), "", None)
            elif self._autofix_err:
                look = ("error", "warn", _("Windows took Onion Board off your mic"),
                        _("Repair needed"), needed(_(
                            "Onion Board couldn't fix it by itself: {error}. Click <b>Try "
                            "again</b>, and if Windows asks for permission, click <b>Yes</b>.",
                            error=html.escape(self._autofix_err.rstrip(".")))),
                        _("Try again"))
            else:
                click = "taken-off"
                look = ("error", "warn", _("Windows took Onion Board off your mic"),
                        _("Repair needed"), needed(_(
                            "A driver or Windows update does that. Click <b>Repair</b>, then "
                            "<b>Yes</b> when Windows asks.")), _("Repair (one click)"))
        elif not directmic.works(direct):
            # named for what's missing (the sounds), never "your mic": the mic works, its
            # level moves, and "Your mic: Not set up" read as a broken mic
            look = ("warn", "mic",
                    _("Your sounds aren't in your mic yet") if direct == "missing"
                    else _("Your sounds are on another mic"),
                    _("1 step left"), needed(directmic.with_helper_note(
                        _("Others hear your voice, but not your sounds. One click adds Onion "
                          "Board's audio driver to this mic, so Discord and games hear your "
                          "sounds too. Windows asks once: click <b>Yes</b>.")) if ask else
                        _("Others hear your voice, but not your sounds. One click adds Onion "
                          "Board's audio driver to this mic, so Discord and games hear your "
                          "sounds too.")), _("Put my sounds straight into my mic"))
        elif state == "ok" and self._probe_missing:
            # set up and running, but the probe didn't come out of the mic (probe_mic):
            # a voice chat wouldn't hear the sounds either
            look = ("error", "warn", _("Your sounds aren't in your mic yet"),
                    _("Not working"), needed(_(
                        "Onion Board is on your mic, but a test sound didn't come through "
                        "it. Click <b>Repair</b> to put it on again.")),
                    _("Repair (one click)"))
        elif state == "ok" and self._mic_sends_nothing():
            # no sound from the mic since it was picked: a wireless headset switched off (its
            # dongle stays plugged in), muted, its boom mic pulled out, or its noise removal
            # shutting it until the first word, so the text says that can be fine too.
            # The effect still sends the sounds on that silence, so nothing is broken:
            # others hear just the sounds (a mic stuck after an audio restart: Reinstall)
            said = "mic-silent"
            look = ("ok", "check", _("Your sounds go into your mic"), _("Connected"), _(
                "No sound from your mic yet, so others hear only your sounds. That's fine if "
                "it stays silent until you talk. Is it muted or switched off? Turn it on and "
                "they hear you too."), None)
        elif state == "ok" and directmic.clownfish(mw.cfg.mic_device):
            # another app's effect on the same mic. Only "can": it may work with both
            said = "mic-clownfish"
            look = ("ok", "check", _("Your sounds go into your mic"), _("Connected"), _(
                "<b>Clownfish Voice Changer</b> is on this mic too. It can stop others from "
                "hearing your sounds. If they can't hear them, uninstall Clownfish."), None)
        elif state == "ok":
            look = ("ok", "check", _("Your sounds go into your mic"), _("Connected"), "", None)
        elif no_sound:
            # open, with the effect on it, and nothing comes from the mic: the sounds have
            # nothing to go out on, and a repair can't change that
            said = "mic-no-sound"
            look = ("warn", "mic", _("No sound from your mic"), _("Mic off"),
                    directmic.mic_silent(), None)
        elif sac:
            # Smart App Control blocks the effect's file (it isn't signed): a repair only
            # puts the same kind of file back, so the card's one button is the cable
            said = "mic-sac-blocked"
            look = ("error", "warn", _("Smart App Control blocks it"), _("Not working"),
                    needed(directmic.smart_app_blocks()), _("Use the cable"))
        elif (state == "unrouted" and e.main_stream is not None
              and directmic.clarity_blocks(mw.cfg.mic_device)):
            # switched on in Windows' Sound settings since the set-up: a repair undoes it
            said = "mic-voice-clarity"
            look = self._unblocking("clarity") or (
                "error", "warn", _("Voice Clarity blocks it"), _("Not working"), needed(_(
                    "Windows' <b>Voice Clarity</b> is on for this mic, and Onion Board can't "
                    "run with it. Click <b>Repair</b> to turn Voice Clarity off and get your "
                    "sounds back in your mic.")), _("Repair (one click)"))
        elif (state == "unrouted" and e.main_stream is not None
              and directmic.enh_off_blocks(mw.cfg.mic_device)):
            # switched off in Windows' Sound settings or by the driver: a repair turns it on
            said = "mic-enh-off"
            look = self._unblocking("enh-off") or (
                "error", "warn", _("Audio enhancements are off"), _("Not working"), needed(_(
                    "Windows turned <b>Audio enhancements</b> off for this mic, and Onion "
                    "Board can't run without them. Click <b>Repair</b> to turn them back "
                    "on and get your sounds back in your mic.")), _("Repair (one click)"))
        elif state == "unrouted" and mw.statusctl.main_awaited():
            look = ("warn", "reload", _("Starting…"), _("Starting…"), step, None)
        else:   # set up, but Windows isn't running it or it won't open: the step says why
            look = ("error", "warn",
                    _("Not running") if state == "unrouted" and e.main_stream is not None
                    else _("Can't reach it"), _("Not working"), needed(step),
                    _("Repair (one click)"))
        if look[-1] and said in ("mic-voice-clarity", "mic-enh-off"):
            click = said
        self._tell_click(click, look[2], look[4], look[5])
        self._count_mic_back(said)
        for k in ("mic-unplugged", "mic-silent", "mic-no-sound", "mic-clownfish", "mic-arm-pc",
                  "mic-sac-blocked",
                  "mic-voice-clarity", "mic-enh-off"):
            usage.shown(k, said == k)
        tone, icon, headline, pill, reason, button = look
        self._set_status(tone, icon, headline)
        mw.mic_pill.setText(pill)
        theme.set_tone(mw.mic_pill, tone)
        if tone == "ok" and mw._mic_tone not in (None, "ok"):
            # it just started working (set up, repaired, back on): say so with a flash,
            # not only with boxes going away
            reveal.flash(mw.mic_status, mw.mic_state_icon)
        mw._mic_tone = tone
        return reason or "", button

    def _tell_click(self, why: str, title: str = "", reason: str = "",
                    button: str | None = None):
        """The mic needs one click (`why`; "": it doesn't, or not any more): said on a card
        with that button, since the reason is only on the Setup tab and people who never
        open it stayed unheard for days. Once a run for each reason, and not over the Setup
        tab itself. A No is an answer: not said again."""
        mw = self.mw
        if not why or self._declined:
            if self._click_up:   # (asked at every redraw)
                self._click_up = False
                mw.unsay(NEEDS_CLICK)
            return
        if why in self._click_told or mw.tabs.currentWidget() is mw.setup_page:
            return
        self._click_told |= {why}
        self._click_up = True
        usage.used("mic-repair-told")

        def repair():
            usage.used("mic-repair-told-clicked")
            mw.tabs.setCurrentWidget(mw.setup_page)   # (what happens now, and Windows' Yes)
            self.attach_mic()
        # (`reason` is the Setup tab's own rich text, so not through `tell`, which escapes it)
        head = title if why == "taken-off" else _("Your sounds aren't in your mic yet")
        mw.toast(f"<b>{head}</b><br>{reason}", "error", action=(button, repair),
                 key=NEEDS_CLICK, on_window=True)

    def _set_status(self, tone: str, icon: str, headline: str):
        """The status box's icon and headline, on every route."""
        mw = self.mw
        mw.mic_line.setText(headline)
        theme.set_tone(mw.mic_line, tone)
        row = mw.btn_micredo.sizeHint().height()
        if mw.mic_line.minimumHeight() != row:
            mw.mic_line.setMinimumHeight(row)
            mw.mic_icon_col.setContentsMargins(
                0, max(0, (row - mw.mic_state_icon.height()) // 2), 0, 0)
        colour = {"ok": "ok_text", "warn": "warn_text", "error": "error_text"}.get(tone, "muted")
        if (icon, colour) != mw._mic_icon:
            mw._mic_icon = (icon, colour)
            icons.set_label_icon(mw.mic_state_icon, icon, colour, size=20)

    def _other_mics_alive(self, mic: str) -> frozenset:
        """Before a set-up (on its thread): the other mics with sound now. One of them
        sending only zeros after it was cut off by it (an app between the mic and a
        voice chat, with a virtual mic of its own). Not the far end of a cable the app
        itself plays into: it's silent afterwards because the sounds go into the mic
        now. A check: never fails the set-up."""
        try:
            target = (directmic.endpoint_for(mic) or "").lower()
            mics = directmic.capture_endpoints()
            names = [e["name"] for e in mics]
            e = self.mw.engine
            fed = {virtual_mic_for(n, names)
                   for n in (e.names.get("main"), e.names.get("obs"), *e.copy_names)}
            return frozenset(micprobe.alive(
                [m["guid"] for m in mics
                 if m["active"] and m["guid"] != target and m["name"] not in fed]))
        except Exception:  # noqa: BLE001
            log.info("couldn't listen to the other mics", exc_info=True)
            return frozenset()

    def test_mic(self):
        """Play the setup guide's test sound into the mic (and headphones) so the user
        can check whether their sounds come through."""
        achievements.bump("mic_tests")
        mw = self.mw
        e = mw.engine
        if e.main_stream is None:
            mw.toast(_("Your mic isn't connected yet."), "warn")
            return
        if not e.sending:
            mw.toast(_("Sending is off. Turn it on to send the test sound to your mic."), "warn")
            return
        from soundboard.features.setup.wizard.testtune import test_tune
        e.play("__setup__", test_tune(), 1.0)

    def probe_mic(self):
        """Once a set-up works (statuscontrol, the card turned green): the board plays
        micprobe's probe into the mic only (never into your own headphones) and listens
        to the mic and the other mics that had sound before (micprobe.check). Not when
        the sounds aren't sent at all (muted, voice only): nothing to find then. Not
        while a sound plays to others either: it would drown the probe (PROBE_WAIT_S)."""
        mw = self.mw
        e = mw.engine
        if not self._probe_due or self._probing or self._probe_waiting or mw._attaching:
            return
        guid = directmic.endpoint_for(mw.cfg.mic_device)
        if (not guid or mw.cfg.route != "mic" or e.main_stream is None or not e.sending
                or e.mic_only() or e.sound_vol <= 0.05):
            self._probe_due = False
            log.info("mic probe skipped (nothing sent to others now)")
            return
        if e.any_playing():
            log.debug("mic probe waits: a sound is playing to others")
            self._probe_waiting = True
            QTimer.singleShot(int(PROBE_WAIT_S * 1000), mw, self._probe_again)
            return
        self._probe_due = False
        self._probing = True
        data = micprobe.probe()
        gain = min(1.0 / e.sound_vol, 10.0)   # the sounds' volume to others: undone
        before = self._alive_before

        def play():
            e.play("__probe__", data, gain, mode="restart", src_rate=micprobe.SR,
                   only="main")

        def drowned(res):
            # a sound started meanwhile and may have drowned the probe: can't tell
            if res.real is False and e.any_playing():
                log.info("mic probe: a sound started meanwhile, so it can't tell")
                res.real = None
            return res

        def work():
            res = drowned(micprobe.check(play, guid, before))
            if res.real is False:   # once more: a word said right then can hide it
                res = drowned(micprobe.check(play, guid, before))
            return res
        worker.run(work, mw.mic_probed, "mic-probe", error=lambda err: None, owner=mw)

    def _probe_again(self):
        self._probe_waiting = False
        if not self.mw._shut_down:
            self.probe_mic()

    def _mic_probed(self, res):
        mw = self.mw
        self._probing = False
        if res is None or mw._shut_down:
            return
        usage.used("mic-probe-heard" if res.real else
                   "mic-probe-missing" if res.real is False else "mic-probe-unsure")
        if res.real is False:
            log.warning("the probe didn't come out of the mic: %s", res.scores)
        if res.dead:
            worker.run(self._cut_off_work, self.cut_off_found, "mic-cut-off",
                       error=lambda err: None, owner=mw,
                       args=(directmic.endpoint_for(mw.cfg.mic_device), res.dead))
        if PROBE_SHOWS and res.real is False:
            self._probe_missing = True
            mw.statusctl._update_status()

    def _cut_off_work(self, real: str, dead: list[str]):
        """The other mics that send only zeros since the set-up (on a thread): Voicemeeter
        is told to restart its audio, which it needs after Windows' own restarted; the
        rest are listened to until it's sure (micprobe.settle). (back, cut off, no
        answer), or None when another set-up began meanwhile (it checks them itself)."""
        mw = self.mw
        before = self._alive_before

        def stop():
            return mw._shut_down or mw._attaching or self._alive_before is not before
        log.info("only zeros since the set-up: %s", dead)
        dead = [g for g in dead if g not in micprobe.alive(dead)]
        names = {e["guid"]: e["name"] for e in directmic.capture_endpoints()}
        mixer = [g for g in dead if voicemeeter.is_its_mic(names.get(g))]
        back: set[str] = set()
        if mixer and not stop() and voicemeeter.restart_audio():
            time.sleep(MIXER_BACK_S)
            back = micprobe.alive(mixer)
        sure, unsure = micprobe.settle(real, [g for g in dead if g not in back], stop,
                                       lambda: not mw.engine.any_playing())
        return None if stop() else (sorted(back), sure, unsure)

    def _cut_off_told(self, found):
        mw = self.mw
        if found is None or mw._shut_down:
            return
        back, sure, unsure = found
        for name, guids in (("mic-probe-app-restarted", back),
                            ("mic-probe-app-cut-off", sure),
                            ("mic-probe-app-unsure", unsure)):
            for _g in guids:
                usage.used(name)
        if back or unsure:
            log.info("other mics since the set-up: back %s, no answer %s", back, unsure)
        if not sure:
            return
        log.warning("cut off by the set-up (only zeros now): %s", sure)
        # the name Windows' Sound settings shows first ("SteelSeries Sonar - Microphone"),
        # without the device part in brackets that made it two lines
        names = {e["guid"]: e["name"].removesuffix(f" ({e['device']})") if e.get("device")
                 else e["name"] for e in directmic.capture_endpoints()}
        for g in sure:
            mw.toast(_("<b>{mic}</b> stopped sending sound after the set-up. Restart the "
                       "app it belongs to and it works again.",
                       mic=html.escape(names.get(g, g))), "warn", ms=12000)

    def _unblocking(self, why: str):
        """A Windows setting (`why`: "clarity", "enh-off") keeps the effect from running:
        the repair that undoes it is started by itself, through the mic helper, and this
        is the card meanwhile. Once per run: set again after that, somebody wants it so,
        and the card with its Repair says what it does. None: the card says so now."""
        mw = self.mw
        if self._unblock_tried or self._declined or not self._can_unblock():
            return None
        QTimer.singleShot(0, mw, lambda: self._unblock(why))
        return ("warn", "reload", _("Fixing your mic…"), _("Fixing…"),
                _("Windows took Onion Board off your mic. It's going back on: your sound "
                  "drops out for a second."), None)

    def _can_unblock(self) -> bool:
        """The mic helper can undo it with no prompt: one from before an app update too
        (known() is no for it once the effect changed), unless it's too old for this mic."""
        return bool(michelper.known(False)) and directmic.helper_undoes(self.mw.cfg.mic_device)

    def _unblock(self, why: str):
        mw = self.mw
        blocks = directmic.clarity_blocks if why == "clarity" else directmic.enh_off_blocks
        if (self._unblock_tried or mw._shut_down or mw._attaching or mw.cfg.route != "mic"
                or not self._can_unblock() or not blocks(mw.cfg.mic_device)):
            return
        log.info("a Windows setting (%s) stops the mic effect: undoing it by itself", why)
        self._unblock_tried = True
        self._unblocked = why
        usage.used(f"mic-effect-unblock-{why}")
        self.attach_mic(auto=True)

    def _keep_worked(self):
        """Which mic the effect works on, kept for the next start: that mic back under a
        new id is the same one, and is repaired (micstate._new_id)."""
        mw = self.mw
        mic = mw.cfg.mic_device
        guid = directmic.worked_on(mic) if mic else None
        if mic and guid and mw.cfg.mic_worked != [mic, guid]:
            mw.cfg.mic_worked = [mic, guid]
            mw._save_now()

    def _auto_fix(self, direct: str):
        """Windows took the effect off the mic (a driver or Windows update): put it back
        through the mic helper, no click and no prompt (a toast says what's happening).
        Once per time it's found off: if it fails, the card asks for the click."""
        mw = self.mw
        if (mw._shut_down or mw._attaching or self._autofix_err
                or mw.cfg.route != "mic" or not michelper.known(False)
                or directmic.wrong_processor()):
            return
        if not directmic.needs_repair(directmic.status(mw.cfg.mic_device)) \
                or not directmic.helper_undoes(mw.cfg.mic_device):
            return
        log.info("the mic effect was taken off the mic (%s): fixing it by itself", direct)
        usage.used("mic-effect-taken-off")
        self._autofix_tried = True
        self.attach_mic(auto=True)

    def _app_state(self, state):
        """Back in front after a while (behind a game for an hour, say): the mic
        helper's answer may be stale (another account removed or set it up), so check
        it again; the card's "click Yes" and the fix-by-itself follow the new answer."""
        mw = self.mw
        if (state != Qt.ApplicationState.ApplicationActive or mw._shut_down
                or mw.cfg.route != "mic"):
            return
        ago = michelper.checked_ago()
        if ago is not None and ago > michelper.RECHECK_S:
            self._check_helper("window back")

    def _check_helper(self, via: str = "card"):
        """Is the mic helper usable (michelper.ready runs a process: on a thread)? The
        card redraws with the answer."""
        mw = self.mw
        if self._helper_checking:
            return
        # (a check that failed leaves known() None, which every card redraw asks about:
        # one schtasks call a minute at most, not one per redraw)
        if (self._helper_failed
                and time.monotonic() - self._helper_check_at < HELPER_RETRY_S):
            return
        self._helper_checking, self._helper_check_at = True, time.monotonic()

        def work():
            self._helper_failed = not directmic._helper_check(via)
            return ()

        def failed(_e):
            self._helper_failed = True
            return ()
        worker.run(work, mw.helper_checked, "mic-helper-check", error=failed, owner=mw)

    def _helper_known(self):
        mw = self.mw
        self._helper_checking = False
        mw.statusctl._update_flow()

    def switch_helper(self, on: bool) -> bool:
        """Settings -> Audio -> Mic effect: "Don't ask for admin each time". On: saved,
        and the next step Windows asks for anyway sets the helper up again. Off: the
        helper is removed first (Windows asks once, if it's there), then every step
        asks; a No leaves it on. helper_switched says how it ended. False (nothing
        done) while a mic step runs."""
        mw = self.mw
        if mw._attaching or self._helper_switching:
            return False
        if on:
            self._helper_set(True)
            michelper.state.forget()   # (a look again: it may still be there)
            self._helper_failed = False
            self._check_helper("switched on")
            return True
        self._helper_switching = True
        log.info("switching the mic helper off")

        def work():
            if michelper.installed() or michelper.leftover():
                directmic.remove_helper()
            return not michelper.installed()

        worker.run(work, self.helper_removed, "mic-helper-remove", error=False, owner=mw)
        return True

    def _helper_removed(self, gone: bool):
        mw = self.mw
        self._helper_switching = False
        if gone:
            self._helper_set(False)
            mw.toast(_("The helper is removed. Windows asks for permission each time now."),
                     "ok")
        else:
            log.info("the mic helper is still there: left on")
            mw.toast(_("The helper is still there, so nothing changed. Try again and click "
                       "<b>Yes</b> when Windows asks."), "warn")
            self.helper_switched.emit(True)

    def _helper_set(self, on: bool):
        mw = self.mw
        mw.cfg.mic_helper = on
        directmic.set_helper(on)
        mw._save_now()
        self.helper_switched.emit(on)
        mw.statusctl._update_flow()   # the texts' "click Yes" follow it

    def attach_mic(self, clean: bool = False, auto: bool = False, force: bool = False,
                   again: bool = False):
        """Put the mic effect on the mic in use (Windows asks for admin once; with the
        mic helper set up, not at all), then send what others hear into it. The admin
        step waits, so it runs on a thread. `clean` (the update offer): the old part
        comes off completely first, then the new one goes on, under the same one prompt.
        `auto`: the app's own repair when Windows took it off (_mic_view), through the
        helper only: Windows' prompt never comes up for a click nobody made. `force`
        (Try anyway): also on a virtual mic it never worked in. `again` (Try again, the
        other app turned off): Windows' default mic when that app's went with it."""
        mw = self.mw
        if mw._attaching:
            return
        if directmic.wrong_processor():
            # every button that starts a set-up, a repair or an update: no admin prompt and
            # no audio restart, only why and the way that works
            self._mic_updating = False
            log.info("not put on the mic: this PC's processor is %s", processor.native())
            # (the Setup tab's card says the same, with the same button)
            seen = mw.cfg.route == "mic" and mw.tabs.currentWidget() is mw.setup_page
            if not auto and not seen:
                mw.tell(_("The driver doesn't work on this PC"), directmic.arm_pc(), "warn",
                        action=(_("Use the cable"), mw.routectl.use_cable), key=MIC_FAILED)
            mw.routectl._show_route()   # (the switch, clicked to Driver, goes back)
            mw.statusctl._update_flow()
            return
        mic = mw.cfg.mic_device
        if not mic:
            if not auto:
                mw.toast(_("Pick your mic first (Setup tab → Your mic)."), "warn")
            mw.statusctl._update_flow()   # (the switch, clicked to Driver, goes back)
            return
        mw._attaching = True
        self._repair_since = True
        mw.routectl._show_route()   # the switch says Driver while it's set up
        self._autofixing = auto
        self._probe_missing = False   # (checked again once this one works)
        self._declined = False   # (whatever happens now is what the card says)
        self.fail_code = ""
        if auto:
            mw.toast(_("Fixing your mic… (your sound drops for a second)"))
        else:
            self._autofix_err = ""
            # Bun's show explains the first set-up's wait and Yes; a repair or an
            # update says it in the card instead
            mw._show_bun = directmic.status(mic) in ("missing", "other")
            if mw._attach_release is None:   # released by _update_flow once it works
                mw._attach_release = busy.hold(mw.btn_install, _("Setting up…"))
            if mw._show_bun:
                if mw.setup_show.failing:   # tried again during the last one's sad end
                    mw.setup_show.cancel()
                mw.setup_show.start()
        mw.statusctl._update_flow()
        log.info("attaching the mic effect to %s%s", mic, " (by itself)" if auto else "")

        def failed(e):
            self._mic_fail_kind = ""
            return mic, errors.plain(e) or type(e).__name__
        # the admin prompt can outlast the window (closed and freed meanwhile): then
        # there's nobody to tell (owner)
        worker.run(self._attach_mic_work, mw.mic_attached, "mic-attach", error=failed,
                   owner=mw, args=(mic, clean, auto, force, again, mw.routectl.mic_names()))

    def _attach_mic_work(self, mic: str, clean: bool = False, auto: bool = False,
                         force: bool = False, again: bool = False,
                         names: Sequence[str] = ()):
        self._alive_before = self._other_mics_alive(mic)
        self._fell_back = False
        err = directmic.install(mic, clean=clean, ask_windows=not auto,
                                force=force) or ""
        gone = ("no-mic-gone", "no-mic-off") if again else ("no-mic-gone",)
        if err and not auto and directmic.fail_kind(err) in gone:
            # Windows doesn't know the picked mic any more (an old headset, renamed):
            # the default mic, which the board records meanwhile, is set up instead of
            # a dead end (_mic_attached switches to it)
            other = directmic.fallback_mic(mic)
            if other:
                log.info("the picked mic is gone: setting up Windows' default mic instead")
                mic, err = other, directmic.install(other, clean=clean) or ""
                self._fell_back = True
        # its reason word, kept here: the signal hands _mic_attached a plain str
        self._mic_fail_kind = directmic.fail_kind(err) if err else ""
        self._blocked = None
        if self._mic_fail_kind == "virtual-mic" and not auto:
            guid = directmic.endpoint_for(mic)
            if app := directmic.blocking_app(guid):
                self._blocked = app, directmic.real_mics(n for n in names if n != mic)
            elif brand := directmic.blocking_driver(guid):
                self._blocked = brand, None   # (a real mic: the cable is the way on)
        # the admin step raised: where, what and Windows' error number; or the audio
        # wouldn't stop: which service. From its log (read here, off the UI thread)
        self._raised = directmic.last_raised() if self._mic_fail_kind == "code-1" else None
        self._stuck = directmic.stuck_why() if self._mic_fail_kind == "code-6" else ""
        self._unstarted = directmic.unstarted_why() if self._mic_fail_kind == "code-8" else ""
        self._unstarted_on = directmic.mic_kind(mic) if self._mic_fail_kind == "code-8" else ""
        # the helper's run raised and Windows' prompt ran it instead: where the helper's
        # failed, which the prompt's own result doesn't tell
        self._fallback = directmic.helper_fallback()
        self._stream_slot = not err and any(map(directmic.stream_only, directmic.installed_on()))
        self._on_virtual = not err and directmic.mic_kind(mic) == "virtual"
        self._virtual_app = directmic.virtual_app(mic) \
            if self._on_virtual or self._unstarted_on == "virtual" else ""
        return mic, err

    def _mic_attached(self, mic: str, err: str):
        mw = self.mw
        mw._attaching = False
        mw._done_toast = None
        updating, self._mic_updating = self._mic_updating, False
        auto, self._autofixing = self._autofixing, False
        unblocked, self._unblocked = self._unblocked, ""
        directmic.forget_status()
        # on the mic, but the mic itself came back from the audio restart sending
        # nothing: the effect still sends the sounds on that silence (the card says
        # the mic is silent), so it's set up, not failed
        silent = err == directmic.mic_silent()
        fallback, self._fallback = self._fallback, None
        stream_slot, self._stream_slot = self._stream_slot, False
        on_virtual, self._on_virtual = self._on_virtual, False
        virtual_app, self._virtual_app = self._virtual_app, ""
        fell_back, self._fell_back = self._fell_back, False
        if fallback:
            where, what, num = fallback
            usage.used("mic-effect-helper-fallback")
            usage.used(f"mic-effect-helper-code-1-at-{where}")
            usage.used(f"mic-effect-helper-code-1-{what}")
            usage.used(f"mic-effect-helper-code-1-{num}")
        if silent:
            err, self._mic_fail_kind = "", ""
        if err:
            if mw._attach_release is not None:
                release, mw._attach_release = mw._attach_release, None
                release(_("✗ Didn't work"))
            # another app's mic (or a brand's), and the box asks which way on: nothing was
            # tried, so it's no failed set-up and has no log to send (the box counts itself)
            asked = self._blocked is not None
            log.log(logging.INFO if asked or err == directmic.declined() else logging.WARNING,
                    "not put on the mic: %s", err)
            # an older mic part can still be working (the optional update failed): the
            # status then reads fine, but this attempt didn't work, so Bun mustn't cheer
            mw.setup_show.finish(False)
            kind, self._mic_fail_kind = self._mic_fail_kind or "code-other", ""
            if not asked and err != directmic.declined():   # (those changed nothing)
                self.not_started = kind == "code-8"
                if self.not_started:   # on the mic all the same: only the cable carries sounds
                    self._not_run_on = mic
            if not asked:
                usage.used("mic-effect-fix-failed" if auto else
                           "mic-effect-said-no" if err == directmic.declined() else
                           "mic-effect-failed")
            if updating:
                from soundboard.core.upkeep import updates
                reason = "elevation-declined" if err == directmic.declined() else kind
                updates.report_failure("mic-helper", "", "apply", reason)
            if not asked and (auto or err != directmic.declined()):
                # why, as a fixed word (never err)
                usage.used(f"mic-effect-{'fix-' if auto else ''}failed-{kind}")
                self.fail_code = f"attach-{kind}"   # (a No isn't the app failing)
            raised, self._raised = self._raised, None
            stuck, self._stuck = self._stuck, ""
            unstarted, self._unstarted = self._unstarted, ""
            unstarted_on, self._unstarted_on = self._unstarted_on, ""
            blocked, self._blocked = self._blocked, None
            if kind == "code-1" and raised:
                where, what, num = raised
                usage.used(f"mic-effect-code-1-at-{where}")
                usage.used(f"mic-effect-code-1-{what}")
                usage.used(f"mic-effect-code-1-{num}")
            elif kind == "code-6" and stuck:
                usage.used(f"mic-effect-code-6-{stuck}")
            elif kind == "code-8" and unstarted:
                usage.used(f"mic-effect-code-8-{unstarted}")
            if kind == "code-8" and unstarted_on:
                usage.used(f"mic-effect-code-8-on-{unstarted_on}")
                if virtual_app:
                    usage.used(f"mic-effect-code-8-on-virtual-{virtual_app}")
            if not asked and (auto or err != directmic.declined()):
                self._log_sent = micreport.send(mw.cfg, kind, mic) or self._log_sent
            if auto:
                # the card turns into its one button with the reason (_mic_view)
                self._autofix_err = err
                mw.toast(_("Couldn't fix your mic by itself: see the Setup tab."), "warn")
            elif err == directmic.declined() and not updating:
                self._declined = True   # the card says so, with its button to try again
            elif updating and err == directmic.declined():
                # No to the optional update: the old part keeps working, no box needed
                mw.toast(_("Update cancelled. Your mic part is still the old one: "
                             "update it from the Setup tab."), "warn")
            elif blocked:   # another app's mic, or a brand's: which, and what to do about it
                mw.unsay(MIC_FAILED)
                app, real = blocked
                over = QApplication.activeModalWidget() or mw
                if real is None:   # a brand whose mics don't run it
                    virtualmicbox.ask_driver(
                        over, app, anyway=lambda: self.attach_mic(force=True),
                        cable=mw.routectl.use_cable)
                else:
                    virtualmicbox.ask(
                        over, app, mic, real,
                        use_mic=mw.routectl.use_real_mic,
                        again=lambda: self.attach_mic(again=True),
                        anyway=lambda: self.attach_mic(force=True),
                        cable=mw.routectl.use_cable)
            else:
                # the route stays on the mic: until it's set up, the cable carries the
                # sounds meanwhile (_main_name), and the one-click stays on offer
                # with the way that works on every PC one click away: new users who only
                # got "Try again" tried again (the same failure) and uninstalled
                # (blocked each time, or never ran on this PC: trying again won't help)
                if not err.startswith((directmic.smart_app_blocks(),
                                       directmic.effect_never_ran(),
                                       *map(directmic.driver_mic,
                                            directmic.NO_EFFECT_DRIVERS.values()))):
                    err = _("{error}\n\nTry again any time from the Setup tab.", error=err)
                mw.tell(_("Couldn't put Onion Board on your mic"), err, "error",
                        action=(_("Use the cable"), mw.routectl.use_cable),
                        key=MIC_FAILED)
        else:
            log.info("on the mic now: %s", mic)
            mw.unsay(MIC_FAILED)   # (an earlier try's error is over)
            usage.used("mic-effect-updated" if updating else
                       "mic-effect-fixed" if auto else "mic-effect-on")
            self.not_started, self._not_run_on = False, None   # (it started just now)
            if stream_slot:
                usage.used("mic-effect-stream-slot")
            if on_virtual:
                usage.used("mic-effect-on-virtual")
                if virtual_app:
                    usage.used(f"mic-effect-on-virtual-{virtual_app}")
            if fell_back and mic != mw.cfg.mic_device:
                # the picked mic was gone: set up on Windows' default one instead
                mw.cfg.mic_device = mic
                mw._save_now()
                mw.devctl._reopen_devices()
                mw.toast(_("Windows doesn't know your picked mic any more, so Onion Board "
                           "went on {mic} (Windows' default mic) instead.",
                           mic=html.escape(mic)), "warn")
            if silent:
                usage.used("mic-silent-after-setup")
                from soundboard.features.setup.devices import audiorecovery
                mw.toast(audiorecovery.silent_note(), "warn")
            # Windows takes a few seconds to load it: "starting…" meanwhile, then a
            # redraw when the wait is over (it works by then, or Repair comes back)
            mw._settle_until = time.monotonic() + mw.SETTLE_S
            mw._settle_more = False
            QTimer.singleShot(int(mw.SETTLE_S * 1000) + 200, mw.statusctl._update_status)
            mw.cfg.route = "cable"   # so set_route() applies "mic" in full
            mw.routectl.set_route("mic", attached=True)
            from soundboard.features.setup.wizard.setupwizard import SetupWizard
            modal = QApplication.activeModalWidget()
            # said once it works (_update_flow), with the card turning green and Bun
            # cheering: said now, it came while the card still read "starting…" and Bun
            # was still hammering, and Windows can still fail to load it
            mw._done_toast = ("updated" if updating else
                                "clarity" if unblocked == "clarity" else
                                "fixed" if auto else
                                None if isinstance(modal, SetupWizard) else "done")
            self._probe_due = True   # once it's running (statuscontrol: probe_mic)
        mw.routectl._show_route()
        mw.statusctl._update_status()

    def _ask_mic_effect(self, action: str):
        """The status box's Reinstall / Remove: Settings' audio recovery, on this mic,
        after the same are-you-sure box."""
        from soundboard.features.setup.devices import audiorecovery
        mw = self.mw
        recovery = audiorecovery.recovery_of(mw)
        if recovery.running or mw._attaching:
            return

        def go_on(dialog):
            if recovery.start(action, None, say_done=True):
                dialog.accept()
                mw.statusctl._update_flow()
        audiorecovery.ask(mw, action, [audiorecovery.explanation(
            action, mw.cfg.mic_device or None)], go_on)

    def _pick_mic(self):
        """Your mic -> Pick my mic: the card's mic box, opened."""
        mw = self.mw
        mw.setup_page.ensureWidgetVisible(mw.cb_mic)
        mw.cb_mic.setFocus()
        mw.cb_mic.showPopup()

    def use_cable_instead(self):
        """Straight into my mic isn't working here: send through the virtual cable (set
        it up first if it isn't installed)."""
        mw = self.mw
        if mw._cable_gone:
            # removed, and the PC hasn't restarted: Windows still lists it, but nothing
            # goes into it (_main_name). The card says what it's waiting for, and has the
            # button; the switch stays where it was clicked
            mw.routectl.set_route("cable")
            return
        if mw.routectl._spare_cable_out():
            mw.routectl.set_route("cable")
            mw.toast(_("Sending through the virtual cable. Pick it as the mic in Discord and "
                         "games (Setup tab)."), "ok")
        else:
            mw.cfg.route = "cable"
            mw.routectl._show_route()
            mw.statusctl._update_status()
            self.install_cable()

    def _direct_health(self):
        """What the Setup tab shows about straight into my mic, to redraw it when that
        changes (checked about once a second)."""
        mw = self.mw
        e = mw.engine
        h = (directmic.status(mw.cfg.mic_device), e.main_stream is not None,
             self._direct_not_running(), self.effect_not_run(), bool(e.direct_apps()),
             time.monotonic() < mw._settle_until and e.effect_alive(),   # "starting…" ends
             self._mic_sends_nothing(), self._quiet_again(), self.mic_unplugged(),
             self._said_silent is not None and e.direct_mic_heard(),
             self.mic_no_sound(),
             directmic.sound_only(mw.cfg.mic_device),
             directmic.clownfish(mw.cfg.mic_device),
             directmic.clarity_blocks(mw.cfg.mic_device),
             directmic.enh_off_blocks(mw.cfg.mic_device))
        return h

    def mic_unplugged(self) -> bool:
        """The picked mic isn't there (directmic.unplugged), and no sound comes in from
        it either: Windows' list can lag behind (or a name match miss) while the mic
        works, and "plugged in?" over a moving level read as the app being broken."""
        return directmic.unplugged(self.mw.cfg.mic_device) and not self.mw.engine.mic_live()

    def mic_no_sound(self) -> bool:
        """The mic is open but has sent nothing at all for DIRECT_GRACE_S, not even silence
        (Engine.mic_stalled): the effect has nothing to run on. Held until sound has come
        for a second: the watchdog opens it again every few seconds meanwhile, which looks
        alive for a moment."""
        mw = self.mw
        e = mw.engine
        now = time.monotonic()
        if mw._attaching or mw.cfg.route != "mic" or "mic" in e.errors or e.effect_alive():
            self._no_sound_since = self._sound_since = None
            return False
        if e.mic_stalled():
            self._sound_since = None
            if self._no_sound_since is None:
                self._no_sound_since = now
        elif self._no_sound_since is not None and e.mic_stream is not None:
            if self._sound_since is None:
                self._sound_since = now
            if now - self._sound_since >= 1.0:
                self._no_sound_since = self._sound_since = None
        if self._no_sound_since is None or now - self._no_sound_since <= mw.DIRECT_GRACE_S:
            return False
        from engine.mic import micring
        return not micring.effect_ran_lately()   # (another app's sound from it)

    def _mic_sends_nothing(self) -> bool:
        """The mic, with the effect on it, has been silent for MIC_SILENT_S and no sound has
        come from it since it was picked. One that did give sound works: a headset's noise
        removal sends exact zeros whenever nobody talks, and "muted?" came up at each pause."""
        e = self.mw.engine
        return not e.direct_mic_heard() and e.direct_mic_silent_s() >= self.mw.MIC_SILENT_S

    def _quiet_again(self) -> bool:
        """The mic gave sound, and has been silent for MIC_SILENT_S since (only counted)."""
        e = self.mw.engine
        return e.direct_mic_heard() and e.direct_mic_silent_s() >= self.mw.MIC_SILENT_S

    def _count_mic_back(self, said: str):
        """The usage counts next to what the card says (`said`): sound came from the mic after
        the card said there was none, and a mic that gave sound went silent (not said)."""
        mic = self.mw.cfg.mic_device
        if said in ("mic-silent", "mic-no-sound"):
            self._said_silent = said, mic
        elif self._said_silent and self._said_silent[1] != mic:   # another one was picked
            self._said_silent = None
        elif self._said_silent and self.mw.engine.direct_mic_heard():
            usage.used(f"{self._said_silent[0]}-back")
            self._said_silent = None
        usage.shown("mic-silent-later", self._quiet_again())

    def effect_not_run(self) -> bool:
        """The effect is on the picked mic, but Windows didn't run it when that could last be
        told (_watch_effect): the cable, if there is one, carries the sounds until it does."""
        return self._not_run_on is not None and self._not_run_on == self.mw.cfg.mic_device

    def _watch_effect(self) -> bool:
        """Does Windows run the effect that's on the mic (effect_not_run)? Being on the mic
        doesn't say so. Seen running: yes. Not run while the app's own mic gets sound
        (_direct_not_running), or put on a mic whose sounds are on the cable and not seen
        running yet: no. Anything else (no sound from the mic, or it isn't open) can't tell,
        so the last answer stays. Gives whether it's running right now."""
        mw = self.mw
        mic = mw.cfg.mic_device
        if not mic or not directmic.works(directmic.status(mic)):
            return False
        if mw.engine.effect_alive() or micring.effect_ran_lately():
            self._not_run_on = None
            return True
        if not self.effect_not_run() and (
                mw.engine.names["main"] not in (None, directmic.DEVICE)
                or (time.monotonic() >= mw._settle_until and self._direct_not_running())):
            self._not_run_on = mic
        return False

    def _follow_mic_effect(self):
        """Sending into the mic, and Windows started (or stopped) running the mic effect
        since what others hear was opened: switch to it (or back to the cable) now. Before,
        sounds stayed on the cable until the app restarted, e.g. when Windows loaded the
        effect a while after the app started. Checked about once a second; the streams
        open on the device thread."""
        mw = self.mw
        if mw._attaching or self._following_effect:
            return
        runs = self._watch_effect()
        main = mw.routectl._main_name()
        if (not self._cable_counted and self.effect_not_run()
                and main not in (None, directmic.DEVICE) and self._direct_not_running()):
            self._cable_counted = True
            usage.used("mic-effect-cable-instead")
        if mw.engine.names["main"] == main:
            return
        self._following_effect = True
        on = directmic.works(directmic.status(mw.cfg.mic_device))
        log.info("%s: what others hear goes %s",
                 "the mic effect works now" if runs else
                 "the mic effect is off the mic" if not on else
                 "Windows isn't running the mic effect" if self.effect_not_run() else
                 "the mic effect is on the mic, not seen running yet",
                 "into the mic" if main == directmic.DEVICE else
                 "into the cable" if main else "nowhere")

        def opened(ends):
            self._following_effect = False
            if ends is not None:
                self._set_cable_bad(ends)
            mw.statusctl._update_status()
            mw.routectl._prepare_all()

        def plan():   # worked out when its turn comes
            send = mw.routectl._send_plan()
            return lambda: mw.routectl._open_send(send)
        mw.devctl._device_job(plan, opened)

    def _spare_cable(self) -> bool:
        """VB-Cable still installed, so the Setup tab can offer to remove it (straight
        into the mic it's only the fallback now)."""
        mw = self.mw
        # (Voicemeeter's devices count as virtual outputs, but they aren't what it removes;
        # its setup program stays behind after VB-Cable is gone)
        if mw._cable_gone or all("voicemeeter" in n.lower() for n in eng.virtual_outputs()):
            return False
        if mw._vb_setup is None:      # shown once it's known (_cable_setup_found)
            self._ask_cable_setup()
            return False
        return mw._vb_setup

    def _ask_cable_setup(self):
        mw = self.mw
        if mw._vb_setup_asking:
            return
        from engine.mic import cableremove
        mw._vb_setup_asking = True
        worker.run(lambda: cableremove.setup_exe() is not None, mw.cable_setup_found,
                   "cable-setup", error=False, owner=mw)

    def _cable_setup_found(self, found: bool):
        mw = self.mw
        mw._vb_setup_asking = False
        if found != mw._vb_setup:
            mw._vb_setup = found
            mw.statusctl._update_flow()

    def remove_cable(self, btn: QPushButton | bool = False):
        """Setup tab → Remove the virtual cable (`btn`: the button pressed, the tile's
        by default): VB-Audio's uninstaller, as admin (it waits for Windows' prompt, so
        it runs on a thread)."""
        mw = self.mw
        if busy.is_busy(mw.btn_rmcable_on):
            return
        from engine.mic import cableremove
        self._rmcable_release = busy.hold(btn or mw.btn_rmcable_on,
                                          _("Removing… click Yes when Windows asks"))
        worker.run(lambda: tuple(cableremove.remove() or ("", "")), mw.cable_removed,
                   "cable-remove", owner=mw,
                   error=lambda e: ("error", errors.plain(e) or type(e).__name__))

    def _cable_removed(self, why: str, err: str = ""):
        """remove_cable finished: `why` it didn't work (cableremove.FAILS), "" when it did."""
        mw = self.mw
        if why:
            log.warning("virtual cable not removed (%s): %s", why, err)
            usage.used("cable-remove-failed")
            usage.used(f"cable-remove-failed-{why}")
            self._rmcable_release(_("✗ Not removed"))
            mw.toast(_("The virtual cable wasn't removed: {err}", err=html.escape(err)), "warn")
            return
        usage.used("cable-removed")
        self._rmcable_release()
        mw._cable_gone = True   # stop sending into it now (Windows lists it till a restart)
        if mw.cfg.route == "cable":   # removed from under the sounds: on to the mic
            mw.routectl.use_mic()
        else:
            mw.routectl._apply_send_outputs()
        mw.toast(_("✓ The virtual cable is removed. Restart your PC to finish: until then "
                     "Windows still lists “CABLE Input” / “CABLE Output”."), "ok")
        mw.statusctl._update_status()

    def _direct_not_running(self) -> bool:
        """Set up on the mic, the board's own mic stream open on it for a while, and the
        effect still never ran: Windows isn't running it (exclusive mode, a driver that
        skips effects, a failed load)."""
        mw = self.mw
        e = mw.engine
        # a set-up (or repair) putting it on the mic: Windows starting it can take a minute
        # and more, the card shows that step, and a failed one sends its own log
        # (nor a mic no sound comes from: the effect only runs on sound, see mic_no_sound)
        if e.mic_stream is None or e.effect_alive() or mw._attaching or e.mic_stalled():
            self._direct_dead_since = None
            if not self._ran_again and e.effect_alive():
                self._count_ran_again()
            return False
        # the cached status, not endpoint_for / installed_on: those walk the registry,
        # and this runs every second on the UI thread
        if not mw.cfg.mic_device or directmic.status(mw.cfg.mic_device) in ("missing",
                                                                                "other"):
            return False
        # the effect's own last block, from the ring file: the board's send stream can be
        # shut or reopening (or sending elsewhere) while the effect runs fine, and its
        # effect_alive only sees the ring through that stream
        if micring.effect_ran_lately():
            self._direct_dead_since = None
            if not self._ran_again:
                self._count_ran_again()
            return False
        now = time.monotonic()
        since = getattr(self, "_direct_dead_since", None) or now
        self._direct_dead_since = since
        dead = now - since > mw.DIRECT_GRACE_S
        # (once a launch: the card asks each second. Not after a set-up that already said it
        # didn't start: one failure sent two logs, seconds apart)
        if dead and not self._not_running_sent and not self.not_started:
            self._not_running_sent = True
            # Windows took it off the mic: the card says so and it's put back
            # (_show_mic_status, _auto_fix), so it isn't one Windows won't run, and its log
            # says which it is
            off = directmic.needs_repair(directmic.status(mw.cfg.mic_device))
            if not off:
                self._ran_again = self._repair_since = False
                usage.used("mic-effect-not-running")
                usage.used(f"mic-effect-not-running-{self._not_running_why()}")
            # (the effect running again by the time the log is built: its stream
            # restarting, over by itself, not one to send)
            self._log_sent = micreport.send(mw.cfg, "taken-off" if off else "not-running",
                                            mw.cfg.mic_device,
                                            still=lambda: not micring.effect_ran_lately(),
                                            own_mic=e.own_mic_line) \
                or self._log_sent
        return dead

    def _not_running_why(self) -> str:
        """Why Windows isn't running the effect, as one of usage.MIC_NOT_RUNNING: what is
        known to stop it, else whether it ever ran on this PC."""
        mic = self.mw.cfg.mic_device
        if directmic.smart_app_control_on():
            return "sac"
        if directmic.wrong_processor():
            return "arm-pc"
        if directmic.clarity_blocks(mic):
            return "clarity"
        if directmic.enh_off_blocks(mic):
            return "enh-off"
        return "stopped" if micring.effect_ever_ran() else "never-ran"

    def _count_ran_again(self):
        """It was counted as not running, and runs again in the same launch: once, and
        whether a set-up or repair was started in between."""
        self._ran_again = True
        usage.used("mic-effect-ran-again-repair" if self._repair_since else
                   "mic-effect-ran-again-itself")

    def install_cable(self):
        """The guide's cable step, installing it: quietly, with its checklist (no
        console, no VB-Audio window to click through). Opened once the click that asked
        for it is done (it can come from a closing pop-up)."""
        mw = self.mw
        if mw._cable_gone:   # (the card says to restart first: this wouldn't work yet)
            mw.statusctl._update_flow()
            return
        if not net.allowed("setup_downloads"):   # its download can't go through the app
            mw.toast(html.escape(net.off_message("setup_downloads")), "warn")
            return
        QTimer.singleShot(0, lambda: mw.run_setup(install_cable=True))

    def restart_pc(self):
        """The Your mic card's Restart button, while the cable waits for that."""
        mw = self.mw
        if not modalframe.confirm(mw, _("Restart now?"),
                                  _("Your PC will restart in a few seconds. Save anything you "
                                    "have open first."), _("Restart now"), danger=True):
            return
        mw._save_now()
        release = busy.hold(mw.btn_restart_pc, _("Restarting in a few seconds…"))

        def failed(why: str):
            release()
            mw.toast(_("<span style='color:{colour}'>Couldn't restart the PC ({error}).</span> "
                       "Restart it from the Start menu (Power → Restart); Onion Board will pick "
                       "up here afterwards.", colour=theme.status("warn"),
                       error=html.escape(why)), "warn")
        pcrestart.start(mw, failed)   # (off this thread: starting it held the window)

    def open_recording_tab(self) -> bool:
        """Windows' Sound settings on its Recording tab; False (and how to open it by
        hand, said) when it won't start."""
        try:
            subprocess.Popen([systools.tool("control"), "mmsys.cpl,,1"], creationflags=0x08000000)
        except OSError:
            log.warning("couldn't open the Sound control panel", exc_info=True)
            self.mw.tell(_("Couldn't open the Sound settings"),
                         _("Open it yourself: press Win+R, type  mmsys.cpl  and press "
                           "Enter, then go to the Recording tab."), "warn", 15000)
            return False
        return True

    def open_windows_mic(self):
        mw = self.mw
        vm = mw.statusctl.virtual_mic or _("your virtual cable")
        if not self.open_recording_tab():
            return
        # the steps as the guides show theirs (wizardkit.steps: each number in a column
        # of its own, the words wrapping beside it), not one block of typed-in numbers
        from soundboard.features.setup.wizard.wizardkit import steps
        dlg = modalframe.ModalDialog(mw, _("Game with no mic setting"), icon="info")
        f = dlg.frame
        f.add_text(_("Some games just use Windows' main mic. A sound window just opened:"))
        small = "<br><span style='font-size:9pt'>{}</span>"
        steps(f, _("Right-click <b>{vm}</b> → <b>Set as Default Device</b>", vm=html.escape(vm)),
              _("Right-click it again → <b>Set as Default Communication Device</b>")
              + small.format(_("(voice chat in many games asks Windows for that one)")),
              _("Restart the game."))
        f.add_text(_("Heads-up: voice typing will then also hear your sounds. To undo, do "
                     "the same on your normal mic.")).setObjectName("hint")
        ok = dlg.yes_btn = f.add_button(_("Got it"), primary=True)
        ok.clicked.connect(dlg.accept)
        dlg.focus_first(ok)
        dlg.kind = "notice"   # (tests answer it as the notice it was)
        modalframe._opened(dlg)
        dlg.exec()
