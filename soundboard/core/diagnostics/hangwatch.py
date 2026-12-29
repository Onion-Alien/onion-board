"""Notes down a frozen window: when the UI thread hasn't run its timer for
HANG_S seconds ("Not Responding"), log what it's doing (its stack) once per
freeze and save it, with every other thread's stack, beside the crash reports
(applog.save_freeze, which scrubs personal paths), so a freeze
nobody can reproduce can still be fixed. With it, how busy each thread was (CPU, over
half a second: the window working itself, waiting on a busy thread, or everyone
waiting), and once the window answers again, how long it was stuck in all. Nothing is
shown or sent (usage.py counts it, with only where in our code it was).

Time is counted only while the PC is awake (awake_clock): with the app open over a
sleep, every thread stops, and on waking it looked like the window had frozen for the
whole sleep, stuck wherever it happened to be (2.0.4's "freezes" in the event loop, idle,
lasting minutes). In Modern Standby the PC counts as awake but Windows stops the app all
the same: it says so (pcsleep.py), and that's no freeze either."""
from __future__ import annotations

import dis
import logging
import queue
import sys
import threading
import time
import traceback
from collections.abc import Callable, Set
from contextlib import contextmanager
from typing import NamedTuple

from PySide6.QtCore import QCoreApplication, QObject, QTimer

from engine.playback.clock import awake_clock
from soundboard.core.diagnostics import nativewhere, pcsleep

log = logging.getLogger(__name__)

HANG_S = 5.0
VK_LBUTTON, VK_RBUTTON = 1, 2
BEAT_MS = 500
MAX_FRAMES = 40                 # innermost frames kept per thread
CPU_SAMPLE_S = 0.5              # how long each thread's CPU use is measured, once stuck
THREAD_QUERY_LIMITED_INFORMATION = 0x0800
# A modal dialog's exec() runs its own event loop, which still beats our timer: a
# freeze with exec() as the last Python frame was in native Qt or another thread.
EXECS = {"exec", "exec_"}
IN_DIALOG_NOTE = ("(it was inside a window's own event loop; the stall was in Qt "
                  "or another thread)")
# The watch's own thread was held up as long: not the window alone but the whole app
# (one thread kept Python's lock while it waited, or Windows paused the app).
ALL_HELD_NOTE = "(every thread was held up, this watch too)"
# A deep garbage sweep (uigc) ended while the window was stuck: by the time the watch
# could look, the window was often back in the event loop, so its stack named only
# app.exec(). This says it ran, and for how long: a sweep keeps Python's lock, so one that
# held the window for HANG_S held this watch too (ALL_HELD_NOTE). A short one only came
# first (often on coming back to the app), and something else held the window.
GC_SWEEP_NOTE = "(a full garbage sweep over the whole app ran meanwhile: {took:.1f} s)"
# All held up and no thread used the CPU in that time either: no Python thread was busy
# holding the rest up. Windows wasn't running the app, or was reading it back from disk.
NO_CPU_NOTE = "(the app used no CPU meanwhile)"
# ...and it wasn't Python's lock: not even Windows' own timer ran in the app (pcsleep.
# RunCheck). Another program stopped it, or its memory was being read back from disk.
PAUSED_NOTE = "(nothing in the app could run meanwhile, not only Python)"
STANDBY_NOTE = "(this PC sleeps in Modern Standby)"
AWOKE_NOTE = "(the PC had just woken from sleep, {ago:.0f} s before)"
AWOKE_S = 60.0        # this long after waking counts as "just"
NATIVE_NOTE = "Window is in: {files}\n"   # nativewhere.where, the innermost first
# ...and what it asked of Windows there. NtUserPeekMessage never waits by itself: stuck in
# it, the window waits for another program's keyboard or mouse hook, and that one hung
CALL_NOTE = "Window waits in: {call}\n"
# ...or for the screens: Windows holds every window up while it changes them, also in
# NtUserPeekMessage. Once: that one change took long; many: they kept changing
SCREENS_NOTE = "Screens changed meanwhile: {times}\n"
# Windows didn't answer a plain question about the mouse either (MouseAsk), while the
# watch itself ran: it held up everything to do with windows, the window with it
WINDOWS_HELD_NOTE = "(Windows didn't answer the watch's own question about the mouse either)"
ASK_S = 0.5            # its answer takes microseconds
SCREENS_LEAD_S = 1.0   # a change this long before the window's last sign of life counts too
NO_CPU_SHARE = 0.02   # of one core, over the time it was held up
# A thread waiting for Python's lock (the GIL) can look busy while the thread holding it
# (often the window itself, in native code) is the stuck one: it spins a full core with a
# switch interval under Windows' 1 ms wait (the app's was 0.2 ms up to 2.11), and wakes
# every app.SWITCH_S to ask for it otherwise.
# Over the CPU sample the watch sleeps LOOKS short steps and notes how late each one
# ends: past the step it waited for the lock. Python code hands the lock over every
# SWITCH_S, a native call holding it doesn't: LATE_S or more on average means the lock
# was held in long stretches, and every thread "busy" beside it was spinning for it, not
# working (WAITING_NOTE). (A thread of ours in one long call that keeps the lock would
# read as waiting too; ours keep it a block of sound at a time.)
WAITING_NOTE = "likely waiting for Python's lock"
LOOKS = 25          # sleeps the watch times over the CPU sample
BUSY_SHARE = 0.3    # of a core: as usagereports.BUSY, a thread below it was no busy one
LATE_S = 0.005      # the watch's average lateness that means the lock was held
LATE_NOTE = "Watch waited for Python's lock: {ms:.0f} ms a time\n"
SETTLED_S = 60.0    # the app's memory is noted this long after the watch starts: what a
#                     report's own is compared with (_app_memory)


