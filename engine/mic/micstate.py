"""The mic effect on this PC's mics, read without admin: which recording devices
there are, which of them carry the effect, its state on each (status, repair
checks) and whether any of it is installed."""
from __future__ import annotations

import hashlib
import re
import struct
import threading
import time
import uuid
import winreg
from collections.abc import Sequence
from pathlib import Path

from soundboard.core.runtime.pollthread import PollThread
from engine.mic import micdriver
from engine.mic.micbase import (CAPTURE_KEY, CLOWNFISH, CLSID, COMPOSITE_EFX, COMPOSITE_SFX,
                                DISABLE_SYSFX, EAPO_CLSIDS, EAPO_KEY, EAPO_NONE, EFFECT_SET,
                                EFFECT_SET_NOW, EFX, ENDPOINTS_KEY, ENDPOINT_SLOTS, FX,
                                FX_PROXY, LFX, MODES_KEY, MODE_DEFAULT, NAME_DESC, NAME_ENUM,
                                NAME_IFACE, OUR_SLOTS, OWN_EFFECTS, RENDER_KEY, SFX,
                                STARTED_KEY, STREAM_ONLY_KEY, UNPLUGGED_STATES, VOICE_CLARITY,
                                _old_install_dirs, bundled_dll, install_dir, log)
from engine.mic.micring import make_ring


# ---------------------------------------------------------------------- the mics

def capture_endpoints() -> list[dict]:
    """Every recording device Windows knows: {"guid", "name", "active", "out": unplugged
    (or its USB or Bluetooth headset switched off), "device": the part of the name in
    brackets ("AirPods Pro Hands-Free"), "bt": a Bluetooth headset's}."""
    return _endpoints(CAPTURE_KEY)


def render_endpoints() -> list[dict]:
    """Every playback device Windows knows, as capture_endpoints()."""
    return _endpoints(RENDER_KEY)


def cable_mic_off(render_name: str | None) -> str | None:
    """The name of the recording end of the virtual cable `render_name` plays into (VB-
    Cable's "CABLE Output", the mic picked in Discord) when Windows knows it but has it
    off: switched off in Sound settings, or not there. None when it's on, or when the
    cable has no mic end Windows knows (a mixer's input). The engine's own device list
    can't say: it's read once, and a disabled device isn't in it at all. Reads the
    registry: not on the UI thread."""
    from engine.playback.devicelist import virtual_mic_for
    if not render_name:
        return None
    mics = capture_endpoints()
    name = virtual_mic_for(render_name, [e["name"] for e in mics])
    if name is None:
        return None
    same = [e for e in mics if _squash(e["name"]) == _squash(name)]
    return None if any(e["active"] for e in same) else name


def _endpoints(key: str) -> list[dict]:
    found = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key)
    except OSError:
        return found
    with root:
        i = 0
        while True:
            try:
                guid = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, guid) as k:
                    state = winreg.QueryValueEx(k, "DeviceState")[0]
                with winreg.OpenKey(root, guid + r"\Properties") as p:
                    desc = _value(p, NAME_DESC) or "Microphone"
                    iface = _value(p, NAME_IFACE)
                    enum = _value(p, NAME_ENUM)
            except OSError:
                continue
            name = f"{desc} ({iface})" if iface else desc
            found.append({"guid": guid.lower(), "name": name, "active": state == 1,
                          "out": state in UNPLUGGED_STATES, "device": iface or "",
                          "bt": str(enum or "").upper().startswith("BTH"),
                          "enum": str(enum or "")})
    return found


_HANDS_FREE = re.compile(r"\s*hands[- ]?free(\s+ag\s+audio)?\s*$", re.I)


def _sound_only(mic_name: str) -> str | None:
    """The name of the Bluetooth headset `mic_name` is the mic of, when Windows has the
    headset on for sound but its mic off: a Bluetooth headset (AirPods most of all)
    connects its sound and its phone-call mic separately, and the mic half drops out
    while the sound keeps playing (a phone took it, or Windows never connected it).
    None for anything else. Reads the registry: not on the UI thread."""
    off = [e for e in _near(mic_name, [e for e in capture_endpoints() if not e["active"]])
           if e.get("bt")]
    if not off:
        return None
    halves = {_squash(_HANDS_FREE.sub("", e.get("device", ""))) for e in off} - {""}
    for e in render_endpoints():
        headset = _HANDS_FREE.sub("", e.get("device", ""))
        if e["active"] and e.get("bt") and _squash(headset) in halves:
            return headset
    return None


def mic_kind(name: str | None) -> str:
    """What kind of device the mic called `name` is, as one of usage.MIC_KINDS (never its
    name), from how Windows found it. Reads the registry: not on the UI thread."""
    return endpoint_kind(endpoint_for(name))


