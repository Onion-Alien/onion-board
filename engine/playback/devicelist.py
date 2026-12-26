"""The sound devices PortAudio lists: finding one by its saved name, which are
virtual cables (and each one's mic side) and opening an output at its native rate.
(Also play on's copies are lanes of the native engine: enginenative.NativeCopy.)

Part of engine.playback.engine, which re-exports all of it (tests swap these
names there, and a swap reaches the code here).
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from typing import Any

from engine.playback.engineparts import DEVICES
from engine.playback.portaudio import sd
from soundboard.core.runtime import pollthread

log = logging.getLogger("engine.playback.engine")


# --------------------------------------------------------------------------- devices

_seen: dict = {}   # the last answers of list_devices / default_device_name


# PortAudio's whole list: (query_devices, query_hostapis, every device, every sound system).
# It only changes when PortAudio is started again (rescan), so it's read once and kept.
# Reading it is dozens of calls, each of which lets go of Python's lock and queues for it
# again: 0.05 ms in all on an idle app, over 0.25 s with a few threads at work, so every
# look at the devices held the window for that long and then went without an answer.
_listing: tuple[Any, Any, tuple, tuple] | None = None


def _kept() -> tuple[Any, Any, tuple, tuple] | None:
    got = _listing   # (the functions themselves: another one, as in tests, is another list)
    return got if (got is not None and got[0] is sd.query_devices
                   and got[1] is sd.query_hostapis) else None


def _listed() -> tuple[tuple, tuple]:
    """(every device, every sound system). Call it holding DEVICES, or with _kept()."""
    global _listing
    got = _kept()
    if got is None:
        devices, apis = sd.query_devices, sd.query_hostapis
        got = _listing = (devices, apis, tuple(devices()), tuple(apis()))
    return got[2], got[3]


def _wasapi_index() -> int | None:
    for i, api in enumerate(_listed()[1]):
        if "WASAPI" in api["name"]:
            return i
    return None


def rescan() -> bool:
    """Re-enumerate devices (picks up newly plugged ones). Kills open streams — reopen after.

    sounddevice has no public API for this; _terminate/_initialize are what its own
    tests use. If a future version drops them, the app keeps its current device list."""
    global _listing
    with DEVICES:
        try:
            sd._terminate()
            sd._initialize()
            ok = True
        except Exception:  # noqa: BLE001
            log.exception("device rescan failed")
            try:
                sd._initialize()
            except Exception:  # noqa: BLE001
                pass
            ok = False
        _listing = None
        try:   # here, on the thread that waits for devices anyway: not on the window's
            _listed()
        except Exception:  # noqa: BLE001 - the next one to ask gets the error
            log.debug("the device list couldn't be read", exc_info=True)
        return ok


ASK_WAIT_S = 0.25  # how long a caller waits for PortAudio before using the last answer
SLOW_S = 5.0       # after a late answer: how long callers use the last one at once


class _Asker:
    """The one thread that asks PortAudio for its devices. Its answers are usually
    instant, but while a driver is slow or a device is being added or removed one can
    take minutes, and the device lists are read on the UI thread: the window froze
    with it (freeze reports in list_devices, `query_devices` / `query_hostapis`).
    Now a caller waits at most ASK_WAIT_S and then uses the last answer (_seen); the
    late answer still lands in _seen. While a question is unanswered the next ones
    use _seen at once, so nothing piles up behind a stuck driver. The thread stays
    for good once started (starting one waits for it to run, see DeviceWorker)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: pollthread.Started | None = None
        self._open: threading.Event | None = None   # the question being answered
        # PortAudio slow but answering (a busy or paging PC): each new question waited
        # ASK_WAIT_S again, and a check asking a few times in a row held the window
        # for 10-30 s (freeze reports at ask()'s wait). After one late answer, callers
        # don't wait for SLOW_S: the question still goes out and lands in _seen.
        self._slow_until = 0.0

    def ask(self, fn) -> tuple[bool, Any]:
        """(True, fn()'s result), or (False, None) when PortAudio hasn't answered in
        time. fn's exception is raised here."""
        if self._thread is not None and threading.get_ident() == self._thread.ident:
            return True, fn()
        with self._lock:
            if self._open is not None and not self._open.is_set():
                return False, None
            done, box = threading.Event(), []
            self._open = done
            self._q.put((fn, done, box))
        if not self._ensure():   # no memory for a thread: answered once it could start
            return False, None
        slow = time.monotonic() < self._slow_until
        if not done.wait(0 if slow else ASK_WAIT_S):
            if not slow:
                log.warning("the device list took over %.2fs: using the last one",
                            ASK_WAIT_S)
                self._slow_until = time.monotonic() + SLOW_S
            return False, None
        ok, val = box[0]
        if not ok:
            raise val
        return True, val

    def _ensure(self) -> bool:
        try:
            with self._lock:
                if self._thread is None:   # (started without waiting for it)
                    self._thread = pollthread.start(self._loop, "device-list")
        except RuntimeError as e:
            pollthread.refused(e, "device-list", self._ensure)
        return self._thread is not None

    def _loop(self):
        while True:
            fn, done, box = self._q.get()
            try:
                box.append((True, fn()))
            except BaseException as e:  # noqa: BLE001 - handed to the caller
                box.append((False, e))
            done.set()