class HangWatch(QObject):
    def __init__(self, hang_s: float = HANG_S, parent=None,
                 clock: Callable[[], float] | None = None):
        super().__init__(parent)
        self.hang_s = hang_s
        self._clock = clock or awake_clock()
        self.beat = self._clock()
        self.reports = 0
        self.saved = None               # the last freeze report's file
        self._ui = threading.get_ident()
        self._dragging = False          # in QDrag.exec, the mouse button not let go yet
        self._mouse = MouseAsk()
        self._no_hold = 0.0             # a beat no held button excuses (_on_title_button)
        self.waiting: set[int] = set()  # threads likely waiting for the GIL (_cpu_use)
        self.late = 0.0                 # the watch's typical wait for the GIL (_cpu_use)
        self._told = pcsleep.notices    # Windows' sleep notices seen so far (_slept)
        self._awoke: float | None = None   # when the PC last woke
        self._start_memory: OwnMemory | None = None   # once SETTLED_S have gone by
        self._stop = threading.Event()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(int(min(BEAT_MS, hang_s * 250)))
        threading.Thread(target=self._watch, name="hangwatch", daemon=True).start()

    def _tick(self):
        self.beat = self._clock()

    def stuck(self) -> float:
        """Seconds since the window last beat, on this watch's own (awake) clock. Read
        `beat` only through this: time.monotonic() - beat was the PC's whole sleep time
        since it booted, and every unclean exit after a sleep looked frozen."""
        if self._held_by_mouse():
            return 0.0
        return max(0.0, self._clock() - self.beat)

    @contextmanager
    def drag(self):
        """Around a QDrag.exec(): Windows runs the drag in a loop of its own, where our
        timer doesn't beat while the mouse is still. No freeze, as long as the button is
        down; a drag that goes on after it was let go is stuck, and is reported."""
        self.beat = self._clock()
        self._dragging = True
        try:
            yield
        finally:
            self.beat = self._clock()
            self._dragging = False

    def _held_in_drag(self) -> bool:
        """Someone is holding a drag right now. Counts as a beat, so once the button is
        let go the time starts there; from then on this drag is watched as anything else
        (a click on the stuck window mustn't start it over)."""
        if not self._dragging:
            return False
        held = self._mouse.ask(mouse_held)
        if held is None:   # (can't be told: neither over nor a beat)
            return False
        if not held:
            self._dragging = False
            return False
        self.beat = self._clock()
        return True

    def _held_by_mouse(self) -> bool:
        return self._held_in_drag() or self._on_title_button()

    def _on_title_button(self) -> bool:
        """Someone is holding the mouse button down on the title bar's minimise, maximise
        or close button: Windows then waits for the mouse alone, in a loop of its own where
        our timer doesn't beat, and goes on once it's let go. Counts as a beat, like a held
        drag; and as there, once it was seen let go, a click on the stuck window doesn't
        start the time over."""
        beat, now = self.beat, self._clock()
        if now - beat < 2 * BEAT_MS / 1000 or beat == self._no_hold:
            return False
        held = self._mouse.ask(lambda: windows_answers() and mouse_held() and has_mouse(self._ui))
        if held is None:   # (asked again at the next look)
            return False
        if not held:
            self._no_hold = beat
            return False
        if not self._in_event_loop():   # (our own code, or Qt's under it, has the window)
            return False
        self.beat = now
        return True

    def _in_event_loop(self) -> bool:
        """The window's innermost Python call is an exec() (see _read_stacks on frames)."""
        from soundboard.core.runtime import uigc
        frames = sys._current_frames()
        frame = frames.get(self._ui)
        try:
            return frame is not None and called_name(frame) in EXECS
        finally:
            with uigc.let_go_on_ui(frames):
                del frames, frame

    def stop(self):
        self._stop.set()
        self._mouse.stop()
        self._timer.stop()

    def _slept(self, gap: float, ran: bool | None = None) -> bool:
        """Since the watch's last look, `gap` seconds ago, the PC went to sleep or woke:
        that time is no freeze. (Told that it goes to sleep, the app still runs for
        seconds; and on waking the watch can be ahead of the notice.) `ran`: the app did
        run in the gap (RunCheck), so only its Python was held up: no sleep."""
        told, before = pcsleep.notices, self._told
        self._told = told
        if told == before and not (pcsleep.asleep and gap >= self.hang_s
                                      and ran is not True):
            return False
        if gap >= self.hang_s or not pcsleep.asleep:
            self._awoke = self._clock()
        return True

    def _watch(self):
        woke, used = self._clock(), time.process_time()   # (first: a hold right away counts)
        pcsleep.listen()
        runs = pcsleep.RunCheck(2 * min(1.0, self.hang_s / 4))
        try:
            self._look(runs, woke, used)
        finally:
            runs.close()

    def _look(self, runs: pcsleep.RunCheck, woke: float, cpu_was: float):
        reported = False
        runs.arm()
        began = woke
        while not self._stop.wait(min(1.0, self.hang_s / 4)):
            now = self._clock()
            cpu_now = time.process_time()
            gap, used = now - woke, cpu_now - cpu_was
            woke, cpu_was = now, cpu_now
            held = gap >= self.hang_s   # this thread was stuck as long
            ran = runs.ran() if held else None
            runs.arm()
            if self._slept(gap, ran):
                self.beat = now   # (stuck from here on still counts)
                if held:
                    log.info("the PC slept: the app stood still for %.0f s", gap)
            stuck = 0.0 if self._held_by_mouse() else now - self.beat
            if stuck < self.hang_s:
                reported = False
                if self._start_memory is None and now - began >= SETTLED_S:
                    self._start_memory = own_memory()
                continue
            if reported:
                continue
            reported = True
            since = self.beat
            by_windows = self._mouse.waits()   # (first: reading the stacks takes a while)
            ui, calling, in_main, others = self._read_stacks()
            stack = "".join(ui.format()) if ui else "(no stack)"
            # now, not with the rest below: on a PC out of memory each step can take minutes,
            # and by then the memory is free again
            load, app_memory = memory_load(), self._app_memory()
            native = self._native()   # (later the window can be free again, waiting for a click)
            try:   # closed while stuck: the next start's report says where it was
                from soundboard.core.diagnostics import exitwatch
                exitwatch.note_stuck(_own_where(ui), stuck, _own_stack(ui))
            except Exception:  # noqa: BLE001 - extra detail for exitwatch only
                pass
            if ui and calling in EXECS and not in_main:   # (not app.exec)
                stack += f"\n{IN_DIALOG_NOTE}\n"
            if held:
                stack += f"\n{ALL_HELD_NOTE}\n"
                if used < NO_CPU_SHARE * gap:
                    stack += f"\n{NO_CPU_NOTE}\n"
                if ran is False:
                    stack += f"\n{PAUSED_NOTE}\n"
                    if pcsleep.modern_standby():
                        stack += f"\n{STANDBY_NOTE}\n"
            if by_windows:
                stack += f"\n{WINDOWS_HELD_NOTE}\n"
            if self._awoke is not None and since - self._awoke < AWOKE_S:
                stack += "\n" + AWOKE_NOTE.format(ago=max(0.0, since - self._awoke)) + "\n"
            took = deep_sweep_within(stuck)
            if took is not None:
                stack += "\n" + GC_SWEEP_NOTE.format(took=took) + "\n"
            from soundboard.core.diagnostics import applog
            log.warning("the window hasn't responded for %.0f s; it's doing:\n%s",
                        stuck, stack, extra=applog.COUNTED)   # as save_freeze's report
            faults = page_faults()
            self.waiting, self.late = set(), 0.0
            cpu = self._cpu_use()
            if self._stop.is_set():
                return
            if self._ui in cpu:
                stack += f"\nWindow CPU: {cpu[self._ui]:.0%}\n"
            if self.late >= LATE_S:
                stack += LATE_NOTE.format(ms=self.late * 1000)
            stack += (self._pc_memory(load, faults) + app_memory + native
                      + self._screens(self._clock() - since))
            self.saved = applog.save_freeze(stuck, stack + self._others(others, cpu,
                                                                        self.waiting))
            self.reports += 1           # last: a report counts once it's logged and saved
            self._wait_end(since, self.saved)
            woke, cpu_was = self._clock(), time.process_time()

    def _read_stacks(self) -> tuple[traceback.StackSummary | None, str, bool, dict[int, str]]:
        """Where every thread is now: the window's stack, what it's calling, whether that
        is from main() (app.exec) itself, and the other threads' stacks as text, by ident.
        A frame keeps all its code's variables: kept here till the next freeze, a closed
        window's pictures stayed in memory, and then went on this thread, where freeing a
        Qt object corrupts the heap. So the frames are read once and the UI thread lets go
        of them (uigc.let_go_on_ui)."""
        from soundboard.core.runtime import uigc
        frames = sys._current_frames()
        frame = frames.get(self._ui)
        try:
            ui = traceback.extract_stack(frame, limit=MAX_FRAMES) if frame else None
            calling = called_name(frame) if frame else ""
            in_main = frame is not None and frame.f_code.co_name == "main"
            me = threading.get_ident()
            others = {ident: "".join(traceback.format_stack(f, limit=MAX_FRAMES))
                      for ident, f in frames.items() if ident not in (self._ui, me)}
            return ui, calling, in_main, others
        finally:
            with uigc.let_go_on_ui(frames):
                del frames, frame

    def _wait_end(self, since: float, saved):
        """Once the window beats again, note in the report (`saved`, if this freeze has
        one) how long it was stuck, without the time the PC slept meanwhile."""
        woke, slept = self._clock(), 0.0
        while not self._stop.wait(min(1.0, self.hang_s / 4)):
            now = self._clock()
            if self._slept(now - woke):
                slept += now - woke
            woke = now
            if self.beat != since:
                from soundboard.core.diagnostics import applog, exitwatch
                # (the screens once more: Windows tells the window when it's free again)
                applog.note_freeze_end(saved, max(0.0, self.beat - since - slept),
                                       self._screens(woke - since))
                try:
                    exitwatch.note_unstuck()
                except Exception:  # noqa: BLE001 - extra detail for exitwatch only
                    pass
                return

    def _cpu_use(self) -> dict[int, float]:
        """How busy each thread is (share of one core, over CPU_SAMPLE_S), by ident.
        A stuck window using no CPU waits on something (a lock, the disk, the GIL that
        a busy thread holds); one at 100% is working itself. {} where unknown. Also
        notes in `late` how long the watch typically waited for the GIL (the median), and in
        `waiting` every thread when that was LATE_S or more (WAITING_NOTE). time.sleep
        ends on a precise timer, at a moment that has nothing to do with the lock, so
        its lateness is a fair sample of how long the lock was held, less how late the
        PC itself wakes a thread (held_wait_late)."""
        ids = {t.ident: t.native_id for t in threading.enumerate()
               if t.native_id and t.ident is not None}
        before, t0 = cpu_times(ids), time.monotonic()
        if not before:
            return {}
        step, lates, slow = CPU_SAMPLE_S / LOOKS, [], []
        for _ in range(LOOKS):
            t = time.perf_counter()
            time.sleep(step)
            lates.append(max(0.0, time.perf_counter() - t - step))
            held = held_wait_late()
            if held is not None:
                slow.append(held)
            if self._stop.is_set():
                return {}
        after, dt = cpu_times(ids), time.monotonic() - t0
        # the middle one, not the average: a held lock makes every sleep late, while a
        # busy PC (a shared CI machine) makes a few very late and dragged the average
        # over LATE_S, so a thread running its own Python was taken for one waiting.
        # Less how late Windows itself woke the watch (a wait that keeps the lock, so
        # only the PC can make it late): on a PC busy enough to wake it 30 ms late, a
        # thread running its own Python was still taken for one waiting
        mid = len(lates) // 2
        self.late = max(0.0, sorted(lates)[mid] - (sorted(slow)[len(slow) // 2] if slow else 0.0))
        self.waiting = set(ids) if self.late >= LATE_S else set()
        return {i: max(0.0, after[i] - before[i]) / dt for i in before if i in after}

    def _pc_memory(self, load: int | None, faults_before: int | None) -> str:
        """How full the PC's memory was (`load`), and how fast this app page-faulted over
        the CPU sample: an idle window stuck at random lines for 10-30 s, over and over on
        one PC (2.6.1), looked like Windows swapping the app out to disk. "" when unknown."""
        out = ""
        if load is not None:
            out += f"PC memory in use: {load}%\n"
        after = page_faults()
        if faults_before is not None and after is not None:
            out += f"Page faults: {round(max(0, after - faults_before) / CPU_SAMPLE_S)}/s\n"
        return out

    def _native(self) -> str:
        """The Windows or Qt files the window is in right now, and the call it waits in; ""
        when unknown."""
        tid = next((t.native_id for t in threading.enumerate() if t.ident == self._ui), None)
        files, call = nativewhere.where(tid) if tid else ([], "")
        return ((NATIVE_NOTE.format(files=", ".join(files)) if files else "")
                + (CALL_NOTE.format(call=call) if call else ""))

    def _screens(self, stuck: float) -> str:
        """How often the screens changed while the window was stuck; "" if they didn't."""
        try:
            from soundboard.win import screenkeep
            times = screenkeep.changes_within(stuck + SCREENS_LEAD_S)
        except Exception:  # noqa: BLE001 - extra detail only
            return ""
        return SCREENS_NOTE.format(times=times) if times else ""

    def _app_memory(self) -> str:
        """How much memory the app itself was using, how much of that was in RAM (the
        rest: moved out to disk) and how much it used once started, so a leak of ours can
        be told from a PC other programs filled. "" when unknown."""
        out = app_use()
        if out and self._start_memory is not None:
            out += f"App memory once started: {self._start_memory.private / 2**20:.0f} MB\n"
        return out

    def _others(self, stacks: dict[int, str], cpu=None, waiting: Set[int] = frozenset()) -> str:
        """Every other thread's stack: a UI thread stuck in native code is often
        waiting on one of these (the GIL, a lock). A thread in `waiting` was likely
        only waiting for the GIL (WAITING_NOTE)."""
        names = {t.ident: t.name for t in threading.enumerate()}
        parts = ["", "Other threads", "-------------"]
        for ident, stack in stacks.items():
            use = f", {cpu[ident]:.0%} CPU" if cpu and ident in cpu else ""
            if cpu and use and ident in waiting and cpu[ident] >= BUSY_SHARE:
                use += f", {WAITING_NOTE}"
            parts.append(f'Thread "{names.get(ident, "?")}" ({ident}){use}:')
            parts.append(stack)
        return "\n".join(parts)


HELD_WAIT_S = 0.001   # held_wait_late's wait: short, as it keeps Python's lock meanwhile
_held: list = []      # [the timer's handle, kernel32 that keeps the lock] once made


class MouseAsk:
    """Asks Windows about the mouse on a thread of its own, for ASK_S at most. While Windows
    changes the screens such a question waits till it's done, whatever program asks. On the
    watch's own thread the watch stood still as long as the window, and its report, only
    made afterwards, said the whole app had. One thread, there from the start: nothing has
    to be made while the PC is stuck."""

    def __init__(self):
        self._questions: queue.SimpleQueue = queue.SimpleQueue()
        self._open = threading.Lock()   # held while a question has no answer yet
        self._late = False   # the last question had no answer after ASK_S
        threading.Thread(target=self._answer, name="mouse-ask", daemon=True).start()

    def _answer(self):
        while (item := self._questions.get()) is not None:
            question, answer, done = item
            try:
                answer.append(question())
            except Exception:  # noqa: BLE001 - no answer then
                log.debug("couldn't ask about the mouse", exc_info=True)
            self._open.release()
            done.set()
            del item, question, answer, done

    def waits(self) -> bool:
        """Windows has left a question unanswered for ASK_S. (Noted by ask(), never worked
        out from the clock: a wait may end a moment before the clock says its time is up.)"""
        return self._late and self._open.locked()

    def ask(self, question: Callable[[], bool]) -> bool | None:
        """The answer; None when Windows doesn't say (one question at a time)."""
        if not self._open.acquire(blocking=False):
            return None
        self._late = False
        answer: list[bool] = []
        done = threading.Event()
        self._questions.put((question, answer, done))
        self._late = not done.wait(ASK_S)
        return answer[0] if answer else None

    def stop(self):
        self._questions.put(None)


def windows_answers() -> bool:
    """True, once Windows gets round to it: where the mouse is, it never has ready."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        ctypes.WinDLL("user32").GetCursorPos(ctypes.byref(wintypes.POINT()))
    return True


def mouse_held() -> bool:
    """A mouse button is down right now (either: they can be swapped)."""
    if sys.platform != "win32":
        return False
    from soundboard.control.hotkeys import winkeys
    return winkeys.is_down(VK_LBUTTON) or winkeys.is_down(VK_RBUTTON)


def has_mouse(ident: int) -> bool:
    """A window of thread `ident` has the mouse to itself (SetCapture), as while a button
    pressed on it is held."""
    if sys.platform != "win32":
        return False
    tid = next((t.native_id for t in threading.enumerate() if t.ident == ident), None)
    if tid is None:
        return False
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):   # GUITHREADINFO
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    *((n, wintypes.HWND) for n in ("active", "focus", "capture", "menu",
                                                   "move", "caret")),
                    ("caret_at", wintypes.RECT)]
    info = Info()
    info.cbSize = ctypes.sizeof(Info)
    ask = ctypes.WinDLL("user32").GetGUIThreadInfo
    ask.argtypes = (wintypes.DWORD, ctypes.c_void_p)
    return bool(ask(tid, ctypes.byref(info)) and info.capture)


@contextmanager
def dragging():
    """Wrap every QDrag.exec() in this: holding a drag still is no freeze
    (HangWatch.drag). Does nothing when no watch is running."""
    hw = getattr(QCoreApplication.instance(), "hangwatch", None)
    if hw is None:
        yield
        return
    with hw.drag():
        yield


def held_wait_late() -> float | None:
    """How late a precise HELD_WAIT_S wait ends while keeping Python's lock (a PyDLL call
    on a high-resolution timer, as time.sleep's): no thread can make it late, only a PC too
    busy to run the watch on time. None where it can't be timed (not Windows)."""
    if sys.platform != "win32":
        return None
    try:
        if not _held:
            import ctypes
            k32 = ctypes.PyDLL("kernel32")   # PyDLL: the calls keep the GIL
            k32.CreateWaitableTimerExW.restype = ctypes.c_void_p
            k32.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                                   ctypes.c_uint32, ctypes.c_uint32]
            k32.SetWaitableTimer.argtypes = [ctypes.c_void_p,
                                             ctypes.POINTER(ctypes.c_longlong),
                                             ctypes.c_long, ctypes.c_void_p,
                                             ctypes.c_void_p, ctypes.c_int]
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            # CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS
            h = k32.CreateWaitableTimerExW(None, None, 0x2, 0x1F0003)
            if not h:
                return None
            _held.extend([h, k32, ctypes.c_longlong(-int(HELD_WAIT_S * 1e7))])
        h, k32, due = _held
        t = time.perf_counter()
        if not k32.SetWaitableTimer(h, due, 0, None, None, 0):
            return None
        if k32.WaitForSingleObject(h, 1000) != 0:
            return None
        return max(0.0, time.perf_counter() - t - HELD_WAIT_S)
    except (OSError, AttributeError, ValueError):
        return None


def _own_stack(ui) -> list[str]:
    """Our own frames in `ui` (a StackSummary), outermost first, as
    `soundboard/x.py:12:play`."""
    if not ui:
        return []
    from soundboard.core.diagnostics import exitwatch
    return exitwatch.own_frames(ui)


def _own_where(ui) -> str:
    """Our deepest `soundboard/...:line` frame in `ui`, or ""."""
    frames = _own_stack(ui)
    return frames[-1].rsplit(":", 1)[0] if frames else ""


def called_name(frame) -> str:
    """The attribute `frame` is calling now (`exec` for `dlg.exec()`), "" when unknown. Read
    from its bytecode: an installed copy has no source, so a stack's line text is empty
    there (`in-dialog` never once reached a report)."""
    try:
        code = list(dis.get_instructions(frame.f_code))
        at = max(i for i, ins in enumerate(code) if ins.offset <= frame.f_lasti)
        call = code[at].positions
        for ins in reversed(code[:at]):
            # (the callee starts where the call does: its arguments come after)
            if ins.opname == "LOAD_ATTR" and (
                    not call or not ins.positions
                    or (ins.positions.lineno, ins.positions.col_offset)
                    == (call.lineno, call.col_offset)):
                return ins.argval
    except (ValueError, AttributeError, TypeError):
        pass
    return ""


def deep_sweep_within(seconds: float) -> float | None:
    """How long uigc's last deep sweep took, when it ended in the last `seconds` (the
    time the window has been stuck); else None."""
    from soundboard.core.runtime import uigc
    end, took = uigc.last_deep
    if end and time.monotonic() - end <= seconds + 1.0:
        return took
    return None


_memory_status = None   # (GlobalMemoryStatusEx, its struct), looked up once


def _pc_memory():
    """GlobalMemoryStatusEx's answer; None where unknown. The UI thread asks (uigc.warm),
    so the DLL is looked up once: the frozen app's ctypes.WinDLL checks the disk for the
    file, and with the drive stalled that held the window for 30 s."""
    global _memory_status
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        if _memory_status is None:
            from ctypes import wintypes

            class Status(ctypes.Structure):
                _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                            *((n, ctypes.c_ulonglong) for n in (
                                "total", "avail", "total_pf", "avail_pf", "total_v",
                                "avail_v", "avail_ext"))]
            _memory_status = (ctypes.WinDLL("kernel32").GlobalMemoryStatusEx, Status)
        status, Status = _memory_status
        s = Status()
        s.dwLength = ctypes.sizeof(Status)
        return s if status(ctypes.byref(s)) else None
    except (OSError, AttributeError, ValueError):
        return None


def memory_load() -> int | None:
    """Percent of the PC's memory in use (Windows' own figure); None where unknown."""
    s = _pc_memory()
    return None if s is None else int(s.dwMemoryLoad)


def memory_left() -> int | None:
    """Bytes this app can still ask Windows for, RAM and page file together; None where
    unknown. Not memory_load's opposite: RAM can be full with room left in the page file.
    At 0 Qt can't go on: it ends the app (exitwatch's `left_mb`)."""
    s = _pc_memory()
    return None if s is None else int(s.avail_pf)


def _memory_info_fn(k32):
    """GetProcessMemoryInfo, from kernel32 (K32…, Windows 7 and later) so psapi.dll
    needn't be loaded, else from psapi. k32 is a WinDLL of its own: its argtypes don't
    change anyone else's."""
    import ctypes
    from ctypes import wintypes
    get = getattr(k32, "K32GetProcessMemoryInfo", None)
    if get is None:
        get = ctypes.WinDLL("psapi").GetProcessMemoryInfo
    get.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
    return get


_basic_process_memory = None   # basic counters, supported by older Windows
_process_memory = None   # (GetProcessMemoryInfo, the process, its struct), or False


def resident_share() -> float | None:
    """How much of this app's own memory is in RAM (0-1), not moved out to the page
    file: its private working set over its private bytes (Windows 10 21H2 and later);
    None where unknown. The UI thread asks (uigc.warm), so the DLLs are looked up once
    (see memory_load)."""
    global _process_memory
    if sys.platform != "win32" or _process_memory is False:
        return None
    try:
        import ctypes
        if _process_memory is None:
            from ctypes import wintypes

            class Counters(ctypes.Structure):   # PROCESS_MEMORY_COUNTERS_EX2
                _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                            *((n, ctypes.c_size_t) for n in (
                                "peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                                "nonpaged", "pagefile", "peak_pagefile", "private",
                                "private_ws")),
                            ("shared_commit", ctypes.c_ulonglong)]
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            get = _memory_info_fn(k32)
            _process_memory = (get, k32.GetCurrentProcess(), Counters)
        get, me, Counters = _process_memory
        c = Counters()
        c.cb = ctypes.sizeof(Counters)
        if not get(me, ctypes.byref(c), c.cb):
            _process_memory = False   # an older Windows: no private working set
            return None
        if not c.private:
            return None
        return min(1.0, c.private_ws / c.private)
    except (OSError, AttributeError, ValueError):
        _process_memory = False
        return None