def endpoint_kind(guid: str | None) -> str:
    """mic_kind() of the mic with endpoint GUID `guid`. "virtual": a mic another app makes
    in software (NVIDIA Broadcast's, Voicemeeter's), not a device. Reads the registry."""
    guid = (guid or "").lower()
    enum = next((e.get("enum", "") for e in capture_endpoints() if e["guid"] == guid), "")
    enum = enum.upper()
    return ("usb" if enum == "USB" else "bluetooth" if enum.startswith("BTH") else
            "built-in" if enum in ("HDAUDIO", "INTELAUDIO") else
            "virtual" if enum in ("ROOT", "SW", "SWD") else "other")


def endpoint_for(name: str | None) -> str | None:
    """The endpoint GUID of the active recording device called `name` (as PortAudio
    lists it: its name may be cut short, so a prefix match counts)."""
    return mic_lookup(name)[0]


def mic_lookup(name: str | None) -> tuple[str | None, str]:
    """(endpoint GUID, "") of the active mic called `name`, else (None, why): "off"
    Windows knows it but it's unplugged or switched off, "unsure" two active mics start
    like that name (a cut-short one) and either could be it, "gone" Windows doesn't
    know it at all (an old mic, or renamed: "Microphone (2- USB Audio)" in another port).
    The why is counted (FAIL_KINDS no-mic-<why>), never the name."""
    if not name:
        return None, "gone"
    endpoints = capture_endpoints()
    active = [e for e in endpoints if e["active"]]
    if (twin := _twin_lookup(name, active)) is not None:
        return twin
    guid = _match(name, active)
    if guid is not None:
        return guid, ""
    # the engine finds a saved name more loosely (engine.find_device): the mic it opened
    # (and the meter shows working) is the one meant. Uninstall feedback: "it said it
    # couldn't find my mic, but it was showing it picked up my mic sound just fine"
    opened = _engine_name(name)
    if opened and opened != name:
        exact = [e for e in active if _squash(e["name"]) == _squash(opened)]
        if len(exact) == 1:
            return exact[0]["guid"], ""
    # the same mic in another USB port: Windows numbers it ("Microphone (2- USB Audio)"
    # for the saved "Microphone (USB Audio)", or the other way round). Only when one fits
    same = [e for e in active if _unnumbered(e["name"]) == _unnumbered(name)]
    if len(same) == 1:
        return same[0]["guid"], ""
    # saved while Windows had no first part for it yet (" (2- USB HEADSET)"): only the
    # device in the brackets can tell. "Microphone (USB HEADSET)" never matched it, and
    # the set-up said the mic was gone while it was in use
    if name.lstrip().startswith("("):
        same = [e for e in active if e.get("device")
                and _unnumbered(f"({e['device']})") == _unnumbered(name)]
        if len(same) == 1:
            return same[0]["guid"], ""
    # Windows itself, asked now: the registry's copy of a mic's name or state can
    # disagree with what Windows (and so the app's mic list) says. New users' first
    # set-up said it didn't know the mic they had just picked (no-mic-gone)
    live = [{"guid": g, "name": n} for g, n in _windows_mics()]
    for want in dict.fromkeys(n for n in (name, opened) if n):
        exact = [e for e in live if _squash(e["name"]) == _squash(want)]
        if len(exact) == 1:
            log.info("mic found by asking Windows (not in the registry's list)")
            return exact[0]["guid"], ""
    if len(_near(name, active)) > 1:
        return None, "unsure"
    others = [e for e in endpoints if not e["active"]]
    if _near(name, others):
        return None, "off"
    return None, "gone"


def fallback_mic(name: str | None) -> str | None:
    """The mic to set up instead when the picked `name` isn't one Windows knows (none
    picked, an old mic, renamed): Windows' default recording device, the one the board
    records then too. Never a virtual cable (our own sounds fed back in), never `name`
    itself, and None unless Windows has it on now. An unplugged or switched-off mic
    isn't swapped: it's the one meant, and it's back when it's plugged in."""
    try:
        from engine.playback import engine
        other = engine.default_device_name("input")
    except Exception:  # noqa: BLE001 - no audio devices to ask: nothing to fall back on
        log.debug("default mic lookup failed", exc_info=True)
        return None
    if not other or other == name or engine.is_virtual(other):
        return None
    return other if endpoint_for(other) is not None else None


def _twin_lookup(name: str, active: list[dict]) -> tuple[str | None, str] | None:
    """mic_lookup() for a mic whose name another mic has too (a PC's front and back jacks
    on some drivers): the app lists the second copy as "<name> #2" (devicelist.copy_of),
    in the order Windows lists them, so the effect goes on the jack that was picked, not
    whichever of the two the registry happens to list first. None: no twins, look on."""
    from engine.playback.devicelist import copy_of
    base, nth = copy_of(name)
    if nth == 1 and sum(_squash(e["name"]) == _squash(base) for e in active) < 2:
        return None
    twins = [g for g, n in _windows_mics() if _squash(n) == _squash(base)]
    if len(twins) >= nth:
        return twins[nth - 1], ""
    return (None, "off") if nth > 1 else None   # that copy is unplugged right now


