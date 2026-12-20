"""Reading Discord's own voice settings (soundboard.features.setup.discordcfg) from a fake LevelDB
folder, and what counts as a problem on the mic vs the virtual cable."""
import json

from soundboard.features.setup import discordcfg as dc

DEFAULTS = {"mode": "VOICE_ACTIVITY", "echoCancellation": True, "noiseSuppression": False,
            "automaticGainControl": True, "noiseCancellation": True,
            "bypassSystemInputProcessing": False, "activeInputProfile": "VOICE_ISOLATION",
            "inputDeviceId": "default",
            "modeOptions": {"vadUseKrisp": False, "autoThreshold": False}}


def store(**over) -> bytes:
    d = dict(DEFAULTS, **over)
    return (b"\x01_https://discord.com\x00\x01MediaEngineStore\xcd*\x01"
            + json.dumps({"default": d, "stream": {}}, separators=(",", ":")).encode())


def folder(client="discord"):
    f = dc._appdata() / client / "Local Storage" / "leveldb"
    f.mkdir(parents=True, exist_ok=True)
    return f


def test_nothing_installed_reads_nothing():
    assert dc.read() == []
    assert dc.signature() == ()


def test_the_newest_write_wins():
    """Discord appends to the .log; the last store in it is the current one, and the
    .log is newer than any table."""
    f = folder()
    (f / "000010.ldb").write_bytes(b"junk" + store(activeInputProfile="STUDIO") + b"junk")
    (f / "000012.log").write_bytes(store() + b"\x00garbage" + store(
        activeInputProfile="CUSTOM", noiseCancellation=False, echoCancellation=False,
        automaticGainControl=False))
    s, = dc.read()
    assert (s.client, s.profile, s.krisp, s.echo, s.agc) == ("Discord", "CUSTOM", False,
                                                           False, False)
    assert s.problems(on_mic=True) == []


def test_a_cut_off_store_falls_back_to_the_one_before():
    f = folder()
    good = store(activeInputProfile="STUDIO")
    (f / "000012.log").write_bytes(good + store()[:60])   # the last write cut short
    s, = dc.read()
    assert s.profile == "STUDIO"


def test_a_folder_with_no_store_is_unknown():
    (folder() / "000003.log").write_bytes(b"\x00\x01nothing here")
    assert dc.read() == []


def test_studio_and_bypass_skip_the_mic_but_suit_the_cable():
    s = dc.parse({"default": dict(DEFAULTS, activeInputProfile="STUDIO")})
    assert s.problems(on_mic=True) == [dc.STUDIO]
    assert s.problems(on_mic=False) == []
    s = dc.parse({"default": dict(DEFAULTS, activeInputProfile="CUSTOM",
                                  bypassSystemInputProcessing=True, noiseCancellation=False,
                                  echoCancellation=False, automaticGainControl=False)})
    assert s.problems(on_mic=True) == [dc.BYPASS]
    assert s.problems(on_mic=False) == []


def test_discords_defaults_are_all_problems():
    """A fresh Discord: Voice Isolation (Krisp); its Custom defaults keep Krisp, echo
    cancellation and gain control on."""
    assert dc.parse({"default": DEFAULTS}).problems(True) == [dc.ISOLATION]
    s = dc.parse({"default": dict(DEFAULTS, activeInputProfile="CUSTOM")})
    assert s.problems(True, headphones=True) == [dc.KRISP, dc.ECHO, dc.AGC]
    s = dc.parse({"default": {}})   # an older Discord that wrote none of the keys
    assert s.profile == "" and s.problems(True, headphones=True) == [
        dc.VAD, dc.KRISP, dc.ECHO, dc.AGC]
    s = dc.parse({"default": dict(DEFAULTS, activeInputProfile="CUSTOM",
                                  noiseCancellation=False, noiseSuppression=True)})
    assert s.problems(True, headphones=True) == [dc.SUPPRESSION, dc.ECHO, dc.AGC]


def test_echo_cancellation_is_only_a_problem_on_headphones():
    """On speakers it keeps what the PC plays out of the mic: never one to turn off."""
    s = dc.parse({"default": dict(DEFAULTS, activeInputProfile="CUSTOM")})
    assert s.problems(True) == [dc.KRISP, dc.AGC]
    assert s.problems(True, headphones=False) == [dc.KRISP, dc.AGC]


def test_odd_values_fall_back_to_discords_defaults():
    s = dc.parse({"default": {"echoCancellation": "yes", "activeInputProfile": None,
                              "noiseCancellation": 0}})
    assert s.echo is True and s.krisp is True and s.profile == ""


def test_several_clients_most_recently_changed_first():
    import os
    import time
    (folder("discord") / "000001.log").write_bytes(store())
    (folder("discordcanary") / "000001.log").write_bytes(store(activeInputProfile="CUSTOM"))
    old = time.time() - 3600
    os.utime(folder("discord") / "000001.log", (old, old))
    got = dc.read()
    assert [s.client for s in got] == ["Discord Canary", "Discord"]
    assert len(dc.signature()) == 2


def test_advanced_voice_activity_cuts_sounds_in_calls():
    s = dc.parse({"default": dict(DEFAULTS, activeInputProfile="CUSTOM", noiseCancellation=False,
                                  echoCancellation=False, automaticGainControl=False,
                                  modeOptions={"vadUseKrisp": True})})
    assert s.problems(True) == [dc.VAD] and s.problems(False) == [dc.VAD]
    s = dc.parse({"default": dict(DEFAULTS, mode="PUSH_TO_TALK", activeInputProfile="CUSTOM",
                                  noiseCancellation=False, echoCancellation=False,
                                  automaticGainControl=False, modeOptions={"vadUseKrisp": True})})
    assert s.problems(True) == []


def test_automatic_sensitivity_cuts_sounds_in_calls():
    """Measured in a real call: 32 % of a high song cut with it on, 0 % with it off."""
    clean = dict(DEFAULTS, activeInputProfile="CUSTOM", noiseCancellation=False,
                 echoCancellation=False, automaticGainControl=False)
    s = dc.parse({"default": dict(clean, modeOptions={"vadUseKrisp": False,
                                                      "autoThreshold": True})})
    assert s.problems(True) == [dc.AUTO] and s.problems(False) == [dc.AUTO]
    s = dc.parse({"default": dict(clean, modeOptions={"vadUseKrisp": False})})
    assert s.problems(True) == [dc.AUTO]     # Discord's default is on
    s = dc.parse({"default": dict(clean, mode="PUSH_TO_TALK",
                                  modeOptions={"vadUseKrisp": False, "autoThreshold": True})})
    assert s.problems(True) == []
    s = dc.parse({"default": dict(clean, modeOptions={"vadUseKrisp": True,
                                                      "autoThreshold": True})})
    assert s.problems(True) == [dc.VAD]     # one fix at a time: Advanced first


def test_snappy_round_trip():
    # literal "abcd" then a copy of 8 bytes at offset 4 (overlapping): "abcdabcdabcd"
    packed = bytes([12, 3 << 2]) + b"abcd" + bytes([((8 - 4) << 2) | 1, 4])
    assert dc.unsnappy(packed) == b"abcdabcdabcd"