def page_faults() -> int | None:
    """This app's page faults so far (soft and hard); None where unknown."""
    counters = _read_process_counters()
    return int(counters.PageFaultCount) if counters is not None else None


def working_set() -> int | None:
    """Bytes of this process currently resident in RAM."""
    counters = _read_process_counters()
    return int(counters.ws) if counters is not None else None


_private_ws = None   # (GetProcessMemoryInfo, this process, the EX2 struct), False if missing


def private_working_set() -> int | None:
    """Bytes of RAM only this process uses: Task Manager's Memory column. Unlike
    working_set() it leaves out the DLLs other apps share. Windows before 10 2004 can't
    tell: the whole working set then."""
    global _private_ws
    if sys.platform != "win32":
        return None
    if _private_ws is None:
        try:
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):   # PROCESS_MEMORY_COUNTERS_EX2
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            *((n, ctypes.c_size_t) for n in (
                                "peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                                "nonpaged", "pagefile", "peak_pagefile", "private",
                                "private_ws")),
                            ("shared_commit", ctypes.c_uint64)]
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            get = _memory_info_fn(k32)
            _private_ws = (get, k32.GetCurrentProcess(), Counters)
        except (OSError, AttributeError):
            _private_ws = False
    if isinstance(_private_ws, tuple):
        import ctypes
        get, me, Counters = _private_ws
        c = Counters()
        c.cb = ctypes.sizeof(Counters)
        try:
            if get(me, ctypes.byref(c), c.cb) and c.private_ws:
                return int(c.private_ws)
        except (OSError, ValueError):
            pass
    return working_set()