_asker = _Asker()
_unanswered = 0   # how often the UI thread got the last answer instead of one now


def unanswered() -> int:
    """How often the UI thread has asked in vain so far. The same number before and after
    a few looks at the devices: every one of them was answered."""
    return _unanswered


def _ask(fn) -> tuple[bool, Any]:
    """(True, fn()) holding DEVICES; (False, None) when PortAudio is being re-scanned
    (its list is being freed) or, on the UI thread, slow to answer: the caller then
    uses its last answer. Only the UI thread goes through the query thread: the
    engine opens its streams holding DEVICES (on its device thread), and the query
    thread could never take it from there, so the engine got the last list, or none
    at all on start-up ("device not found", retried every few seconds).
    With the list kept since the last re-scan (_listing) nobody is asked or waited for."""
    global _unanswered
    if _kept() is not None:
        return True, fn()
    def held():
        if not DEVICES.acquire(blocking=False):
            return False, None
        try:
            return True, fn()
        finally:
            DEVICES.release()
    if threading.current_thread() is not threading.main_thread():
        return held()
    ok, val = _asker.ask(held)
    if not ok or not val[0]:
        _unanswered += 1
    return val if ok else (False, None)


# Two devices of one kind can have the very same name: a PC's front and back mic jacks
# are both "Microphone (High Definition Audio Device)" on some drivers. Devices are
# saved by name, so the second one could never be picked: its tile opened the first
# (an empty jack, "the app can't hear my mic"). The second copy is listed as
# "<name> #2", the third "<name> #3", in the order Windows lists them.
COPY_RE = re.compile(r"^(.*\S) #(\d+)$")


def copy_of(name: str) -> tuple[str, int]:
    """(Windows' own name, which copy of that name: 1, 2, ...) of a listed name."""
    m = COPY_RE.match(name or "")
    if m and int(m.group(2)) >= 2:
        return m.group(1), int(m.group(2))
    return name, 1


def number_copies(names: list[str]) -> list[str]:
    """`names` with the 2nd, 3rd, ... of a repeated name made "<name> #2", "<name> #3"."""
    seen: dict[str, int] = {}
    out = []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        out.append(n if seen[n] == 1 else f"{n} #{seen[n]}")
    return out


# Outputs of one name that were told apart by picking one: each one's listed name ->
# Windows' own id of it (Config.output_ids; it stays on this PC). Windows lists them in any
# order, and with one unplugged the other would take its name.
_ids: dict[str, str] = {}


def use_output_ids(ids: dict[str, str]):
    """Name same-named outputs by `ids`, and keep new ones in it (remember_output)."""
    global _ids
    for n in [n for n, g in ids.items() if not isinstance(g, str)]:   # (edited by hand)
        del ids[n]
    _ids = ids


def _name_outputs(found: list[tuple[int, str]]) -> list[str]:
    """The listed names of the outputs [(index, Windows' name)]: number_copies, except that
    one remembered by its id keeps the name it was picked under, alone or not."""
    names = number_copies([n for _i, n in found])
    kept = dict(_ids)   # (the window's thread adds to it)
    for base in {copy_of(n)[0] for n in kept}.intersection(n for _i, n in found):
        ids = {g: n for n, g in kept.items() if copy_of(n)[0] == base}
        at = [k for k, (_i, n) in enumerate(found) if n == base]
        mine = {k: ids[g] for k in at if (g := endpoint_of(found[k][0])) in ids}
        free = (n for n in number_copies([base] * (len(at) + len(ids)))
                if n not in mine.values())
        for k in at:
            names[k] = mine.get(k) or next(free)
    return names


def twins(name: str) -> list[dict]:
    """The outputs Windows calls the same as the listed `name` (itself too)."""
    base = copy_of(name)[0]
    return [d for d in list_devices("output") if copy_of(d["name"])[0] == base]


def remember_output(name: str | None):
    """An output was picked by hand: with another of that name plugged in, which is which is
    kept by Windows' id. (With one only, its name is enough, and a device that comes back
    under a new id is still it.)"""
    same = twins(name) if name else []
    if len(same) < 2:
        return
    ids = {d["name"]: endpoint_of(d["index"]) for d in same}
    if all(ids.values()):
        _ids.update({n: g for n, g in ids.items() if g})


