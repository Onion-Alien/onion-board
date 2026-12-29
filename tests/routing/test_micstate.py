"""Windows' microphone privacy switches, read from a fake registry (micstate.windows_blocks_mic)."""
import pytest

from engine.mic import micstate


class _Key:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.parametrize("values, blocked", [
    ({}, False),                                     # no such keys: can't tell
    ({"pc": "Allow", "apps": "Allow", "desktop": "Allow"}, False),
    ({"pc": "Deny", "apps": "Allow", "desktop": "Allow"}, True),
    ({"apps": "Deny"}, True),
    ({"pc": "Allow", "apps": "Allow", "desktop": "Deny"}, True)])
def test_any_switch_off_blocks_the_mic(monkeypatch, values, blocked):
    where = {micstate._CONSENT[0]: "pc", micstate._CONSENT[1]: "apps",
             micstate._CONSENT[2]: "desktop"}

    def open_key(root, path):
        name = where[(root, path)]
        if name not in values:
            raise FileNotFoundError(path)
        return _Key(values[name])
    monkeypatch.setattr(micstate.winreg, "OpenKey", open_key)
    monkeypatch.setattr(micstate, "_value", lambda k, name: k.value)
    assert micstate.windows_blocks_mic() is blocked


OLD, NEW = "{9ab2e216-0000-0000-0000-000000000000}", "{ba57e934-0000-0000-0000-000000000000}"


def _two_endpoints(monkeypatch, states, live):
    """The effect listed on two endpoints: Windows gave the headset a new one and the
    old, dead one (it sorts first) is still there."""
    micstate.forget_status()
    monkeypatch.setattr(micstate, "installed_on", lambda: [OLD, NEW])
    monkeypatch.setattr(micstate, "capture_endpoints", lambda: [
        {"guid": g, "name": "Headset Microphone", "active": g in live} for g in (OLD, NEW)])
    monkeypatch.setattr(micstate, "_state", lambda guid, on: states[guid])


def test_any_mic_status_skips_a_dead_endpoint_listed_first(monkeypatch):
    _two_endpoints(monkeypatch, {OLD: "wiped", NEW: "ready"}, live={NEW})
    assert micstate.status() == "ready"
    micstate.forget_status()


def test_any_mic_status_ignores_a_dead_endpoint_that_looks_fine(monkeypatch):
    _two_endpoints(monkeypatch, {OLD: "ready", NEW: "wiped"}, live={NEW})
    assert micstate.status() == "wiped"
    micstate.forget_status()


def test_any_mic_status_picks_the_best_live_one(monkeypatch):
    _two_endpoints(monkeypatch, {OLD: "wiped", NEW: "outdated"}, live={OLD, NEW})
    assert micstate.status() == "outdated"
    micstate.forget_status()


def test_sounds_go_to_the_mic_after_the_headset_got_a_new_endpoint(monkeypatch):
    """The main output is the mic effect, not nothing ("Something went wrong sending
    into your mic" while Discord heard the voice but no sounds)."""
    from types import SimpleNamespace

    from engine.mic import directmic
    from soundboard.features.routing.routecontrol import RouteControl

    _two_endpoints(monkeypatch, {OLD: "wiped", NEW: "ready"}, live={NEW})
    cfg = SimpleNamespace(route="mic", mic_device=None, mon_device="Headphones")
    mic = SimpleNamespace(effect_not_run=lambda: False)
    route = SimpleNamespace(mw=SimpleNamespace(cfg=cfg, micctl=mic),
                            _spare_cable_out=lambda: None)
    assert RouteControl._main_name(route) == directmic.DEVICE
    micstate.forget_status()


@pytest.mark.parametrize("slots, original, there", [
    ({}, None, False),
    ({"fx,13": [micstate.CLSID], "fx,15": ["{X}"]}, "{X}", False),
    ({"fx,14": ["{X}", micstate.CLOWNFISH]}, None, True),         # in a driver's effect list
    ({"fx,2": micstate.CLOWNFISH.lower()}, None, True),           # alone in an old-style slot
    ({"fx,5": micstate.CLSID, "fx,6": b"\x01"}, micstate.CLOWNFISH, True)])   # this one runs it
def test_clownfish_is_found_on_the_mic(monkeypatch, slots, original, there):
    """Clownfish Voice Changer's effect on a mic this one is on: noted with its status.
    On a mic this one isn't on, it's nobody's business."""
    monkeypatch.setattr(micstate, "_fx_values", lambda guid: slots)
    for look in ("voice_clarity_on", "enh_off_on"):   # (not what this is about)
        monkeypatch.setattr(micstate, look, lambda guid: False)
    monkeypatch.setattr(micstate.winreg, "OpenKey", lambda root, path: _Key(original))
    monkeypatch.setattr(micstate, "_value", lambda k, name: k.value)
    monkeypatch.setattr(micstate, "endpoint_for", lambda name: NEW)
    monkeypatch.setattr(micstate, "_state", lambda guid, on: "ready")
    monkeypatch.setattr(micstate, "installed_on", lambda: [NEW])
    micstate.forget_status()
    micstate.status("My mic")
    assert micstate.clownfish("My mic") is there
    assert not micstate.clownfish("Another mic") and not micstate.clownfish(None)
    monkeypatch.setattr(micstate, "installed_on", lambda: [])
    micstate.forget_status()
    assert not micstate.clownfish("My mic")
    micstate.status("My mic")
    assert not micstate.clownfish("My mic")
    micstate.forget_status()