class OwnMemory(NamedTuple):
    private: int          # bytes only this process uses, in RAM or out in the page file
    in_ram: int | None    # ...how many of them are in RAM (None: an older Windows)
    handles: int          # open Windows handles


_handle_count = None   # (GetProcessHandleCount, this process), looked up once


def own_memory() -> OwnMemory | None:
    """This app's own memory and handles now; None where unknown."""
    global _handle_count
    counters = _read_process_counters()
    if counters is None:
        return None
    private, share = int(counters.pagefile), resident_share()
    handles = 0
    try:
        import ctypes
        from ctypes import wintypes
        if _handle_count is None:
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.GetProcessHandleCount.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
            _handle_count = (k32.GetProcessHandleCount, k32.GetCurrentProcess())
        count, me = _handle_count
        n = wintypes.DWORD()
        if count(me, ctypes.byref(n)):
            handles = int(n.value)
    except (OSError, AttributeError, ValueError):
        pass
    return OwnMemory(private, None if share is None else int(private * share), handles)


def app_use() -> str:
    """The lines a problem report says about this app's own use of the PC: its memory, open
    handles and threads (Python's and everyone else's: a pile of ours shows), and how much
    memory Windows had left for any app. "" when unknown."""
    own = own_memory()
    if own is None:
        return ""
    from soundboard.core.diagnostics import procdetail   # (it needs this module)
    out = f"App memory: {own.private / 2**20:.0f} MB"
    if own.in_ram is not None:
        out += f", {own.in_ram / 2**20:.0f} MB of it in RAM"
    py = threading.active_count()
    out += f"\nApp handles: {own.handles}, threads: {procdetail.thread_count() or py}, "
    out += f"{py} of them Python's\n"
    left = memory_left()
    return out + (f"Memory left on the PC: {left // 2**20} MB\n" if left is not None else "")