def _windows_mics() -> list[tuple[str, str]]:
    """appaudio.capture_mics(): [(endpoint GUID, name)] of the mics Windows has on now
    ([] if it can't be asked)."""
    try:
        from engine.capture import appaudio
        return appaudio.capture_mics() or []
    except Exception:  # noqa: BLE001 - only a last try: the registry's answer stands
        log.debug("asking Windows for its mics failed", exc_info=True)
        return []


def _engine_name(name: str) -> str | None:
    """The name of the recording device the engine opens for the saved `name`."""
    try:
        from engine.playback import engine
        idx = engine.find_device("input", name)
        return None if idx is None else engine.list_name(idx)
    except Exception:  # noqa: BLE001 - no audio devices to ask: the registry's answer stands
        log.debug("engine name lookup failed", exc_info=True)
        return None


def _squash(name: str) -> str:
    """A name with Windows' odd spacing and case ironed out (as engine.find_device)."""
    return " ".join(name.split()).lower()


def _unnumbered(name: str) -> str:
    """_squash(name) without the port number Windows puts in front of a second copy's
    name: "Microphone (2- USB Audio)" -> "microphone (usb audio)"."""
    return re.sub(r"\(\d+-\s*", "(", _squash(name))


def _near(name: str, mics: list[dict]) -> list[dict]:
    n = _squash(name)
    return [e for e in mics if _squash(e["name"]).startswith(n)
            or n.startswith(_squash(e["name"]))]


def _match(name: str, active: list[dict]) -> str | None:
    for e in active:
        if e["name"] == name:
            return e["guid"]
    for e in active:
        if _squash(e["name"]) == _squash(name):
            return e["guid"]
    near = _near(name, active)
    # one mic only: two that start the same (a cut-short name) could be the wrong one
    return near[0]["guid"] if len(near) == 1 else None


def _value(key, name):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


# Windows' Privacy & security > Microphone switches: for the whole PC (HKLM), "Let apps
# access your microphone" and "Let desktop apps access your microphone" (HKCU)
_CONSENT_KEY = (r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
                r"\ConsentStore\microphone")
_CONSENT = ((winreg.HKEY_LOCAL_MACHINE, _CONSENT_KEY), (winreg.HKEY_CURRENT_USER, _CONSENT_KEY),
            (winreg.HKEY_CURRENT_USER, _CONSENT_KEY + r"\NonPackaged"))


def windows_blocks_mic() -> bool:
    """One of Windows' microphone privacy switches is off, so this app gets silence
    from every mic (it still opens). False when it can't tell."""
    for root, path in _CONSENT:
        try:
            with winreg.OpenKey(root, path) as k:
                if str(_value(k, "Value") or "").lower() == "deny":
                    return True
        except OSError:
            continue
    return False


def installed_on() -> list[str]:
    """Endpoint GUIDs the effect is installed on."""
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, ENDPOINTS_KEY)
    except OSError:
        return []
    out = []
    with root:
        i = 0
        while True:
            try:
                out.append(winreg.EnumKey(root, i).lower())
            except OSError:
                break
            i += 1
    return out


def on_another_mic(guid: str) -> bool:
    """The effect is on another mic too, one Windows has on now. Reads only: no admin."""
    others = set(installed_on()) - {guid.lower()}
    return bool(others) and any(e["active"] and e["guid"].lower() in others
                                for e in capture_endpoints())


_status_cache: dict = {}
_status_gen = [0]          # forget_status() bumps it: a refresh started before is dropped
_status_busy: set = set()  # mic names being re-checked on a thread
# One thread kept for the re-checks: starting a new one each time made the window wait
# in Thread.start until Windows had it running (a 2.2.1 freeze)
_status_poll = PollThread("mic-effect-status")
_status_lock = threading.Lock()
_unplugged: dict = {}   # mic name -> unplugged at the last status() check
_sound_only_on: dict = {}   # mic name -> its Bluetooth headset, on for sound only (or None)
_clownfish_on: dict = {}   # mic name -> Clownfish Voice Changer is on it too
_clarity_on: dict = {}   # mic name -> Windows' Voice Clarity is on, so the effect can't run
_enh_off_on: dict = {}   # mic name -> Windows' Audio enhancements are off, so it can't run
_helper_starts: dict = {}   # mic name -> the mic helper there can repair what was found
_worked_on: dict = {}   # mic name -> the endpoint the effect last worked on for it
STATUS_S = 2.0


def forget_status():
    with _status_lock:
        _status_cache.clear()
        _unplugged.clear()
        _sound_only_on.clear()
        _clownfish_on.clear()
        _clarity_on.clear()
        _enh_off_on.clear()
        _helper_starts.clear()
        _status_gen[0] += 1


