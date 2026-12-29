"""Where the main window's sounds go: the device pickers, the route (straight into the mic, a
cable, or only your headphones), the extra places sounds are sent (another output, OBS's
device, the kind of send), and what the mic button and mute do on each route.

MainWindow makes one ``RouteControl`` (``MainWindow.routectl``); everything here runs on the
UI thread."""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QCheckBox, QComboBox, QGraphicsOpacityEffect
from shiboken6 import isValid as qt_valid

from engine.capture import appaudio
from engine.mic import directmic
from soundboard.core.reports import usage
from soundboard.sounds import library
from engine.playback import engine as eng
from engine.playback.engine import is_virtual as is_virtual_cable
from soundboard.features.routing.devicecontrol import cables
from soundboard.i18n import _
from soundboard.ui.kit import busy, worker
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.window.controller import Controller
from soundboard.ui.kit.dialogs.crashdialog import free_dialog

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

ROUTE_DEVICE = "device:"
MIC_FAILED = "mic-attach-failed"   # the toast key of "Couldn't put Onion Board on your mic"


def in_voicemeeter(name: str | None) -> bool:
    """`name` is one of Voicemeeter's inputs."""
    return "voicemeeter" in (name or "").lower()


class RouteControl(Controller):
    """The route and send outputs of one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.finding_mic = False   # use_mic: asking which mic Onion Board is on already
        self._find_id = 0          # ...that ask's number: an answer to an older one is dropped

    def _fill_combo(self, cb, names, current):
        cb.blockSignals(True)
        cb.clear()
        if cb is self.mw.cb_mic:
            # no "(none)" to get stuck on: no mic picked, it asks for one (and a saved mic
            # that isn't plugged in shows its name, greyed: the card says what's up)
            cb.setPlaceholderText(current or _("Pick your mic"))
            # Qt keeps the size it measured before this text ("Pick your m"), and with no
            # mics no item makes it measure again: changing the policy does
            policy = cb.sizeAdjustPolicy()
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)
            cb.setSizeAdjustPolicy(policy)
        else:
            cb.addItem(_("(none)"), None)
        for n in names:
            cb.addItem(n, n)
        i = cb.findData(current) if current else 0
        cb.setCurrentIndex(-1 if cb is self.mw.cb_mic and not (current and i >= 0)
                           else max(i, 0))
        cb.view().setMinimumWidth(cb.view().sizeHintForColumn(0) + 32)   # whole names
        cb.blockSignals(False)

    def on_device(self, cb, attr):
        """A Devices box was picked. A new My mic on the mic route never sets the mic
        effect up by itself: the card says the sounds aren't in that mic yet, with its
        button (the click is theirs). While a set-up runs, where the sounds go and the
        mic stay as they are (lock_while_setting_up); a pick that gets here anyway goes
        back."""
        mw = self.mw
        name = cb.currentData()
        if mw._attaching and attr in ("route", "mic_device"):
            i = cb.findData(mw.cfg.mic_device) if attr == "mic_device" else -1
            if i >= 0:
                cb.blockSignals(True)
                cb.setCurrentIndex(i)
                cb.blockSignals(False)
            self._show_route()
            return
        if attr == "route":
            if name and name.startswith(ROUTE_DEVICE):   # a device by name
                dev = name[len(ROUTE_DEVICE):] or None
                self.set_route("cable" if dev is None or is_virtual_cable(dev) else "device",
                               dev)
            else:
                self.set_route(name)
            return
        setattr(mw.cfg, attr, name)
        if attr != "mic_device":
            eng.remember_output(name)
        if attr == "mic_device" and time.monotonic() < mw._settle_until \
                and not directmic.works(directmic.status(name)):
            # still waiting for Windows to load it on the mic before: that wait (its
            # "Starting…" and its "done") was about that mic, not this one
            mw._settle_until, mw._done_toast = 0.0, None
            mw.setup_show.cancel()   # (not a failure: never his sad ending)
        if attr == "mon_device":
            # picking Windows' default keeps following it; anything else stays put
            if not mw.cfg.mon_follows_default:   # not looked at while not following
                mw._default_out = appaudio.default_output_name() or mw._default_out
            mw.cfg.mon_follows_default = name is not None and name == mw.devctl._default_output()
        mw._save_now()
        if attr in ("mon_device", "mic_device"):
            # the headphones aren't offered as where sounds go; the mic comes first
            self._show_route()
        e = mw.engine

        def plan():   # the streams are opened on the device thread (_device_job)
            send = self._send_plan(force_main=attr == "main_device")

            mine = {"mon_device": ("mon", lambda: e.set_mon_device(name)),
                    "mic_device": ("mic", lambda: e.set_mic_device(name))}.get(attr)
            return lambda: self._open_send(send, mine)

        def opened(ends):
            if ends is not None:
                mw.micctl._set_cable_bad(ends)
            mw.statusctl._update_status()
            self._prepare_all()
        mw.devctl._device_job(plan, opened)

    def set_route(self, route: str, device: str | None = None, attached: bool = False,
                  unset: bool = False, then=None):
        """Setup -> Your mic -> How your sounds get in: your mic, the virtual cable, another
        device (Voicemeeter, a mixer, a device OBS captures) or nobody (only you, and the
        stream output). `device`: send into that one too (Send to and the setup guide
        pick both at once). Otherwise the picked device is kept, so switching back
        restores it; the cable is always a real one, never a saved Voicemeeter input
        (_spare_cable_out). The streams open on the device thread, so what's sent into follows
        a moment later (then() runs once it has). `unset` (the My mic switch): on the mic
        even while the mic effect isn't on it; the card says so and offers the set-up,
        and the cable carries the sounds meanwhile (_main_name)."""
        mw = self.mw
        c = mw.cfg
        if route not in library.ROUTES or (route == c.route and device is None
                                           and not self._cable_is_voicemeeter()):
            self._show_route()
            return
        # an older copy of the effect ('outdated') still works: picking the mic never
        # asks for admin for it (the update stays optional). `attached`: it was just
        # put on, and Windows may still be loading it; asking again would loop prompts.
        if route == "mic" and not attached and not unset \
                and not directmic.works(directmic.status(c.mic_device)):
            self._show_route()   # not attached yet: the picker stays put until it is
            mw.micctl.attach_mic()
            return
        cable = self._spare_cable_out()   # (it looks at the route it was on)
        log.info("send to others through: %s -> %s (%s)", c.route, route,
                 device or c.main_device)
        c.route = route
        mw.micctl._declined = False   # (a No said under the old route is over now)
        if device is not None:
            c.main_device = device
            eng.remember_output(device)
        elif route == "cable":
            # a saved cable that's gone (VB-Cable removed, Voicemeeter still there) reads
            # as a cable by its name, but sending into it is "device not found". No cable
            # at all: none is picked, and the card offers to install it
            c.main_device = cable or (None if eng.virtual_outputs() or in_voicemeeter(c.main_device)
                                      else c.main_device)
        self._fill_combo(mw.cb_main, [d["name"] for d in eng.list_devices("output")],
                         c.main_device)
        self._show_route()
        mw._save_now()

        def opened():
            self._prepare_all()
            if then is not None:
                then()
        self._apply_send_outputs(force_main=True, then=opened)

    def _show_switch(self):
        """Your mic's switch says the route. On its way to the mic (asking which mic, or
        setting it up) it says Driver already, and goes back when that doesn't happen (no
        mic, a No, a failure). Other device only shows while it's the route."""
        mw = self.mw
        route = mw.cfg.route
        to_mic = route == "mic" or mw._attaching or self.finding_mic
        mw.seg_device.setVisible(route == "device" and not to_mic)
        (mw.seg_mic if to_mic else mw.seg_off if route == "off"
         else mw.seg_device if route == "device" else mw.seg_cable).setChecked(True)
        self.lock_while_setting_up()

    def lock_while_setting_up(self):
        """While the mic effect is being set up (Windows' prompt, its audio restart),
        nothing that changes where it goes or starts another set-up takes a click: the
        switch, the mic box and Send to (Settings' copies too). Greyed and click-proof
        (busy.set_busy), never disabled: that moved the keyboard focus elsewhere."""
        mw = self.mw
        on = bool(mw._attaching)
        boxes = [mw.cb_mic, mw.cb_route]
        for w in (mw.seg_mic, mw.seg_cable, mw.seg_off, mw.seg_device, *boxes):
            busy.set_busy(w, on)
        # its unpicked buttons are grey already: the whole switch fades, so it reads locked
        sw = mw.seg_mic.parentWidget()
        if sw is not None and on != isinstance(sw.graphicsEffect(), QGraphicsOpacityEffect):
            if on:
                fade = QGraphicsOpacityEffect(sw)
                fade.setOpacity(0.45)
                sw.setGraphicsEffect(fade)
            else:
                sw.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]  (None: no effect)
        setctl = getattr(mw, "setctl", None)
        if setctl is not None and setctl.settings_open():
            for cb, src in getattr(setctl._settings_dlg, "dev_combos", ()):
                if src in boxes:
                    busy.set_busy(cb, on)

    def _show_route(self):
        """The Setup tab follows the route: the switch says it, and on the cable or a
        device Send to lists where they can go, when there's more than one place: the
        virtual cables by the end Discord picks, and the device picked by hand."""
        mw = self.mw
        c, cb = mw.cfg, mw.cb_route
        route = c.route
        on_mic = route == "mic" or mw._attaching or self.finding_mic
        self._show_switch()
        cb.blockSignals(True)
        cb.clear()
        names = [d["name"] for d in eng.list_devices("output")]
        ins = [d["name"] for d in eng.list_devices("input")]
        target = c.main_device if route in ("cable", "device") else None
        # only what others can hear you through: a virtual cable, one entry each ("CABLE
        # Input" and "CABLE In 16ch" are the same cable). Speakers and screens aren't
        # (Also play on copies sounds there).
        gone = getattr(mw, "_cable_gone", False)   # (Windows lists it till a restart)
        shown = [target] if target and not on_mic and not gone else []
        for n in [] if gone else names:
            if n not in shown and n != c.mon_device and is_virtual_cable(n) \
                    and not any(eng.same_cable(n, s) for s in shown):
                shown.append(n)
        shown.sort(key=lambda n: names.index(n) if n in names else len(names))
        for n in shown:
            cb.addItem(eng.virtual_mic_for(n, ins) or n, ROUTE_DEVICE + n)
        # (nothing picked: only Voicemeeter's inputs there, and none of them is used)
        cb.setCurrentIndex(cb.findData(ROUTE_DEVICE + target) if target else -1)
        cb.view().setMinimumWidth(cb.view().sizeHintForColumn(0) + 32)   # whole names
        cb.blockSignals(False)
        # (none picked: one is enough to show it, or nobody could pick it)
        mw.route_pick.setVisible(route in ("cable", "device") and not on_mic
                                 and cb.count() > (1 if target else 0))
        for v in list(getattr(mw, "also_views", ())):   # (not built yet at start)
            v.rebuild()
        # Settings' copy of the boxes and its Mic effect card follow at once, not on
        # their next look (the switch is on that page too). Only while it's open: a
        # closed one is built again for the new route when it opens (_settings_print),
        # and a hidden page that changed size moved the rest of the window
        setctl = getattr(mw, "setctl", None)
        if setctl is not None and setctl.settings_open():
            from soundboard.features.setup.devices.audiorecovery import RecoveryCard
            dlg = setctl._settings_dlg
            if getattr(dlg, "dev_combos", None):
                dlg.audio._sync_devices()
            if qt_valid(dlg):
                for card in dlg.findChildren(RecoveryCard):
                    if qt_valid(card):
                        card._rebuild()
    def use_mic(self):
        """The Your mic card's Driver switch: sounds go into the mic, always (it never
        bounces back to the cable), and never with Windows' admin prompt. A mic Onion
        Board is on already is used as it is (the picker moves to it too); otherwise it's
        the picked mic, or Windows' default one, and the card says the sounds aren't in
        it yet, with its button to set it up. Which mic it's on is read from the registry
        on a thread (_mic_found); the switch says Driver meanwhile."""
        mw = self.mw
        if mw.cfg.route == "mic" or mw._attaching or self.finding_mic:
            self._show_route()
            mw.statusctl._update_flow()
            return
        self.finding_mic = True
        self._find_id += 1
        self._show_route()
        mw.statusctl._update_flow()
        ins = [n for n in (mw.cb_mic.itemData(i) for i in range(mw.cb_mic.count())) if n]
        worker.run(self._mic_with_effect, mw.mic_found, "mic-find", error=(self._find_id, None),
                   owner=mw, args=(self._find_id, ins, mw.cfg.mic_device))

    def use_cable(self):
        """The Your mic card's Virtual cable switch. A Driver click still being looked
        up (use_mic) is dropped. Not installed: the card says so and has its Install
        button; the switch itself never starts an install. Lit already, but sending into
        Voicemeeter: a click goes to the real cable (_cable_is_voicemeeter)."""
        mw = self.mw
        if self.mw._attaching:   # (locked while it's set up: lock_while_setting_up)
            self._show_route()
            return
        self.finding_mic = False
        self._find_id += 1
        if mw.cfg.route == "cable" and not self._cable_is_voicemeeter():
            self._show_route()
            mw.statusctl._update_flow()
        elif mw._cable_gone or self._spare_cable_out():
            mw.micctl.use_cable_instead()
        else:
            self.set_route("cable")

    def mic_names(self) -> list[str]:
        """The mics in the Your mic box."""
        cb = self.mw.cb_mic
        return [n for n in (cb.itemData(i) for i in range(cb.count())) if n]

    def use_real_mic(self, name: str):
        """Pick the mic called `name` (the one picked is another app's, which Onion Board
        doesn't work in) and put the sounds into it."""
        mw = self.mw
        i = mw.cb_mic.findData(name)
        if i < 0:   # unplugged while the box was open
            mw.micctl._pick_mic()
            return
        mw.cb_mic.setCurrentIndex(i)
        self.on_device(mw.cb_mic, "mic_device")
        if directmic.works(directmic.status(name)):   # on it already: no prompt
            self.set_route("mic", attached=True)
        else:
            mw.micctl.attach_mic()

    def use_nobody(self):
        """The Your mic card's Nobody switch: only you hear your sounds. A Driver click
        still being looked up (use_mic) is dropped."""
        if self.mw._attaching:   # (locked while it's set up: lock_while_setting_up)
            self._show_route()
            return
        self.finding_mic = False
        self._find_id += 1
        self.set_route("off")

    @staticmethod
    def _mic_with_effect(find_id: int, ins: list[str],
                         picked: str | None) -> tuple[int, str | None]:
        """(a thread) The mic in `ins` Onion Board is on and working: `picked` if it's
        one, else the first. None when it isn't on any of them."""
        on = [m["pa"] for m in directmic.mics(ins)
              if m["active"] and m["pa"] and directmic.works(m["state"])]
        return find_id, picked if picked in on else next(iter(on), None)

    def _mic_found(self, find_id: int, name: str | None):
        mw = self.mw
        if find_id != self._find_id:   # Virtual cable clicked (or asked again) meanwhile
            return
        self.finding_mic = False
        c = mw.cfg
        if c.route == "mic" or mw._attaching:   # (got there another way meanwhile)
            self._show_route()
            mw.statusctl._update_status()
            return
        ins = [n for n in (mw.cb_mic.itemData(i) for i in range(mw.cb_mic.count())) if n]
        dflt = eng.default_device_name("input")
        mic = name or (c.mic_device if c.mic_device in ins else None) \
            or (dflt if dflt in ins else next(iter(ins), None))
        if mic and mic != c.mic_device:
            mw.cb_mic.setCurrentIndex(mw.cb_mic.findData(mic))
            self.on_device(mw.cb_mic, "mic_device")
        # never Windows' admin prompt from the switch: not on the mic yet, the card says
        # so and its "Put my sounds straight into my mic" button sets it up
        self.set_route("mic", unset=True)
        if name:
            log.info("sending into the mic Onion Board is on already")
            mw.unsay(MIC_FAILED)   # (an old "Couldn't put Onion Board on your mic" is over)

    def _main_name(self) -> str | None:
        """The device that gets what others hear: none when sending nowhere, and
        never the headphones (you'd hear everything twice, your own voice included)."""
        mw = self.mw
        c = mw.cfg
        if c.route == "mic":
            if directmic.works(directmic.status(c.mic_device)):
                # on the mic isn't running: while Windows doesn't run it, nothing sent into
                # it is heard, and a voice app set to the cable would hear nobody
                cable = self._spare_cable_out() if mw.micctl.effect_not_run() else None
                if cable and cable != c.mon_device and cable != c.obs_device \
                        and not eng.same_cable(cable, c.obs_device):
                    return cable
                return directmic.DEVICE
            # not on the mic yet (or Windows took it off): the cable meanwhile, so
            # a voice app set to it still hears you
            cable = self._spare_cable_out()
            return cable if cable != c.mon_device else None
        if c.route == "off" or not c.main_device or c.main_device == c.mon_device:
            return None
        if c.route == "cable" and self._cable_out() is None:
            return None   # none to send into: the card offers it (no "device not found")
        return c.main_device

    def _cable_out(self) -> str | None:
        """The virtual cable's input (what plays into it): the one picked, else the
        first one installed. None once removed (Windows lists it till a restart), and
        with only Voicemeeter there: "Use the cable" sent into its first input and said
        Connected, while nobody in a call heard it. One of its inputs picked in Send to
        still counts; one picked as Other device isn't the cable."""
        mw = self.mw
        c = mw.cfg
        if getattr(mw, "_cable_gone", False):
            return None
        present = eng.virtual_outputs()
        # the picked one only while it's plugged in: a cable saved in the settings but
        # not installed (any more) was opened anyway, and "device not found: CABLE
        # Input" stood where "not in your mic yet" should have been the only news
        if c.route != "device" and c.main_device and is_virtual_cable(c.main_device) \
                and c.main_device in present:
            return c.main_device
        return next(iter(cables()), None)

    def _cable_is_voicemeeter(self) -> bool:
        """On the cable, but it's one of Voicemeeter's inputs: picked in Send to, or saved by
        "Use the cable" itself up to 2.16.0. The settings are the same either way, so it's
        left alone until Virtual cable is clicked."""
        return self.mw.cfg.route == "cable" and in_voicemeeter(self.mw.cfg.main_device)

    def _spare_cable_out(self) -> str | None:
        """The cable that Virtual cable means, and that stands in while the mic route isn't
        on the mic: a real cable only. Voicemeeter's inputs count as virtual outputs, but
        they're the strips of someone's mixer: sounds went into the first one, unasked,
        nobody having picked it."""
        out = self._cable_out()
        if not in_voicemeeter(out):
            return out
        return next(iter(cables()), None)

    def _apply_send_outputs(self, force_main: bool = False, then=None):
        """(Re)open what others hear and the stream output for the current devices and
        route. Each is reopened only if its device changed (or `force_main`). On the
        device thread (_device_job), so the window never waits for a driver, or for
        another thread holding the devices; then the status follows and then() runs."""
        mw = self.mw

        def plan():   # worked out when its turn comes: of two quick picks the last wins
            send = self._send_plan(force_main)
            return lambda: self._open_send(send)

        def opened(ends):
            if ends is not None:
                mw.micctl._set_cable_bad(ends)
            mw.statusctl._update_status()
            if then is not None:
                then()
        mw.devctl._device_job(plan, opened)

    def _send_plan(self, force_main: bool = False) -> dict:
        """What _apply_send_outputs reopens, worked out on the UI thread (it reads the
        config): only what changed."""
        mw = self.mw
        e = mw.engine
        plan = {}
        main = self._main_name()
        if force_main or e.names["main"] != main:
            plan["main"], plan["vm"] = main, eng.virtual_mic_for(main)
        if mw.cfg.route == "mic" and main != directmic.DEVICE:
            plan["watch"] = mw.cfg.mic_device
        obs = self._obs_name(mw.cfg.obs_device)   # never the cable or headphones too
        if e.names["obs"] != obs:
            plan["obs"] = obs
        copies = self._copy_names()
        if list(e.copy_names) != copies:
            plan["copies"] = copies
        return plan

    def _open_send(self, plan: dict, first: tuple | None = None) -> list | None:
        """_apply_send_outputs' slow part (the device thread): open what `plan` says, `first`
        (a step of Engine.open_each: the device just picked) before it. Returns
        the cable's ends if what others hear was reopened (see _cable_ends), else None."""
        mw = self.mw
        e = mw.engine

        def main():
            if "main" in plan:
                e.set_main_device(plan["main"])
            if "watch" in plan:   # (after the ring's closed: closing it takes the note off)
                e.watch_mic_effect(plan["watch"])
        steps: list[tuple] = [first] if first else []
        if "main" in plan or "watch" in plan:
            steps.append(("main", main))
        if "obs" in plan:
            steps.append(("obs", lambda: e.set_obs_device(plan["obs"])))
        if "copies" in plan:   # (each copy is a step of its own there)
            steps.append((None, lambda: e.set_copy_devices(plan["copies"])))
        e.open_each(steps)
        return mw.micctl._cable_ends(plan["main"], plan["vm"]) if "main" in plan else None

    def _copy_names(self) -> list[str]:
        """Setup -> Devices -> Also play on: the devices that get a copy of what others
        hear. None while sending to nobody; never the headphones (you'd hear it twice),
        and never a device that gets it already (what others hear, the stream output, or
        another end of one of those cables)."""
        mw = self.mw
        c = mw.cfg
        if c.route == "off":
            return []
        taken = self.sending_to()
        out = []
        for n in c.also_send:
            if (isinstance(n, str) and n and n != c.mon_device and n not in out
                    and not any(n == t or eng.same_cable(n, t) for t in taken)):
                out.append(n)
        return out

    def sending_to(self) -> list[str]:
        """The devices that get what others hear already: the picked one and the stream
        output ("Also play on" can't add them again)."""
        mw = self.mw
        return [t for t in (self._main_name(), self._obs_name(mw.cfg.obs_device)) if t]

    def set_also_send_at(self, i: int, name: str | None):
        """Setup -> Devices -> Also play on: row `i` sends to `name` (one past the last
        row adds one; None removes that row)."""
        mw = self.mw
        c = mw.cfg
        eng.remember_output(name)
        lst = list(c.also_send)
        if name is None:
            if i < len(lst):
                del lst[i]
        elif i < len(lst):
            lst[i] = name
        else:
            lst.append(name)
        c.also_send = list(dict.fromkeys(lst))
        log.info("also send to: %s", c.also_send)
        self._apply_send_outputs()
        self._show_route()
        mw._save_now()

    def _obs_name(self, name: str | None) -> str | None:
        """The stream output's device, unless it's what others hear (or another end of
        the same cable: everyone in the call would get everything twice) or the
        headphones (you'd hear it twice). Sending nowhere frees the cable for it."""
        mw = self.mw
        # (the picked cable counts while it isn't installed: it's what others hear once it is)
        main = self._main_name() or (mw.cfg.main_device if mw.cfg.route == "cable" else None)
        if name in (None, main, mw.cfg.mon_device) or eng.same_cable(name, main):
            return None
        return name

    def set_obs_device(self, name: str | None):
        """The stream output: Setup -> Devices -> Also play on -> a row set to Clean,
        for streaming. None switches it off."""
        mw = self.mw
        mw.cfg.obs_device = name
        eng.remember_output(name)
        self._show_route()            # the rows
        mw._save_now()
        e = mw.engine

        def plan():   # the streams are opened on the device thread (_device_job)
            obs = self._obs_name(name)
            copies = self._copy_names()   # (a copy row on it may be free to open again)

            def work():
                steps: list[tuple] = [("obs", lambda: e.set_obs_device(obs))]
                if list(e.copy_names) != copies:
                    steps.append((None, lambda: e.set_copy_devices(copies)))
                e.open_each(steps)
            return work

        def opened(_):
            mw.statusctl._update_status()
            self._prepare_all()
        mw.devctl._device_job(plan, opened)

    def set_send_kind(self, name: str, stream: bool):
        """Also play on: the row on `name` gets the clean stream mix (`stream`; the
        one that had it before goes back to a copy of the call, in its place) or the
        same as the call."""
        mw = self.mw
        c = mw.cfg
        lst = list(c.also_send)
        if stream:
            if c.obs_device == name:
                return
            i = lst.index(name) if name in lst else len(lst)
            lst = [n for n in lst if n != name]
            if c.obs_device and c.route != "off":
                lst.insert(i, c.obs_device)
            c.also_send = lst
            log.info("also send to: %s, clean: %s", lst, name)
            self.set_obs_device(name)
        elif c.obs_device == name:
            c.also_send = list(dict.fromkeys([*lst, name]))
            log.info("also send to: %s, clean: none", c.also_send)
            self.set_obs_device(None)

    def _prepare_all(self):
        mw = self.mw
        items = list(mw.audio.items())
        worker.run(lambda: [mw.engine.prepare(s, d) for s, d in items], name="prepare")

    def on_mic_toggle(self, b):
        """Send my mic to others, or sounds only. The mic itself stays open either
        way (the meter, the tests and live voice-to-speech still hear it); this only
        decides whether it's mixed into what others get."""
        mw = self.mw
        mw.set_option("mic_enabled", b)
        mw._sync_mini_mic()
        mw.statusctl._update_status()

    def _mute_does_nothing(self) -> bool:
        """Sending into the mic, but the mic effect isn't on it: voice apps take the real
        mic as it is, so unticking "Others hear it" can't keep your voice from them."""
        mw = self.mw
        return (mw.cfg.route == "mic"
                and not directmic.works(directmic.status(mw.cfg.mic_device))
                and not directmic.wrong_processor())   # (no one click sets it up there)

    def _warn_mute_does_nothing(self, on: bool):
        """Unticked by a click while that's so: say it, and offer the one-click set-up.
        Not on the hotkey: no pop-up mid-game."""
        mw = self.mw
        if on or mw.cfg.mute_warning_off or not self._mute_does_nothing():
            return
        box = modalframe.ModalDialog(mw, _("This won't mute you yet"), mascot="bun")
        f = box.frame
        f.add_text(_("Hey! This does nothing yet, because Onion Board isn't set up in your "
                     "mic. People still hear you."))
        f.add_text(_("One click sets it up."))
        # someone who plays on the cable on purpose met this on every untick
        again = QCheckBox(_("Don't show this again"))
        f.add_widget(again)
        setup = f.add_button(_("Set it up"), primary=True)
        setup.clicked.connect(box.accept)
        f.add_button(_("Not now")).clicked.connect(box.reject)
        box.focus_first(setup)
        usage.used("mute-warning-shown")
        modalframe._opened(box)   # (tests answer it there, as they do modalframe.confirm's)
        chosen = box.exec() == box.DialogCode.Accepted
        if again.isChecked():
            mw.set_option("mute_warning_off", True)
        free_dialog(box)
        if chosen:
            usage.used("mute-warning-setup")
            mw.micctl.attach_mic()