_ws_ex = None   # (QueryWorkingSetEx, this process), False if missing
PAGE = 4096


def resident_bytes(address: int, size: int) -> int | None:
    """Bytes of [address, address + size) in this process's RAM right now (a mapped
    file's pages count only once read in); None where Windows can't tell."""
    global _ws_ex
    if sys.platform != "win32" or size <= 0:
        return None if sys.platform != "win32" else 0
    import ctypes
    if _ws_ex is None:
        try:
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            query = ctypes.WinDLL("psapi").QueryWorkingSetEx
            query.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
            query.restype = wintypes.BOOL
            _ws_ex = (query, k32.GetCurrentProcess())
        except (OSError, AttributeError):
            _ws_ex = False
    if not isinstance(_ws_ex, tuple):
        return None
    query, me = _ws_ex
    first = address // PAGE * PAGE
    pages = (address + size - first + PAGE - 1) // PAGE
    # PSAPI_WORKING_SET_EX_INFORMATION: (VirtualAddress, VirtualAttributes) pairs; bit 0 of
    # the attributes = the page is in the working set
    import numpy as np
    info = np.zeros(2 * pages, np.uintp)
    info[0::2] = np.arange(first, first + pages * PAGE, PAGE, dtype=np.uintp)
    try:
        if not query(me, info.ctypes.data, info.nbytes):
            return None
    except (OSError, ValueError):
        return None
    return int(np.count_nonzero(info[1::2] & 1)) * PAGE