def status(mic_name: str | None = None) -> str:
    """Where Onion Board stands on the mic called `mic_name` (any mic it's on if None):
      'missing'   not attached to any mic
      'other'     attached, but to another mic
      'wiped'     attached, but Windows (a driver or Windows update) took the effect off,
                  or its DLL file (or that file's registration) is gone, or the mic came
                  back without it under a new id (_new_id)
      'outdated'  attached, but with another version of the effect than this app's
      'ready'     attached and working
    'wiped' and 'outdated' need the one-click repair (attaching again).

    The first answer is worked out at once; after that it's re-checked every STATUS_S
    on a thread, and the last answer comes back meanwhile. The check reads the
    registry and the ring file, and the window asks every second: on a busy disk the
    stat alone froze it for 6 s (1.9.7)."""
    with _status_lock:
        hit = _status_cache.get(mic_name)
        now = time.monotonic()
        if hit and now - hit[0] < STATUS_S:
            return hit[1]
        if hit:
            if mic_name not in _status_busy:
                _status_busy.add(mic_name)
                gen = _status_gen[0]
                _status_poll.run(lambda: _refresh_status(mic_name, gen))
            return hit[1]
        gen = _status_gen[0]
    with micdriver.no_wait():   # (the window's thread asks; the re-check has the answer)
        result = _status(mic_name)
    with _status_lock:
        if gen == _status_gen[0]:
            _status_cache[mic_name] = (time.monotonic(), result)
    return result


def _refresh_status(mic_name: str | None, gen: int):
    try:
        result = _status(mic_name)
    except Exception:  # noqa: BLE001 - keep the last answer; tried again later
        log.warning("couldn't check the mic effect", exc_info=True)
        result = None
    with _status_lock:
        _status_busy.discard(mic_name)
        if gen != _status_gen[0]:
            return
        hit = _status_cache.get(mic_name)
        _status_cache[mic_name] = (time.monotonic(),
                                   result if result is not None else hit[1] if hit else "missing")


def needs_repair(state: str) -> bool:
    """Windows took it off the mic: it has to be put back (one prompt)."""
    return state == "wiped"


def works(state: str) -> bool:
    """On the mic and working. An older copy of the effect ('outdated') still works:
    the update is offered, not forced."""
    return state in ("ready", "outdated")


def unplugged(mic_name: str | None) -> bool:
    """The mic called `mic_name` isn't there right now: unplugged, its headset or Windows
    switched it off, or Windows forgot it (as the last status() for it found: no I/O)."""
    return bool(mic_name) and _unplugged.get(mic_name, False)


def sound_only(mic_name: str | None) -> str | None:
    """The headset's name when the mic called `mic_name` isn't there because it's a
    Bluetooth headset's that Windows has on for sound only, its mic off (as the last
    status() for it found). "Is it plugged in?" is wrong then: it is, and it plays."""
    return _sound_only_on.get(mic_name) if mic_name else None


def clownfish(mic_name: str | None) -> bool:
    """Clownfish Voice Changer's effect is on the mic called `mic_name` beside this one
    (as the last status() for it found: no I/O). It can keep the sounds from others."""
    return bool(mic_name) and _clownfish_on.get(mic_name, False)


def clarity_blocks(mic_name: str | None) -> bool:
    """This effect is on the mic called `mic_name`, and so is Windows' Voice Clarity
    (switched on in Sound settings since the set-up), which keeps it from running (as the
    last status() for it found: no I/O). The set-up, so a repair too, switches it off."""
    return bool(mic_name) and _clarity_on.get(mic_name, False)


def enh_off_blocks(mic_name: str | None) -> bool:
    """This effect is on the mic called `mic_name`, and Windows' Audio enhancements are
    switched off on it (DISABLE_SYSFX), which keeps it from running (as the last status()
    for it found: no I/O). The set-up, so a repair too, switches them back on."""
    return bool(mic_name) and _enh_off_on.get(mic_name, False)


def helper_undoes(mic_name: str | None) -> bool:
    """The mic helper on this PC, also one from an app version before, can undo what
    clarity_blocks, enh_off_blocks or needs_repair found on the mic called `mic_name` and
    get the effect running (michelper.can_start_on, as the last status() for it found: no
    I/O). The first helpers left Voice Clarity on."""
    return bool(mic_name) and _helper_starts.get(mic_name, False)


def _status(mic_name: str | None) -> str:
    on = installed_on()
    if mic_name is None:
        return _best_state(on)
    guid = endpoint_for(mic_name)
    gone = _unplugged[mic_name] = guid is None and _not_here(mic_name)
    _sound_only_on[mic_name] = _sound_only(mic_name) if gone else None
    _clownfish_on[mic_name] = guid is not None and guid in on and clownfish_in(guid)
    clarity = guid is not None and guid in on and voice_clarity_on(guid)
    enh_off = guid is not None and guid in on and enh_off_on(guid)
    if guid is not None and (clarity or enh_off):   # (first: the card is drawn on those two)
        from engine.mic import michelper
        _helper_starts[mic_name] = michelper.can_start_on(guid)
    _clarity_on[mic_name], _enh_off_on[mic_name] = clarity, enh_off
    if not on:
        return "missing"
    state = _state(guid, on)
    if guid is not None:
        if works(state):
            _worked_on[mic_name] = guid
        elif state == "other" and _new_id(mic_name, on):
            state = "wiped"
        if needs_repair(state):
            from engine.mic import michelper
            _helper_starts[mic_name] = michelper.can_start_on(guid)
    return state