def is_other_twin(name: str, listed: str) -> bool:
    """The output listed as `listed` is known to be another one than `name`, for all that
    Windows calls them the same."""
    return name != listed and name in _ids and listed in _ids \
        and copy_of(name)[0] == copy_of(listed)[0]


def is_told_apart(name: str) -> bool:
    """`name` is kept by Windows' id (remember_output)."""
    return name in _ids


def unplugged_twin(name: str, live: list[tuple[str, str]]) -> bool:
    """`name` isn't listed and Windows' outputs now (`live`: (id, name) of each) have no new
    one it could be: only the other one of that name is plugged in."""
    same = twins(name)
    if not any(is_other_twin(name, d["name"]) for d in same) \
            or any(d["name"] == name for d in same):
        return False
    listed = {endpoint_of(d["index"]) for d in same}
    return all(g in listed for g, n in live if n == copy_of(name)[0])


def name_of_endpoint(name: str, endpoint: str) -> str:
    """How the lists show the output `endpoint` that Windows calls `name` (as it is when
    only one is called that, or nothing was listed yet: nobody waits for PortAudio here)."""
    if _kept() is None:
        return name
    same = twins(name)
    if len(same) < 2:
        return name
    return next((d["name"] for d in same if endpoint_of(d["index"]) == endpoint), name)


def _query_list(kind: str) -> list[dict]:
    api = _wasapi_index()
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    found = [(i, d["name"]) for i, d in enumerate(_listed()[0])
             if (api is None or d["hostapi"] == api) and d[key] > 0]
    out = [{"index": i, "name": n}
           for (i, _raw), n in zip(found, _name_outputs(found) if kind == "output"
                                   else number_copies([n for _i, n in found]))]
    _seen[kind] = out
    return out


def list_devices(kind: str) -> list[dict]:
    """WASAPI devices of kind 'input' or 'output' as [{index, name}]."""
    ok, out = _ask(lambda: _query_list(kind))
    return out if ok else list(_seen.get(kind, ()))   # or the last list


def _query_default(kind: str) -> str | None:
    api = _wasapi_index()
    if api is None:
        return None
    info = _listed()[1][api]
    idx = info["default_input_device" if kind == "input" else "default_output_device"]
    name = None if idx is None or idx < 0 else _listed_name(kind, idx)
    _seen[("default", kind)] = name
    return name


def _listed_name(kind: str, idx: int) -> str:
    """Device `idx`'s name as list_devices names it ("<name> #2" for a second copy)."""
    for d in _query_list(kind):
        if d["index"] == idx:
            return d["name"]
    return _device(idx)["name"]


def _device(idx: int) -> dict:
    devices = _listed()[0]
    return devices[idx] if 0 <= idx < len(devices) else sd.query_devices(idx)   # (it raises)


def default_device_name(kind: str) -> str | None:
    ok, name = _ask(lambda: _query_default(kind))
    return name if ok else _seen.get(("default", kind))


def list_name(index: int) -> str:
    """A device's name as the device lists show it."""
    def ask():
        d = _device(index)
        return _listed_name("input" if d["max_input_channels"] > 0 else "output", index)
    ok, name = _ask(ask)
    if ok:
        return name
    for kind in ("output", "input"):
        for d in _seen.get(kind, ()):
            if d["index"] == index:
                return d["name"]
    raise LookupError(index)


def endpoint_of(index: int) -> str | None:
    """The Windows endpoint GUID of a listed WASAPI device ("{76e2...}"), None if it can't
    be told. PortAudio's own answer: two mics can share a name (number_copies)."""
    def ask():
        import ctypes
        from ctypes import POINTER, WINFUNCTYPE, byref, c_int, c_long, c_void_p, cast
        get = ctypes.CDLL(sd._libname).PaWasapi_GetIMMDevice   # pyright: ignore[reportAttributeAccessIssue]
        get.argtypes, get.restype = [c_int, POINTER(c_void_p)], c_int
        dev, text = c_void_p(), c_void_p()
        if get(index, byref(dev)) or not dev.value:
            return None
        table = cast(cast(dev, POINTER(c_void_p))[0] or 0, POINTER(c_void_p))
        # (IMMDevice::GetId; the device stays PortAudio's: nothing to release)
        get_id = WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(table[5] or 0)
        if get_id(dev, byref(text)) or not text.value:
            return None
        try:
            return ctypes.wstring_at(text.value).rpartition(".")[2].lower()
        finally:
            ctypes.windll.ole32.CoTaskMemFree(text)
    try:
        return _ask(ask)[1]
    except Exception:  # noqa: BLE001 - only for a log
        log.debug("no endpoint for device %s", index, exc_info=True)
        return None