def _read_process_counters():
    global _basic_process_memory
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        if _basic_process_memory is None:
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            *((n, ctypes.c_size_t) for n in (
                                "peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                                "nonpaged", "pagefile", "peak_pagefile"))]
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            get = _memory_info_fn(k32)
            _basic_process_memory = (get, k32.GetCurrentProcess(), Counters)
        get, me, Counters = _basic_process_memory
        c = Counters()
        c.cb = ctypes.sizeof(Counters)
        if not get(me, ctypes.byref(c), c.cb):
            return None
        return c
    except (OSError, AttributeError, ValueError):
        return None


_api = None   # (OpenThread, GetThreadTimes, CloseHandle), False if missing


def cpu_times(native_ids: dict[int, int]) -> dict[int, float]:
    """CPU seconds (user + kernel) each thread has used so far, by the dict's key;
    Windows only ({} elsewhere or if the calls are missing)."""
    global _api
    if _api is None:
        _api = False
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import POINTER, c_int, c_ulong, c_ulonglong, c_void_p
                k32 = ctypes.WinDLL("kernel32")
                k32.OpenThread.restype = c_void_p
                k32.OpenThread.argtypes = (c_ulong, c_int, c_ulong)
                k32.GetThreadTimes.restype = c_int
                k32.GetThreadTimes.argtypes = (c_void_p, *[POINTER(c_ulonglong)] * 4)
                k32.CloseHandle.restype, k32.CloseHandle.argtypes = c_int, (c_void_p,)
                _api = (k32.OpenThread, k32.GetThreadTimes, k32.CloseHandle, c_ulonglong,
                        ctypes.byref)
            except (OSError, AttributeError):
                pass
    if not isinstance(_api, tuple):   # None / False: not there
        return {}
    open_thread, times, close, u64, byref = _api
    out = {}
    for key, nid in native_ids.items():
        try:
            h = open_thread(THREAD_QUERY_LIMITED_INFORMATION, False, nid)
            if not h:
                continue
            try:
                c, e, k, u = u64(), u64(), u64(), u64()
                if times(h, byref(c), byref(e), byref(k), byref(u)):
                    out[key] = (k.value + u.value) / 1e7   # 100 ns units
            finally:
                close(h)
        except Exception:  # noqa: BLE001 - only extra detail for a report
            continue
    return out