def _new_id(mic_name: str, on: list[str]) -> bool:
    """The mic called `mic_name`, which the effect isn't on, is one it worked on: a driver
    put on again (or another USB port) gives a mic a new endpoint, without its effects.
    Only while the old one isn't there and is still in our notes: taken off by the user,
    or two mics with one name, isn't this."""
    old = _worked_on.get(mic_name)
    return old in on and not any(e["guid"] == old and e["active"]
                                 for e in capture_endpoints())


def worked_on(mic_name: str) -> str | None:
    """The endpoint GUID the effect last worked on for this mic (as status() found: no
    I/O). The app keeps it for the next start (remember_worked)."""
    return _worked_on.get(mic_name)


def remember_worked(kept: list):
    """worked_on() of an earlier run: [mic name, endpoint GUID] ([]: none kept)."""
    if len(kept) == 2 and all(isinstance(x, str) for x in kept):
        _worked_on[kept[0]] = kept[1].lower()


def _best_state(on: list[str]) -> str:
    """status() for "any mic it's on": the best answer among the plugged-in mics it's on.
    Windows can give a mic a new endpoint (a USB headset in another port, a driver
    update) and the old one stays listed: judging by the first in the list said "not
    working" while the mic in use was fine."""
    if not on:
        return "missing"
    live = {e["guid"] for e in capture_endpoints() if e["active"]}
    states = [_state(g, on) for g in ([g for g in on if g in live] or on)]
    for best in ("ready", "outdated"):
        if best in states:
            return best
    return states[0]


def _not_here(mic_name: str) -> bool:
    """The mic isn't there: unplugged, switched off, or forgotten by Windows once it was
    pulled out (and nothing the engine can open goes by that name either). Nothing to
    set up or repair until it's back: the card asks whether it's plugged in, no louder."""
    why = mic_lookup(mic_name)[1]
    return why == "off" or why == "gone" and _engine_name(mic_name) is None


def _state(guid: str | None, on: list[str]) -> str:
    """status() for one mic by its endpoint GUID, given installed_on()."""
    if not on:
        return "missing"
    if guid not in on:
        return "other"
    dll = registered_dll()
    # the DLL deleted (a cleaner, an antivirus) or its registration gone: Windows has
    # nothing to load, so sounds stop reaching the mic. Not 'outdated' (which counts as
    # working, so nothing happened): the repair copies it back.
    if not effect_in_place(guid) or modes_gone(guid) or dll is None or not dll.is_file() \
            or not make_ring():
        return "wiped"
    if not (same_dll(dll, bundled_dll()) or still_fine(dll, guid)) \
            or (installed_slot(guid) in (SFX, COMPOSITE_SFX)   # raw streams skip it
                and not stream_only(guid)) \
            or skips_calls(guid) \
            or never_starts_there(guid):
        # (stream_only: the one slot that works on this mic)
        return "outdated"
    return "ready"


def status_on(guid: str) -> str:
    """status() for the mic with endpoint GUID `guid`, worked out now (no cache)."""
    return _state(guid.lower(), installed_on())


def mics(names: Sequence[str] = ()) -> list[dict]:
    """The mics the recovery card offers, each by its endpoint GUID (two mics can share
    a name): every plugged-in one, plus an unplugged one the effect is still on. Never a
    virtual cable's end (CABLE Output): it records our own sounds, so the effect has no
    place on it, unless it's already on one (then it's listed, to take it off).
    {"guid", "name", "active", "state" (as status()), "pa": the name in `names` (the
    app's device list) that is this mic, or None}. Reads the registry: not on the UI
    thread."""
    from engine.playback.devicelist import is_virtual
    on = installed_on()
    found = [e for e in capture_endpoints() if e["guid"] in on or not is_virtual(e["name"])]
    active = [e for e in found if e["active"]]
    pa = {}
    for n in names:
        # a name two plugged-in mics share can't say which it is: neither gets it
        twins = sum(e["name"] == n for e in active) > 1
        guid = None if twins else _match(n, active)
        if guid and guid not in pa:
            pa[guid] = n
    out = []
    for e in found:
        if not e["active"] and e["guid"] not in on:
            continue
        try:
            state = _state(e["guid"], on)
        except OSError:
            state = "unknown"
        out.append({**e, "state": state, "pa": pa.get(e["guid"])})
    out.sort(key=lambda m: (not m["active"], m["name"].lower()))
    return out


