"""The audio devices of the main window: opening them (on a worker, one job at a time), a
rescan when they change or on request, the latency, and following Windows' default output
when it changes; getting them back when one goes away.

MainWindow makes one ``DeviceControl`` (``MainWindow.devctl``); everything here runs on the
UI thread except the device jobs it hands to its worker."""
from __future__ import annotations

import html
import logging
import sys
import threading
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from engine.capture import appaudio
from soundboard.ui.kit.appearance import theme
from engine.mic import cableformat, directmic
from engine.playback import engine as eng
from engine.playback import openwhy
from engine.playback.engine import is_virtual as is_virtual_cable
from engine.playback.engineparts import LITE_BLOCK_S
from soundboard.i18n import _, ngettext
from soundboard.core.runtime.pollthread import PollThread
from soundboard.ui.kit import busy
from soundboard.ui.kit import lite
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

DEFAULT_POLL_IDLE_S = 5  # ...while the window is in the tray or minimised (seconds)
# a device that won't open while Windows lists it: re-scan, then wait this long
# (seconds) before the next re-scan, so one that really won't open isn't re-scanned
# over and over (each re-scan reopens every stream)
RECOVER_WAIT_S = (20, 40, 80, 160, 300)
# ...and one Windows doesn't list (unplugged): looked for at the timer's pace for a
# few checks (a quick re-plug), then only this often (seconds)
GONE_CHECKS, GONE_WAIT_S = 4, 6
# a recording device plugged in or enabled in Windows: Windows writes its device list a
# few times in a row, so it's looked at once, this long (seconds) after the last write
INPUTS_SETTLE_S = 1.0
MME_NAME_LEN = 31   # MME cuts device names to this many characters


def _listed(name: str, names) -> bool:
    """`name` (as the app saved it) is one of `names` (Windows' own), spacing aside.
    A second copy's " #2" (devicelist.copy_of) isn't part of Windows' name."""
    squash = " ".join(eng.copy_of(name)[0].split()).lower()
    return any(" ".join(n.split()).lower() == squash for n in names)


def _in_windows(name: str, names) -> bool:
    """`name` (PortAudio's) is one of Windows' `names`: _listed, or cut short. Without
    WASAPI PortAudio lists MME's names, which stop at 31 characters."""
    if _listed(name, names):
        return True
    own = eng.copy_of(name)[0]
    cut = " ".join(own.split()).lower()
    return len(own) >= MME_NAME_LEN and any(
        " ".join(n.split()).lower().startswith(cut) for n in names)


def _is_cable(name: str | None) -> bool:
    """A virtual cable, which nobody can listen on: what's played into it only comes
    out of its mic end. Not Voicemeeter: people hear themselves through its mixer."""
    return is_virtual_cable(name) and "voicemeeter" not in (name or "").lower()


def cables() -> list[str]:
    """The virtual cables plugged in now (what plays into them), best first. Not
    Voicemeeter's inputs: they're the strips of someone's mixer, so a sound sent into one
    reaches a call only once it's set up there. They're for picking by hand (Send to)."""
    return [n for n in eng.virtual_outputs() if _is_cable(n)]


def _listen_outputs(names) -> list[str]:
    """What the Output box offers: every output but the virtual cables."""
    return [n for n in names if not _is_cable(n)]


START_WAIT_S = 2.0   # how long the start waits for the devices: past it, open_late
LITE_SWAP_MS = 300   # the window's repaint for lite mode is over by then, or the timer waits for it