def test_voice_clarity_on_the_effects_mic_is_noted(monkeypatch):
    """Windows' Voice Clarity on a mic this effect is on: noted with its status, like
    Clownfish. Not on a mic the effect isn't on (the set-up switches it off anyway)."""
    monkeypatch.setattr(micstate, "clownfish_in", lambda guid: False)
    monkeypatch.setattr(micstate, "endpoint_for", lambda name: NEW)
    monkeypatch.setattr(micstate, "_state", lambda guid, on: "ready")
    monkeypatch.setattr(micstate, "voice_clarity_on", lambda guid: guid == NEW)
    for on in ([NEW], [OLD], []):
        monkeypatch.setattr(micstate, "installed_on", lambda on=on: on)
        micstate.forget_status()
        assert not micstate.clarity_blocks("My mic")
        micstate.status("My mic")
        assert micstate.clarity_blocks("My mic") is (on == [NEW])
        assert not micstate.clarity_blocks(None)
    micstate.forget_status()


class _Keys:
    """winreg over {path: {name: value}}, for the looks that only read."""
    HKEY_LOCAL_MACHINE = None

    def __init__(self, keys):
        self.keys = {k.lower(): v for k, v in keys.items()}

    def OpenKey(self, root, path):
        path = path.lower()
        if not any(k == path or k.startswith(path + "\\") for k in self.keys):
            raise FileNotFoundError(path)
        return _Opened(self, path)

    def _parts(self, k):
        cut = len(k.path) + 1
        return sorted({p[cut:].partition("\\")[0] for p in self.keys
                       if p.startswith(k.path + "\\")})

    def QueryInfoKey(self, k):
        return len(self._parts(k)), 0, 0

    def EnumKey(self, k, i):
        return self._parts(k)[i]

    def QueryValueEx(self, k, name):
        try:
            return self.keys.get(k.path, {})[name], 1
        except KeyError:
            raise FileNotFoundError(name) from None


class _Opened:
    def __init__(self, reg, path):
        self.reg, self.path = reg, path

    def Close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@pytest.mark.parametrize("driver, now, stops", [
    ("{APP}", "own", False),        # registered by an app
    ("{PART}", "own", False),       # ...or with a driver's own part, as Voice Clarity's is
    ("{GONE}", "own", True),        # only named in the mic's settings
    ("{APP}", "clarity", True),     # Windows went back to Voice Clarity by itself
    (None, "clarity", False)])      # nobody beside this effect
def test_a_list_windows_cant_start(monkeypatch, driver, now, stops):
    """Shown on a test PC: with an effect in the list that isn't on the PC, Windows starts
    none of it, and with nothing left it uses Voice Clarity though it was switched off."""
    import uuid
    from engine.mic import micbase
    mic = rf"{micstate.CAPTURE_KEY}\{NEW}"
    used = micbase.VOICE_CLARITY if now == "clarity" else micbase.OWN_EFFECTS
    monkeypatch.setattr(micstate, "winreg", _Keys({
        mic + r"\Properties": {micbase.EFFECT_SET: micbase.OWN_EFFECTS,
                               micbase.EFFECT_SET_NOW: b"A" * 8 + uuid.UUID(used).bytes_le},
        mic + r"\FxProperties": {micbase.FX % 15: [micbase.CLSID, *([driver] if driver else [])]},
        r"SOFTWARE\Classes\CLSID\{APP}": {},
        micstate._EFFECT_CLASSES[0] + r"\0003\Classes\CLSID\{PART}": {}}))
    assert micstate.clarity_kept(NEW) is (now == "clarity")
    assert not micstate.voice_clarity_on(NEW)   # (it isn't chosen: a repair by itself
    #                                              every launch wouldn't change it)
    assert micstate.list_stops_it(NEW) is stops
    assert not micstate.list_stops_it(NEW, (13,)) and not micstate.list_stops_it(OLD)


@pytest.mark.parametrize("listed, modes, shuts", [
    (["{PROXY}"], False, True), ("{PROXY}", False, True),   # as the driver has it
    ([micstate.CLSID, "{PROXY}"], True, True),              # as an older set-up left it
    (["{PROXY}"], True, False), ([micstate.CLSID], True, False),
    (["{X}"], False, False), (None, False, False), (b"\x01", False, False)])