def installed_slot(guid: str) -> int | None:
    """The effect slot the effect was put in on this mic (None: not on it)."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{ENDPOINTS_KEY}\{guid}") as k:
            return int(winreg.QueryValueEx(k, "Slot")[0])
    except (OSError, ValueError):
        return None


# a start in the effect's log (obmic.cpp Initialize), not Windows only looking at it for the
# mic's settings page
_START = re.compile(r"initialize: endpoint ([^,\s]*)(?!.*discovery 1)")


def starts(text: str) -> list[str]:
    """The mics (endpoint GUIDs, "" for one it couldn't name) the effect's log `text` says it
    started on, lowercase."""
    return _START.findall(text.lower())


def started_on(guid: str) -> bool:
    """A set-up saw the effect start on this mic itself (micadmin._remember)."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, STARTED_KEY) as k:
            return bool(winreg.QueryValueEx(k, guid.lower())[0])
    except OSError:
        return False


def stream_only(guid: str) -> bool:
    """Windows never started the effect in this mic's endpoint slot, and did in its
    stream slot (micadmin._starts_in_stream_slot): it goes there from now on."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, STREAM_ONLY_KEY) as k:
            return bool(winreg.QueryValueEx(k, guid.lower())[0])
    except OSError:
        return False


def old_slot(guid: str) -> bool:
    """The effect belongs in this mic's old-style slot (LFX): its driver is an old-style one,
    where Windows starts no other (micdriver). Only on a virtual mic, or once the usual slot
    was seen never to start (stream_only): no device's own mic loses a slot that works."""
    return (endpoint_kind(guid) == "virtual" or stream_only(guid)) and micdriver.old_style(guid)


def never_starts_there(guid: str) -> bool:
    """The effect is on this mic in a slot Windows never starts it in (old_slot): a set-up
    again puts it in the one that works."""
    return installed_slot(guid) in (SFX, COMPOSITE_SFX, EFX, COMPOSITE_EFX) and old_slot(guid)


def skips_calls(guid: str) -> bool:
    """The effect is in the mic's stream slot with an older version's list of streams, only
    the default kind: Windows leaves it out of the ones opened as a voice call
    (STREAM_MODES). A set-up again writes the whole list; the driver's own list stays."""
    if installed_slot(guid) not in (SFX, COMPOSITE_SFX):
        return False
    name = MODES_KEY % SFX
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            if _value(k, name) != [MODE_DEFAULT]:
                return False
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{ENDPOINTS_KEY}\{guid}") as k:
            return f"{name}=" in (_value(k, "Before") or [])   # (it had none: that one is ours)
    except OSError:
        return False


def endpoint_wide() -> bool:
    """The effect sits in the mic's endpoint effect: every app recording the mic gets it,
    raw streams too, through one shared copy (so its stream count isn't per app)."""
    return any(installed_slot(g) in ENDPOINT_SLOTS for g in installed_on())


def effect_in_place(guid: str) -> bool:
    """Our effect is still in one of the mic's effect slots (a driver update rewrites
    them, Windows' "Reset sound settings" too)."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            slots = [_value(k, FX % pid) for pid in OUR_SLOTS]
    except OSError:
        return False
    return any(_is_ours(v) for v in slots) \
        or any(_is_eapo(v) for v in slots) and bool(eapo_runs_us(guid))


def modes_gone(guid: str) -> bool:
    """The effect is still in the mic's slot, but the list of streams Windows runs that slot
    for (MODES_KEY, which every set-up leaves there) is gone: Windows then never starts it.
    On a PC with SteelSeries Sonar's mic something took the list out 40 minutes after the
    set-up, the effect stopped that second, and the app still called the mic fine."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            ours = {p for p in OUR_SLOTS if _is_ours(_value(k, FX % p))}
            return bool(ours) and LFX not in ours and not any(
                _value(k, MODES_KEY % (SFX if p in (SFX, COMPOSITE_SFX) else EFX))
                for p in ours)
    except OSError:
        return False


def voice_clarity_on(guid: str) -> bool:
    """Windows' "Voice Clarity" is the mic's audio enhancement: Windows then runs none of
    the mic's own effects, so this one never starts. Reads only: no admin."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\Properties") as k:
            return is_voice_clarity(_value(k, EFFECT_SET), _value(k, EFFECT_SET_NOW))
    except OSError:
        return False


def is_voice_clarity(chosen, now) -> bool:
    """`chosen`, `now`: the mic's EFFECT_SET and EFFECT_SET_NOW values. What was chosen
    counts; nothing chosen, the set Windows uses."""
    if chosen:
        return isinstance(chosen, str) and chosen.upper() == VOICE_CLARITY
    return isinstance(now, bytes) and uuid.UUID(VOICE_CLARITY).bytes_le in now


def clarity_kept(guid: str) -> bool:
    """The mic's own effects are chosen, and Windows runs Voice Clarity all the same: it
    does that when it can't start the mic's own, an effect in their list missing from the
    PC (a test PC did it at every restart). Reads only: no admin."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\Properties") as k:
            return str(_value(k, EFFECT_SET)).upper() == OWN_EFFECTS \
                and is_voice_clarity(None, _value(k, EFFECT_SET_NOW))
    except OSError:
        return False