class DeviceControl(Controller):
    """The audio devices of one MainWindow (``mw``)."""
    cables = staticmethod(cables)   # (for the set-up guide, which can't import this module)

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.start_s = 0.0   # how long the start's _init_devices took (usage.ready)
        # (PySide takes properties and signals as keywords; the stubs don't know)
        self._dev_retry = QTimer(mw, singleShot=True, interval=100, timeout=self._dev_pump)   # pyright: ignore[reportCallIssue]
        self._lite_swap = QTimer(mw, singleShot=True, interval=LITE_SWAP_MS)   # pyright: ignore[reportCallIssue]
        self._lite_swap.timeout.connect(self._lite_swap_due)
        self._late = False   # the start went on without the devices or their list (open_late)
        self._recover_n, self._recover_at = 0, 0.0   # see _recover_devices
        self._default_at = 0.0   # when Windows' default was last looked at (_default_tick)
        self._default_asking = False   # ...and a thread is asking it now
        self._default_poll = PollThread("default-output")
        self._dev_waiting: list = []   # device changes waiting their turn (_when_devices_free)
        self._gone_n = 0   # checks in a row that found the failing device unplugged
        self._cable_fixing = False   # Windows is being moved off the cable (_fix_cable_default)
        self._cable_gave_up = False   # ...and Windows refused: not tried again this run
        self._cable_waiting = False   # ...no real output is plugged in: tried until one is
        # on the cable: (the device sent to, its mic end's name while Windows has that end
        # switched off, else None), as _cable_mic_tick last found
        self._cable_mic: tuple[str, str | None] | None = None
        self._cable_mic_stale = False   # Windows' recording devices changed since
        self._cable_mic_asking = False
        self._inputs_watch = None   # Windows' recording devices (appaudio.EndpointWatch)
        self._inputs_due = 0.0   # ...written: looked at from then (0: nothing to look at)
        self._inputs_tried: set[str] = set()   # new ones a re-scan was already done for
        self._inputs_dropped: set[str] = set()   # ...and gone ones (PortAudio's names)

    def refresh_devices(self) -> str:
        """Re-scan the sound devices and reopen the streams. Returns a short result
        for the button that asked ("✓ Found 7 devices", "No cable yet", …).
        The caller waits for the driver, so nothing on the UI thread uses it (a stuck one
        froze the window): that's _refresh_off_ui, once _when_devices_free."""
        mw = self.mw
        rescanned = self._close_and_rescan()
        mw._vb_setup = None     # installed or removed since: look again
        self._init_devices()
        return self._rescanned(rescanned)

    def _close_and_rescan(self) -> bool:
        """Close every stream and re-scan, holding DEVICES from before the first close to
        the end: PortAudio breaks its heap when a stream is closed on one thread while
        another restarts it. close_streams alone stops waiting after a few seconds and
        closes without DEVICES, and a mic opened between the two (the voice tab's Try
        again has its own thread) was still running when PortAudio restarted."""
        with eng.DEVICES:
            self.mw.engine.close_streams()
            return eng.rescan()

    def _off_ui(self, work, then, failed=None, what: str = "other"):
        """work() on the engine's device thread, then then(its result) back on the UI
        thread. The caller holds the device thread's claim (engine.devices.claim());
        if then() raises it's released, and failed() runs (a button to take back).
        what: the job's word in a report (DeviceWorker.run)."""
        mw = self.mw
        # emptied on the UI thread: the device thread keeps its last job till the next one,
        # and a closed setup guide only `then` still held was freed there (a native crash)
        back = [then, failed]

        def done(result):
            def step():
                then, failed = back
                back.clear()
                try:
                    then(result)
                except Exception:
                    mw.engine.devices.release()   # the next recovery can still run
                    if failed is not None:
                        failed()
                    raise
            try:
                mw.device_step.emit(step)
            except RuntimeError:   # the window is gone (quitting)
                mw.engine.devices.release()
        mw.engine.devices.run(work, done, what)

    def _refresh_off_ui(self, then=None, quiet: bool = False, failed=None):
        """refresh_devices without the slow part on the UI thread: closing every
        stream, the re-scan, opening them again and the cable's format (asked of
        Windows) run on the device thread. The caller holds its claim; it's released
        when this is done, then then() runs. quiet: a re-scan nobody asked for (a
        headset plugged in or pulled out) doesn't say the cable is still missing.
        failed: as in _off_ui."""
        mw = self.mw
        e = mw.engine

        def scanned(rescanned):
            if rescanned is None:   # it raised (logged): leave the streams to the watchdog
                rescanned = False
            self._pick_devices()
            plan = self._device_plan()
            self._off_ui(lambda: self._open_devices(plan),
                         lambda ends: opened(ends, rescanned), failed, "open")

        def opened(ends, rescanned):
            self._devices_opened(ends or [])
            msg = self._rescanned(rescanned, quiet)
            e.devices.release()
            if then is not None:
                then(msg)

        self._off_ui(self._close_and_rescan, scanned, failed, "rescan")

    def _when_devices_free(self, start):
        """start() on the UI thread once it holds the device thread's claim: a
        recovery (or an earlier click) still running there finishes first, and clicks
        take their turns in order. start() hands the claim on to its _off_ui steps,
        and the last of them releases it."""
        self._dev_waiting.append(start)
        self._dev_pump()

    def _dev_pump(self):
        mw = self.mw
        if not self._dev_waiting or getattr(mw, "_shut_down", False):
            return
        if not mw.engine.devices.claim():
            self._dev_retry.start()   # busy: look again in a moment
            return
        start = self._dev_waiting.pop(0)
        try:
            start()
        except Exception:
            mw.engine.devices.release()
            raise
        finally:
            if self._dev_waiting:
                self._dev_retry.start()

    def _device_job(self, plan, then=None):
        """A device change asked for by hand, without the UI thread waiting on a slow
        driver (one stuck after a headset was pulled can take seconds, or hang): once
        the device thread is free, plan() on the UI thread returns the work, work() opens
        and closes streams on the device thread, then then(its result) back here (None
        if either raised)."""
        mw = self.mw
        e = mw.engine

        def start():
            try:
                work = plan()
            except Exception:   # (PortAudio's list; _dev_pump lets the claim go)
                if then is not None:
                    then(None)
                raise

            def guarded():
                # not after the app quit meanwhile. Not held for work(): one stuck device
                # would keep the others out (Engine.open_each); what needs it takes it
                with eng.DEVICES:
                    if getattr(mw, "_shut_down", False):
                        return None
                return work()

            def finish(result):
                e.devices.release()
                if then is not None and not getattr(mw, "_shut_down", False):
                    then(result)
            self._off_ui(guarded, finish, what="pick")
        self._when_devices_free(start)

    def _rescanned(self, rescanned: bool, quiet: bool = False) -> str:
        """After a re-scan: the sounds are prepared for the new rates, and the result."""
        mw = self.mw
        mw.routectl._prepare_all()
        outs = eng.list_devices("output")
        if not rescanned:   # after _init_devices, whose status update would hide it
            mw.say(_("<span style='color:{status}'>Couldn't re-scan devices, "
                       "restart the app to pick up new ones.</span>",
                       status=theme.status('warn')), "warn")
            return _("Couldn't re-scan")
        if mw.cfg.route == "cable" and not any(is_virtual_cable(d["name"]) for d in outs):
            if quiet:
                return _("No cable found yet")
            mw.say(_("<span style='color:{status}'>Still no virtual cable. If you "
                       "just installed it, restart your PC, Windows often only shows "
                       "it after a restart.</span>", status=theme.status('warn')), "warn")
            return _("No cable found yet")
        n = len({d["name"] for d in outs} | {d["name"] for d in eng.list_devices("input")})
        return ngettext("✓ Found {n} device", "✓ Found {n} devices", n)

    def rescan_with_feedback(self, btn, after=None):
        """A Re-scan button: "Scanning…" while it runs (on the device thread: the
        window stays usable even if a driver is stuck), then what it found."""
        mw = self.mw
        if busy.is_busy(btn) or time.monotonic() < (btn.property("scanned_until") or 0):
            # already scanning, or still showing what it found: a re-scan closes and
            # reopens every device, so spam clicks restarted them all over and over
            return
        release = busy.hold(btn, _("Scanning…"))

        def done(msg):
            if after:
                try:
                    after()
                except RuntimeError:   # its dialog was closed while it scanned
                    pass
            try:
                btn.setProperty("scanned_until", time.monotonic() + mw.RESCAN_SHOWN_S)
            except RuntimeError:   # (its dialog was closed)
                pass
            release(msg, int(mw.RESCAN_SHOWN_S * 1000))
        self._when_devices_free(lambda: self._refresh_off_ui(done))

    def set_latency(self, mode: str):
        """'low' (default) or 'high' (bigger buffers: more delay, fewer drop-outs)."""
        mw = self.mw
        if mode not in ("low", "high") or mode == mw.cfg.latency:
            return
        mw.cfg.latency = mode
        mw.engine.latency = mode
        mw._save_now()
        e = mw.engine

        def reopened(_):
            mw.statusctl._update_status()
            self._say_back_on_mic()
        self._device_job(lambda: e.reopen_all, reopened)   # (on the device thread)

    def lite_block_soon(self):
        """Lite mode was just switched: its audio block a moment later (LITE_SWAP_MS), once
        the window has repainted for it. A new stream has nothing queued yet, so that
        work beside the swap made the callbacks late enough to hear a hole."""
        self._lite_swap.start()

    def _lite_swap_due(self):
        self.set_lite_block(lite.on())

    def set_lite_block(self, on: bool):
        """Lite mode's bigger audio block (engineparts.LITE_BLOCK_S) on or off: the
        streams change to it with the sounds going on (Engine.change_block)."""
        e = self.mw.engine
        seconds = LITE_BLOCK_S if on else 0.0
        if seconds == e.block_s:
            return

        self._device_job(lambda: lambda: e.change_block(seconds),
                         lambda _: self.mw.statusctl._update_status())

    def _say_back_on_mic(self):
        """After a restart or an audio buffering change: tell them the board is on the
        mic again (the only other sign is the status strip)."""
        mw = self.mw
        if mw.cfg.route == "mic" and directmic.works(directmic.status(mw.cfg.mic_device)):
            mw.toast(_("Your sounds are back on your mic."), "ok")

    def _init_devices(self):
        """At start, on the UI thread: pick the devices, and have the device thread open
        them. A driver slow to open one, or to read PortAudio's list (that thread holds the
        devices meanwhile), took the window with it, on some PCs for half a minute: now the
        start waits START_WAIT_S for them at most, and open_late sees to the rest. The same
        when the list wasn't there yet to pick from: the sounds went into no cable at all,
        on a first start there was no mic and no headphones, and nothing looked again."""
        t0 = time.monotonic()
        asked = eng.unanswered()
        self._pick_devices()
        e, plan = self.mw.engine, self._device_plan()
        unlisted = eng.unanswered() != asked
        opened, got = threading.Event(), []

        def work():
            return self._open_devices(plan)   # (and the list is kept: open_late picks from it)

        def done(ends):   # (on the device thread)
            got.extend(ends or [])
            e.devices.release()
            opened.set()
        if e.devices.claim():
            e.devices.run(work, done, "open")
            self._late = not opened.wait(START_WAIT_S)
        else:
            self._late = True
        if self._late:
            log.warning("the sound devices are slow to open: the window doesn't wait for them")
        else:
            self._devices_opened(got)
            self._late = unlisted
        self.start_s = time.monotonic() - t0   # (the start's devices_s, usage.ready)

    def open_late(self):
        """The window is built: once the device thread is done with what _init_devices gave
        it, pick again (the list may not have been there) and open only what's missing."""
        if not self._late:
            return
        self._late = False

        def plan():
            self._pick_devices()
            devices = self._device_plan()
            return lambda: self._open_devices(devices, changed_only=True)
        self._device_job(plan, lambda ends: self._devices_opened(ends or []))

    def _reopen_devices(self):
        """_init_devices for a click (the setup guide closing): the boxes now, the
        streams on the device thread (_device_job), so the window never waits on them.
        Only what changed: closing a guide with no device changed cut the sound."""
        self._pick_devices()

        def plan():   # the config as it is when its turn comes
            devices = self._device_plan()
            return lambda: self._open_devices(devices, changed_only=True)
        self._device_job(plan, lambda ends: self._devices_opened(ends or []))

    def _pick_devices(self):
        """_init_devices' quick part (UI thread): the devices to use, from the lists."""
        mw = self.mw
        outs = [d["name"] for d in eng.list_devices("output")]
        # a virtual cable as the *mic* would record our own output and feed it back
        # into itself (a loud feedback screech), so cables never appear here
        ins = [d["name"] for d in eng.list_devices("input") if not is_virtual_cable(d["name"])]
        c = mw.cfg
        if c.mic_device and is_virtual_cable(c.mic_device):
            c.mic_device = None   # was set to the cable: fall back to the real mic
        if c.route == "device" and c.main_device and not is_virtual_cable(c.main_device):
            # picked when the route's box still offered real outputs: nobody in a call
            # hears those. Into the mic, and the device keeps getting its copy
            if c.main_device != c.mon_device and c.main_device not in c.also_send:
                c.also_send = [*c.also_send, c.main_device]
            log.info("send to others through: %s moved to Also play on", c.main_device)
            c.route = "mic"
        if _is_cable(c.mon_device):
            c.mon_device = None   # the same for the headphones: worked out again below
        # only the cable route picks the cable for you: another device stays the one
        # picked by hand, even while it's unplugged (it's retried until it's back)
        if c.route == "cable" and (not c.main_device
                                   or eng.find_device("output", c.main_device) is None):
            c.main_device = next(iter(cables()), None) or c.main_device
        if c.mon_follows_default:   # Windows' default now, not when PortAudio started
            if mw._default_out and len(eng.twins(mw._default_out)) > 1:
                # (asked before the devices were listed: which of the two wasn't known yet)
                mw._default_out = appaudio.default_output_name() or mw._default_out
            c.mon_device = self._default_output() or c.mon_device
        if not c.mon_device:
            dflt = eng.default_device_name("output")
            c.mon_device = dflt if dflt and not is_virtual_cable(dflt) else \
                next((n for n in outs if not is_virtual_cable(n)), None)
        if not c.mic_device:
            dflt = eng.default_device_name("input")
            c.mic_device = dflt if dflt and not is_virtual_cable(dflt) else \
                next(iter(ins), None)
        mw.routectl._fill_combo(mw.cb_main, outs, c.main_device)
        mw.routectl._fill_combo(mw.cb_mon, _listen_outputs(outs), c.mon_device)
        mw.routectl._fill_combo(mw.cb_mic, ins, c.mic_device)
        mw.routectl._show_route()

        e = mw.engine
        e.sound_vol, e.mic_vol, e.mon_vol = c.sound_vol, c.mic_vol, c.mon_vol
        e.mic_enabled, e.monitor_sounds = c.mic_enabled, c.monitor_sounds
        e.obs_vol, e.obs_voice = c.obs_vol, c.obs_voice

    def _device_plan(self) -> dict:
        """What _open_devices opens, worked out on the UI thread (it reads the config)."""
        mw = self.mw
        c = mw.cfg
        main = mw.routectl._main_name()
        return {"mic": c.mic_device, "main": main, "mon": c.mon_device,
                "obs": mw.routectl._obs_name(c.obs_device),
                "copies": mw.routectl._copy_names(), "vm": eng.virtual_mic_for(main)}

    def _open_devices(self, plan: dict, changed_only: bool = False) -> list:
        """_init_devices' slow part (any thread; the app's recoveries run it on the
        device thread): open the streams and ask Windows for the cable's format.
        Returns the ends of the cable in use (cableformat.CableEnd). `changed_only`:
        streams already open on the right device stay open."""
        mw = self.mw
        e = mw.engine
        with eng.DEVICES:
            if getattr(mw, "_shut_down", False):   # quit meanwhile (not set yet while starting)
                return []
            try:   # read and kept, so nobody needs DEVICES to look a device up below
                eng.list_devices("output")
            except Exception:  # noqa: BLE001 - each device below says it can't open
                log.debug("the device list couldn't be read", exc_info=True)

        def stale(key: str, stream) -> bool:
            return not changed_only or stream is None or e.names[key] != plan[key]
        # the mic first: it's PortAudio's, opened holding DEVICES. The outputs are the native
        # engine's and need nothing of it, so they play while it, or one of them, is stuck
        steps: list[tuple] = []
        if stale("mic", e.mic_stream):
            steps.append(("mic", lambda: e.set_mic_device(plan["mic"])))
        if stale("main", e.main_stream):
            steps.append(("main", lambda: e.set_main_device(plan["main"])))
        if stale("mon", e.mon_stream):
            steps.append(("mon", lambda: e.set_mon_device(plan["mon"])))
        if stale("obs", e.obs_stream):
            steps.append(("obs", lambda: e.set_obs_device(plan["obs"])))
        steps.append((None, lambda: e.set_copy_devices(plan["copies"])))
        e.open_each(steps)
        return mw.micctl._cable_ends(plan["main"], plan["vm"])

    def _devices_opened(self, ends: list):
        """_init_devices' last part (UI thread): what the cable check found, the status."""
        mw = self.mw
        mw.micctl._set_cable_bad(ends)
        mw.statusctl._update_status()
        if "--restart-after" in sys.argv:   # started again by the app (Settings > Reset)
            self._say_back_on_mic()

    def _default_output(self) -> str | None:
        """Windows' default output as the device lists name it (None: unknown, or the
        cable, which is never the headphones)."""
        mw = self.mw
        idx = eng.find_device("output", mw._default_out)
        name = eng.list_name(idx) if idx is not None else None
        return None if name is None or is_virtual_cable(name) else name

    def _recover_devices(self):
        """A device the app uses won't open, but Windows lists it: PortAudio's device
        list is out of date (it was plugged in after the last scan, or its format was
        changed in Windows' sound settings), and the engine's retries can't fix that.
        Re-scan, waiting longer each time it doesn't help (RECOVER_WAIT_S)."""
        mw = self.mw
        e = mw.engine
        failing: list[tuple[str, str]] = [
            (k, name) for k in ("main", "mon", "mic", "obs")
            if (name := e.names.get(k)) and getattr(e, f"{k}_stream") is None
            and k in e.errors_snapshot()
            # (another app has it to itself: a re-scan can't help, and it cuts every
            # other device's sound. The engine's own retries get it once it's free)
            and e.whys.get(k) != openwhy.IN_USE]
        if not failing:
            self._recover_n = self._gone_n = 0
            return
        if time.monotonic() < self._recover_at or not e.devices.claim():
            return   # waiting, or the device thread is busy: the next check looks again

        def ask():   # Windows' device lists (COM): on the device thread
            listed: dict[str, set[str] | None] = {}
            for key, name in failing:
                kind = "input" if key == "mic" else "output"
                if kind not in listed:
                    listed[kind] = appaudio.endpoint_names(kind)
                if _listed(name, listed[kind] or ()):
                    if kind == "output" and eng.is_told_apart(name) \
                            and eng.unplugged_twin(name, appaudio.endpoints(kind) or []):
                        continue   # (the other one of its name: a re-scan finds nothing new)
                    return key, name, ""
            # gone (switched off in Windows' sound settings), but another playback end
            # of the same cable is there (VB-Cable's "CABLE Input" next to "CABLE In
            # 16ch": one cable, one mic end): a re-scan drops the dead one from
            # PortAudio's list, and _pick_devices takes the other, as at start-up
            for key, name in failing:
                if key != "main":
                    continue
                twin = next((n for n in listed.get("output") or ()
                             if eng.same_cable(n, name) and not _listed(name, (n,))), None)
                if twin:
                    return key, name, twin
            return None

        self._off_ui(ask, self._recover_found)

    def _recover_found(self, found: tuple[str, str, str] | None):
        """_recover_devices' answer from Windows (UI thread, holding the device thread):
        (key, its device, "") when Windows lists that device, (key, its device, the same
        cable's other end) when only that one is there, None when neither is."""
        mw = self.mw
        now = time.monotonic()
        if found is None:
            # really gone (unplugged): the engine's retries pick it up again. Asking
            # Windows for its device list every check while it stays unplugged is
            # wasted work, so after a few checks look less often
            self._gone_n += 1
            if self._gone_n >= GONE_CHECKS:
                self._recover_at = now + GONE_WAIT_S
            mw.engine.devices.release()
            return
        key, name, twin = found
        self._gone_n = 0
        self._recover_at = now + RECOVER_WAIT_S[min(self._recover_n, len(RECOVER_WAIT_S) - 1)]
        self._recover_n += 1
        if twin:
            log.info("%s device %r is gone, the same cable's %r is there: re-scanning",
                     key, name, twin)
        else:
            # (the first re-scan is the cure; needed again, something is wrong with it)
            again = self._recover_n == 2 and mw.engine._fault_level() >= logging.WARNING
            log.log(logging.WARNING if again else logging.INFO,
                    "%s device %r is listed by Windows but won't open: re-scanning",
                    key, name, extra=openwhy.extra(key, openwhy.LISTED))
        self._refresh_off_ui()

    def _inputs_tick(self):
        """The timer's look for a recording device plugged in or enabled in Windows since
        the last scan (a USB mic, Stereo Mix): PortAudio's list doesn't have it, so the
        Your mic box didn't either until Re-scan was clicked. The same for one switched
        off or unplugged, which stayed in the box. Costs nothing while nothing
        changes: Windows signals a write to its device list (appaudio.EndpointWatch).
        Then, once the writes have settled, Windows' list is asked on the device thread,
        and a re-scan picks up a device PortAudio doesn't list yet, or drops one Windows
        no longer has."""
        mw = self.mw
        if self._inputs_watch is None:
            self._inputs_watch = appaudio.EndpointWatch("input")
        now = time.monotonic()
        if self._inputs_watch.changed():
            self._inputs_due = now + INPUTS_SETTLE_S
            self._cable_mic_stale = True   # (one switched off or on: _cable_mic_tick)
        if not self._inputs_due or now < self._inputs_due:
            return
        if not mw.engine.devices.claim():
            return   # the device thread is busy: the next tick looks again
        self._inputs_due = 0.0
        self._off_ui(lambda: appaudio.endpoint_names("input"), self._inputs_found)

    def _inputs_found(self, have: set[str] | None):
        """_inputs_tick's answer from Windows (UI thread, holding the device thread)."""
        mw = self.mw
        if have is None:
            mw.engine.devices.release()
            return
        self._inputs_tried &= have   # unplugged since: plugging it in again re-scans
        listed = [d["name"] for d in eng.list_devices("input")]
        self._inputs_dropped &= set(listed)   # gone from PortAudio's list: done with it
        new = {n for n in have if n not in self._inputs_tried
               and not any(_in_windows(p, (n,)) for p in listed)}
        # switched off or unplugged in Windows, still in the Your mic box (the cables'
        # mic ends aren't in it: cable_mic_off says when one is off)
        gone = {n for n in listed if n not in self._inputs_dropped
                and not is_virtual_cable(n) and not _in_windows(n, have)}
        if not new and not gone:   # only its settings changed: the list is right
            mw.engine.devices.release()
            return
        # once per device: one PortAudio can't list (or won't drop) never re-scans
        # again and again
        self._inputs_tried |= new
        self._inputs_dropped |= gone
        if new:
            log.info("recording device %s added in Windows: re-scanning", sorted(new))
        if gone:
            log.info("recording device %s removed in Windows: re-scanning", sorted(gone))
        self._refresh_off_ui(quiet=True)

    def _default_tick(self):
        """The timer's look at Windows' default output (a COM call): only while the
        headphones follow it or the sounds go into VB-Cable (_fix_cable_default), as
        nothing else uses the answer (picking a device by hand looks again), and every
        few seconds rather than constantly while the window is in the tray or minimised.
        Asked on a thread (it took ~5 ms of the UI thread every 1.5 s); the answer comes
        back through default_found."""
        mw = self.mw
        if not (mw.cfg.mon_follows_default or self._watch_cable()) or self._default_asking:
            return
        now = time.monotonic()
        if not mw._ui_live and now - self._default_at < DEFAULT_POLL_IDLE_S:
            return
        self._default_at = now
        self._default_asking = True
        self._default_poll.run(self._ask_default)

    def cable_mic_off(self, dev: str | None) -> str | None:
        """The mic end of the cable `dev` (the one picked in Discord) while Windows has it
        switched off, as the last _cable_mic_tick found; None when it's on or not known."""
        found = self._cable_mic
        return found[1] if found is not None and dev and found[0] == dev else None

    def _cable_mic_tick(self):
        """On the default output's timer: sending into a virtual cable, is its mic end
        switched off in Windows? Then the call hears nothing while the sounds go in fine,
        and nothing else notices (the engine's list is read once, and the cable's playing
        end keeps working). Asked once for each cable picked, then again only when
        Windows' recording devices change (_inputs_tick's watch says so: nothing is asked
        while nothing changes), on the default output's thread; a change redraws the
        status."""
        mw = self.mw
        dev = mw.routectl._main_name() if mw.cfg.route == "cable" else None
        if not dev or not eng.is_virtual(dev):
            if self._cable_mic is not None:
                self._cable_mic = None
                mw.statusctl._update_status()
            return
        known = self._cable_mic is not None and self._cable_mic[0] == dev
        if self._cable_mic_asking or (known and not self._cable_mic_stale):
            return
        self._cable_mic_stale = False
        self._cable_mic_asking = True

        def ask():
            try:
                off = directmic.cable_mic_off(dev)
            except Exception:  # noqa: BLE001 - only a hint: never let the poll's thread die
                log.debug("asking Windows about the cable's mic end failed", exc_info=True)
                off = None
            busy.emit(mw.device_step, lambda: self._cable_mic_found(dev, off))
        self._default_poll.run(ask)

    def _cable_mic_found(self, dev: str, off: str | None):
        """_cable_mic_tick's answer (UI thread)."""
        mw = self.mw
        self._cable_mic_asking = False
        was = self.cable_mic_off(dev)
        self._cable_mic = (dev, off)
        if off != was:
            if off:
                log.info("the cable's mic end %r is switched off in Windows", off)
            mw.statusctl._update_status()

    def _ask_default(self):
        mw = self.mw
        try:
            name = appaudio.default_output_name()
        except Exception:  # noqa: BLE001 - never let the poll's thread die loudly
            log.debug("asking for Windows' default output failed", exc_info=True)
            name = None
        busy.emit(mw.default_found, name)

    def _on_default_found(self, name):
        mw = self.mw
        self._default_asking = False
        if self._fix_cable_default(name):
            return
        if mw.cfg.mon_follows_default:   # not picked by hand meanwhile
            self._follow_default_output(name)

    def _watch_cable(self) -> bool:
        """The sounds go into VB-Cable and nobody said Windows may play into it too."""
        c = self.mw.cfg
        return (not c.cable_default_ok and not self._cable_gave_up
                and cableformat.is_cable_input(c.main_device))

    def _fix_cable_default(self, now: str | None) -> bool:
        """Windows made VB-Cable's "CABLE Input" its default output (it does that by
        itself: installing the cable, a headset unplugged). Then everything the PC plays
        goes into the cable mic, so the whole call hears it, and closing the app doesn't
        stop it. Windows goes back on the output it had before (else the headphones, else
        any other real one: the first two are often the headset just unplugged), unless
        "Keep the cable" was picked. None there: tried again on every poll until one is.
        True when it's being handled."""
        mw = self.mw
        c = mw.cfg
        if self._cable_fixing or not self._watch_cable() or not cableformat.is_cable_input(now):
            return False
        wanted = [n for n in (mw._default_out, c.mon_device)
                  if n and not is_virtual_cable(n)]
        if not wanted:
            return False
        assert now is not None
        self._cable_fixing = True
        if not self._cable_waiting:
            log.info("Windows' default output is the cable %r: back to %r", now, wanted[0])

        def work():   # COM, on the default-output thread
            back = cableformat.leave_cable(wanted)
            busy.emit(mw.device_step, lambda: self._cable_default_fixed(now, back))
        self._default_poll.run(work)
        return True

    def _cable_default_fixed(self, cable: str, back: str | None):
        """`back`: cableformat.leave_cable's answer."""
        mw = self.mw
        self._cable_fixing = False
        waited, self._cable_waiting = self._cable_waiting, back == ""
        if not back:
            if back is None:
                self._cable_gave_up = True
            if waited:   # (said already)
                return
            log.info("no real output to go back to")
            mw.toast(_("Windows plays your PC's sound into the virtual cable, so everyone in "
                       "your call hears it. Set your output back to your headphones in "
                       "Windows' sound settings."), "warn", ms=15000)
            return

        def keep():
            mw.cfg.cable_default_ok = True
            mw._save_now()
            self._default_poll.run(lambda: cableformat.set_default_output(cable))
        mw.toast(_("Windows had switched your PC's sound to the virtual cable, so everyone "
                   "in your call heard it. It's back on {name} now.",
                   name=html.escape(back)), "ok", ms=12000,
                 action=(_("Keep the cable"), keep))

    def _follow_default_output(self, *found: str | None):
        """Windows' default output changed (headphones → speakers): the headphones
        output moves with it, unless another device was picked for it by hand.
        `found`: its name, already asked (on a thread); asked now if not given."""
        mw = self.mw
        now = found[0] if found else appaudio.default_output_name()
        if not now or now == mw._default_out:
            return
        was, mw._default_out = mw._default_out, now
        c = mw.cfg
        if not c.mon_follows_default:
            return
        name = self._default_output()
        if name is None and not is_virtual_cable(now):
            # plugged in since the app started: not listed yet. Re-scanned on the device
            # thread; if it's busy, the next poll sees the change again
            if not mw.engine.devices.claim():
                mw._default_out = was
                return
            self._refresh_off_ui(lambda _msg: self._use_default_output(self._default_output()),
                                 quiet=True)
            return
        self._use_default_output(name)
        self._drop_if_gone(was)

    def _drop_if_gone(self, was: str | None):
        """Windows' default moved off `was`. If it was pulled out (a headset unplugged),
        PortAudio's list, from the last scan, still has it, so the device boxes offered
        a device that's gone. Windows is asked on the device thread; a re-scan drops it."""
        if not was or eng.find_device("output", was) is None:
            return

        def start():
            def gone():
                have = appaudio.endpoint_names("output")
                return have is not None and not _listed(was, have)

            def checked(stale):
                if stale:
                    log.info("output %r was pulled out: re-scanning", was)
                    self._refresh_off_ui(quiet=True)
                else:
                    self.mw.engine.devices.release()
            self._off_ui(gone, checked)
        self._when_devices_free(start)

    def _use_default_output(self, name: str | None):
        """The headphones move to Windows' default output, `name` (as listed)."""
        mw = self.mw
        c = mw.cfg
        if name is None or name == c.mon_device or not c.mon_follows_default:
            return
        log.info("Windows' default output changed: headphones %r -> %r", c.mon_device, name)
        c.mon_device = name
        mw.routectl._fill_combo(mw.cb_mon,
                                _listen_outputs(d["name"] for d in eng.list_devices("output")),
                                name)
        mw._save_now()
        e = mw.engine

        def plan():   # the streams are opened on the device thread (_device_job)
            mon, send = c.mon_device, mw.routectl._send_plan()   # where it ended up by then

            return lambda: mw.routectl._open_send(send, ("mon", lambda: e.set_mon_device(mon)))

        def opened(ends):
            if ends is not None:
                mw.micctl._set_cable_bad(ends)
            mw.statusctl._update_status()
            mw.toast(_("You hear your sounds on {name} now: it's Windows' default output.",
                         name=html.escape(name)), "ok")
        self._device_job(plan, opened)