def find_device(kind: str, name: str | None) -> int | None:
    if not name:
        return None
    devs = list_devices(kind)
    for d in devs:
        if d["name"] == name:
            return d["index"]
    squash = " ".join(name.split()).lower()   # Windows' own name may space it differently
    for d in devs:
        if " ".join(d["name"].split()).lower() == squash:
            return d["index"]
    for d in devs:  # loose match (device renamed / number changed)
        if kind == "output" and is_other_twin(name, d["name"]):
            continue   # (that one's unplugged, and this one was told apart from it)
        if name.lower() in d["name"].lower() or d["name"].lower() in name.lower():
            return d["index"]
    return None


# Virtual audio cables (VB-Cable, VB-Cable A/B, Hi-Fi Cable, Voicemeeter, …) show up
# as a playback device ("... Input") paired with a recording device ("... Output").
# Audio played into the first comes out of the second, which apps use as a mic.
# Not plain "virtual": real USB headsets are called e.g. "Speakers (HyperX Virtual
# Surround Sound)", and matching that hid a tester's headset from every device list.
VIRTUAL_HINTS = ("cable", "vb-audio", "voicemeeter", "virtual audio cable")


def is_virtual(name: str | None) -> bool:
    n = (name or "").lower()
    return any(k in n for k in VIRTUAL_HINTS)


def virtual_mic_for(render_name: str | None, ins: list[str] | None = None) -> str | None:
    """The recording device that carries what's played into `render_name`. `ins`: the
    recording devices' names, when the caller already has them (virtual_pairs)."""
    if not render_name or not is_virtual(render_name):
        return None
    if ins is None:
        ins = [d["name"] for d in list_devices("input")]
    for a, b in (("Input", "Output"), ("In ", "Out "), ("Input", "Out")):
        cand = render_name.replace(a, b, 1)
        if cand != render_name and cand in ins:
            return cand
    head = render_name.split("(")[0].replace("Input", "Output").strip().lower()
    for n in ins:
        if is_virtual(n) and n.lower().startswith(head):
            return n
    # VB-Cable's "CABLE In 16 Ch" comes out of plain "CABLE Output": same brackets
    if "cable" in render_name.lower() and "(" in render_name:
        brackets = render_name[render_name.rfind("("):].lower()
        for n in ins:
            if is_virtual(n) and n.lower().endswith(brackets):
                return n
    return None


def same_cable(a: str | None, b: str | None) -> bool:
    """Are `a` and `b` playback ends of one virtual cable? VB-Cable lists "CABLE Input"
    and "CABLE In 16ch" (both "(VB-Audio Virtual Cable)"), and both come out of the
    same "CABLE Output": the product name in brackets tells cables apart."""
    if not (a and b and is_virtual(a) and is_virtual(b)):
        return False
    if a == b:
        return True
    pa, pb = (n[n.rfind("("):].lower() if "(" in n else None for n in (a, b))
    return pa is not None and pa == pb


def other_ends(name: str) -> list[str]:
    """The other playback end of `name`'s virtual cable, if it's plugged in now. VB-Cable plays
    from one of its two at a time: with another program's sound on one, Windows says the other
    is in use. Only one that comes out of the same mic: Virtual Audio Cable calls each of its
    cables "Line N (Virtual Audio Cable)", and Voicemeeter's are different strips of someone's
    mixer. One at most: each is another device opened while DEVICES is held."""
    if "voicemeeter" in name.lower() or not is_virtual(name):
        return []
    itself = find_device("output", name)
    ends = [d["name"] for d in list_devices("output")
            if d["index"] != itself and same_cable(d["name"], name)]
    if not ends:
        return []
    ins = [d["name"] for d in list_devices("input")]
    mic = virtual_mic_for(name, ins)
    return [n for n in ends if mic is not None and virtual_mic_for(n, ins) == mic][:1]


def virtual_pairs() -> list[tuple[str, str | None]]:
    """(playback device, its mic end or None) of every virtual cable, best (has a mic
    side) first. The device lists are read once: Voicemeeter adds ~18 virtual devices,
    and a list per device froze the window for seconds while Windows was busy."""
    outs = [d["name"] for d in list_devices("output") if is_virtual(d["name"])]
    if not outs:
        return []
    ins = [d["name"] for d in list_devices("input")]
    pairs = [(n, virtual_mic_for(n, ins)) for n in outs]
    return sorted(pairs, key=lambda p: p[1] is None)


def virtual_outputs() -> list[str]:
    """Playback devices that are virtual cables, best (has a mic side) first."""
    return [n for n, _mic in virtual_pairs()]