# where drivers' effects are registered beside HKLM\SOFTWARE\Classes: with their own
# part of the driver (the classes AudioProcessingObject and SoftwareComponent)
_EFFECT_CLASSES = tuple(rf"SYSTEM\CurrentControlSet\Control\Class\{c}" for c in (
    "{5989fce8-9cd0-467d-8a6a-5419e31529d4}", "{5c4c3332-344d-483c-8739-259e934c9cc8}"))


def effect_registered(clsid: str) -> bool:
    """The effect `clsid` is registered on this PC, by an app or by a driver's part. One
    that's only named in a mic's settings can't be started. True when it can't tell."""
    def there(path: str) -> bool:
        try:
            winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path).Close()
        except FileNotFoundError:
            return False
        except OSError:   # (there, but not ours to read)
            pass
        return True
    if there(rf"SOFTWARE\Classes\CLSID\{clsid}"):
        return True
    for base in _EFFECT_CLASSES:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
                parts = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if any(there(rf"{base}\{p}\Classes\CLSID\{clsid}") for p in parts):
            return True
    return False


def list_stops_it(guid: str, slots: Sequence[int] = (COMPOSITE_SFX, COMPOSITE_EFX)) -> bool:
    """An effect list on this mic (in `slots`, the ones this effect joins) can't start as it
    is, so neither can this effect in it: Windows runs a list whole or not at all. One of
    the others in it isn't on this PC, or Windows went back to Voice Clarity
    (clarity_kept). Reads only: no admin."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            lists = [_value(k, FX % p) for p in slots]
    except OSError:
        return False
    others = [c for v in lists if isinstance(v, list) for c in v
              if isinstance(c, str) and c and not _is_ours(c)]
    return bool(others) and (clarity_kept(guid)
                             or any(not effect_registered(c) for c in others))


def proxy_shuts_it(guid: str) -> bool:
    """This effect in the mic's endpoint effect list as it is would shut the mic (or has):
    FX_PROXY is in it, and starts with the processing modes this effect needs. Helpers
    before michelper.PROXY_SINCE leave it in. Reads only: no admin."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            listed, modes = _value(k, FX % COMPOSITE_EFX), _value(k, MODES_KEY % EFX)
    except OSError:
        return False
    effects = [c for c in ([listed] if isinstance(listed, str) else listed or [])
               if isinstance(c, str)]
    return FX_PROXY in (c.upper() for c in effects) \
        and (not modes or any(map(_is_ours, effects)))


def is_enh_off(value) -> bool:
    """A DISABLE_SYSFX registry value means Windows' Audio enhancements are switched off."""
    if isinstance(value, (bytes, bytearray)):
        return any(value)
    if isinstance(value, str):
        s = value.strip("\x00 ")
        return bool(s) and s != "0"
    return bool(value)


def enh_off_on(guid: str) -> bool:
    """Windows' Audio enhancements are switched off on this mic (DISABLE_SYSFX): Windows
    then runs no mic effect on it. Reads only: no admin."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            return is_enh_off(_value(k, DISABLE_SYSFX))
    except OSError:
        return False


def _is_eapo(value) -> bool:
    """An effect slot's value is Equalizer APO's effect."""
    return isinstance(value, str) and value.upper() in EAPO_CLSIDS


def eapo_runs_us(guid: str) -> list[str]:
    """The names of Equalizer APO's notes for this mic that hold this effect (it was put
    on the mic after this one, and runs it): [] if none, or no Equalizer APO."""
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{EAPO_KEY}\{guid}") as k:
            i = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if _is_ours(value):
                    out.append(name)
    except OSError:
        pass
    return out


def _eapo_hand_back(guid: str, original: str) -> bool:
    """Equalizer APO runs this effect on this mic: point its notes at the effect this one
    ran (`original`, "" for none) instead, so it runs that. False if it doesn't run us."""
    names = eapo_runs_us(guid)
    if not names:
        return False
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{EAPO_KEY}\{guid}", 0,
                        winreg.KEY_SET_VALUE) as k:
        for name in names:
            # its slot notes say "none" with a word, its *Child notes with ""
            gone = EAPO_NONE if name.startswith("{") else ""
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, original or gone)
    log.info("%s: Equalizer APO runs the mic's own effect again", guid)
    return True


def without_ours(value):
    """An effect slot's value with this effect taken out: (changed, new value or None
    to delete it). Only our own CLSID goes; every other effect in a list stays."""
    if isinstance(value, list):
        rest = [x for x in value if not (isinstance(x, str) and x.upper() == CLSID)]
        return len(rest) != len(value), (rest or None)
    return (True, None) if _is_ours(value) else (False, value)