def test_a_hands_free_mic_an_older_helper_would_shut(monkeypatch, listed, modes, shuts):
    from engine.mic import micbase
    if isinstance(listed, list):
        listed = [c.replace("{PROXY}", micbase.FX_PROXY.lower()) for c in listed]
    elif isinstance(listed, str):
        listed = micbase.FX_PROXY
    values = {} if listed is None else {micbase.FX % 15: listed}
    if modes:
        values[micbase.MODES_KEY % 7] = [micbase.MODE_DEFAULT]
    monkeypatch.setattr(micstate, "winreg", _Keys({
        rf"{micstate.CAPTURE_KEY}\{NEW}\FxProperties": values}))
    assert micstate.proxy_shuts_it(NEW) is shuts and not micstate.proxy_shuts_it(OLD)


@pytest.mark.parametrize("helper, clarity, enh_off, undoes", [
    (57, True, False, False),    # from before helpers switched Voice Clarity off
    (58, True, False, True), (57, False, True, True), (0, True, False, False),
    (58, False, False, False)])  # nothing to undo
def test_whether_the_helper_there_can_undo_it_is_noted(monkeypatch, tmp_path, helper,
                                                       clarity, enh_off, undoes):
    """An app update leaves the mic helper from the version before: the app's own repair
    uses it where it can get the effect running, with the status that found the setting."""
    from engine.mic import michelper
    monkeypatch.setattr(michelper, "helper_dir", lambda: tmp_path)
    if helper:
        (tmp_path / michelper.STAMP).write_text(f"{helper} {'ab' * 32}")
    monkeypatch.setattr(micstate, "clownfish_in", lambda guid: False)
    monkeypatch.setattr(micstate, "endpoint_for", lambda name: NEW)
    monkeypatch.setattr(micstate, "_state", lambda guid, on: "ready")
    monkeypatch.setattr(micstate, "installed_on", lambda: [NEW])
    monkeypatch.setattr(micstate, "voice_clarity_on", lambda guid: clarity)
    monkeypatch.setattr(micstate, "enh_off_on", lambda guid: enh_off)
    for other in ("skips_calls", "list_stops_it", "on_another_mic"):
        monkeypatch.setattr(micstate, other, lambda guid: False)
    micstate.forget_status()
    assert not micstate.helper_undoes("My mic")
    micstate.status("My mic")
    assert micstate.helper_undoes("My mic") is undoes and not micstate.helper_undoes(None)
    micstate.forget_status()
    assert not micstate.helper_undoes("My mic")


@pytest.mark.parametrize("helper, clarity, repairs", [
    (57, True, False), (58, True, True), (57, False, True)])
@pytest.mark.parametrize("new_id", [False, True])
def test_whether_the_helper_there_can_put_it_back_is_noted(monkeypatch, tmp_path, helper,
                                                           clarity, repairs, new_id):
    """Windows took the effect off the mic, or gave the mic a new id without it: whether
    the helper there can put it back so that it runs comes with that answer."""
    from engine.mic import michelper
    monkeypatch.setattr(michelper, "helper_dir", lambda: tmp_path)
    (tmp_path / michelper.STAMP).write_text(f"{helper} {'ab' * 32}")
    monkeypatch.setattr(micstate, "clownfish_in", lambda guid: False)
    monkeypatch.setattr(micstate, "endpoint_for", lambda name: NEW)
    monkeypatch.setattr(micstate, "_state", lambda guid, on: "other" if new_id else "wiped")
    monkeypatch.setattr(micstate, "_new_id", lambda name, on: new_id)
    monkeypatch.setattr(micstate, "installed_on", lambda: [OLD if new_id else NEW])
    monkeypatch.setattr(micstate, "voice_clarity_on", lambda guid: clarity)
    for other in ("enh_off_on", "skips_calls", "list_stops_it", "on_another_mic"):
        monkeypatch.setattr(micstate, other, lambda guid: False)
    micstate.forget_status()
    assert micstate.status("My mic") == "wiped"
    assert micstate.helper_undoes("My mic") is repairs
    micstate.forget_status()


def test_enh_off_on_the_effects_mic_is_noted(monkeypatch):
    """Windows' Audio enhancements switched off (DISABLE_SYSFX) on the effect's mic:
    noted with its status, handling int, str and binary values safely."""
    for raw, want in ((0, False), (1, True), ("0", False), ("1", True),
                      ("0\x00", False), (" 0 ", False), ("1\x00", True),
                      (b"\x00\x00\x00\x00", False), (b"\x01\x00\x00\x00", True),
                      (None, False)):
        assert micstate.is_enh_off(raw) is want
    monkeypatch.setattr(micstate, "clownfish_in", lambda guid: False)
    monkeypatch.setattr(micstate, "voice_clarity_on", lambda guid: False)
    monkeypatch.setattr(micstate, "endpoint_for", lambda name: NEW)
    monkeypatch.setattr(micstate, "_state", lambda guid, on: "ready")
    monkeypatch.setattr(micstate, "enh_off_on", lambda guid: guid == NEW)
    for on in ([NEW], [OLD], []):
        monkeypatch.setattr(micstate, "installed_on", lambda on=on: on)
        micstate.forget_status()
        assert not micstate.enh_off_blocks("My mic")
        micstate.status("My mic")
        assert micstate.enh_off_blocks("My mic") is (on == [NEW])
        assert not micstate.enh_off_blocks(None)
    micstate.forget_status()