def _fx_values(guid: str) -> dict:
    """Every effect-slot value on a mic ({name: value}); {} if it has none."""
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\FxProperties") as k:
            i = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if name.lower().startswith(FX.split(",")[0].lower() + ","):
                    out[name] = value
    except OSError:
        pass
    return out


def clownfish_in(guid: str) -> bool:
    """Clownfish Voice Changer's effect is in one of the mic's slots, or is the one this
    effect took the place of and runs."""
    values = [*_fx_values(guid).values()]
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{ENDPOINTS_KEY}\{guid}") as k:
            values.append(_value(k, "Original"))
    except OSError:
        pass
    return any(isinstance(x, str) and x.upper() == CLOWNFISH
               for v in values for x in (v if isinstance(v, list) else [v]))


def leftovers(guid: str) -> bool:
    """Something of Onion Board's is still on this mic although the notes say it isn't
    (a set-up cut off, notes lost): our CLSID in one of its effect slots, or, with the
    effect on no mic at all, its registration or files. Reads only: no admin."""
    if guid.lower() in installed_on():
        return True   # on it properly: Remove takes it off
    if any(without_ours(v)[0] for v in _fx_values(guid).values()):
        return True
    return not installed_on() and anything_installed()


def _is_ours(value) -> bool:
    """An effect slot's value (one CLSID, or a list of them) holds this effect."""
    vals = value if isinstance(value, list) else [value]
    return any(isinstance(x, str) and x.upper() == CLSID for x in vals)


def registered_dll() -> Path | None:
    """The effect DLL Windows loads (the one registered for our CLSID)."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"SOFTWARE\Classes\CLSID\{CLSID}\InprocServer32") as k:
            v = _value(k, "")
    except OSError:
        return None
    return Path(v) if isinstance(v, str) and v else None


_hashes: dict = {}


def _digest(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _hashes:
        try:
            _hashes[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None
    return _hashes[key]


_FILE_INFO = b"\xbd\x04\xef\xfe\x00\x00\x01\x00"   # VS_FIXEDFILEINFO: its mark and version
_versions: dict = {}


def source_version(dll: Path) -> tuple[int, int] | None:
    """The version in an effect DLL's resource, made from the effect's source
    (build_directmic.effect_version): the same source built by another compiler (or
    signed) has other bytes and the same version. None if it has none."""
    try:
        st = dll.stat()
        key = (str(dll), st.st_size, st.st_mtime_ns)
        if key not in _versions:
            data = dll.read_bytes()
            at = data.rfind(_FILE_INFO)
            _versions[key] = struct.unpack_from("<II", data, at + 8) \
                if 0 <= at <= len(data) - 16 else None
    except OSError:
        return None
    return _versions[key]


# The effect before this app's (2.15.1 to 2.18.0): the same on a mic with one or two inputs.
# On one with more it only ever gives the board the first two (micpick.h). Asking everyone
# to update it would be a Windows prompt and a sound dropout for nothing.
TWO_INPUTS_ONLY = (1 << 16 | 10159, 60449 << 16)


def still_fine(installed: Path, guid: str) -> bool:
    """The older effect on this mic does all this app's own would."""
    a = _digest(installed)
    return (a is not None and installed.stem == f"obmic-{a[:12]}"
            and source_version(installed) == TWO_INPUTS_ONLY and mic_inputs(guid) <= 2)


def mic_inputs(guid: str) -> int:
    """How many inputs Windows opens the mic with; 0 if it doesn't say."""
    from engine.mic.micdiag import DEVICE_FORMAT
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"{CAPTURE_KEY}\{guid}\Properties") as k:
            fmt = _value(k, DEVICE_FORMAT)
    except OSError:
        return 0
    # its kind and size (8 bytes), then a WAVEFORMATEX: its tag, then its channels
    return struct.unpack_from("<H", fmt, 10)[0] if isinstance(fmt, bytes) and len(fmt) >= 24 else 0


def same_effect(a: Path, b: Path) -> bool:
    """Two effect DLLs were built from the same source."""
    have = source_version(a)
    return have is not None and have == source_version(b)


def same_dll(installed: Path | None, ours: Path) -> bool:
    """The installed effect is this app's own: the same bytes, or the same source built
    another way (2.16.0's came from another compiler than 2.15.1's and 2.17.0's, and each
    of those updates called the effect old and stopped the repair by itself). An app
    without one of its own (a build from source that never built it) can't tell, and
    takes what's there."""
    if not ours.is_file():
        return installed is not None and installed.is_file()
    if installed is None:
        return False
    a = _digest(installed)
    if a is None:
        return False
    # (its name has its own bytes in it, _put_on: a damaged one isn't taken for a good one)
    return a == _digest(ours) \
        or installed.stem == f"obmic-{a[:12]}" and same_effect(installed, ours)



def anything_installed() -> bool:
    return bool(installed_on()) or registered_dll() is not None \
        or any(d.exists() for d in (install_dir(), *_old_install_dirs()))
