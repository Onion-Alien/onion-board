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


def _old_unsnappy(b: bytes) -> bytes:
    """The plain copy-by-copy reader, to check the one-buffer one against."""
    n, i = dc._varint(b, 0)
    out = bytearray()
    while i < len(b):
        tag, i = b[i], i + 1
        if tag & 3 == 0:
            ln = tag >> 2
            if ln >= 60:
                ln, i = int.from_bytes(b[i:i + ln - 59], "little"), i + ln - 59
            out += b[i:i + ln + 1]
            i += ln + 1
            continue
        if tag & 3 == 1:
            ln, off, i = ((tag >> 2) & 7) + 4, ((tag >> 5) << 8) | b[i], i + 1
        else:
            ln, off, i = (tag >> 2) + 1, int.from_bytes(b[i:i + 2], "little"), i + 2
        for _ in range(ln):
            out.append(out[-off])
    assert len(out) == n
    return bytes(out)


def _varint_bytes(n: int) -> bytes:
    out = bytearray()
    while n >= 0x80:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    return bytes(out + bytes([n]))


def test_snappy_copies_of_every_kind_match_byte_by_byte():
    """Long literals (a length in the next bytes), copies far back and overlapping
    ones of every stride: what a real table block holds."""
    import random
    rnd = random.Random(7)
    body, size = bytearray(), 0
    for _ in range(400):
        if size < 70 or rnd.random() < 0.3:
            lit = bytes(rnd.randrange(256) for _ in range(rnd.choice((3, 59, 61, 300))))
            ln = len(lit) - 1
            head = bytes([ln << 2]) if ln < 60 else bytes([61 << 2]) + ln.to_bytes(2, "little")
            body += head + lit
            size += len(lit)
        else:
            ln, off = rnd.randrange(1, 65), rnd.choice((1, 2, 3, 7, 64, rnd.randrange(1, size)))
            body += bytes([(ln - 1) << 2 | 2]) + off.to_bytes(2, "little")
            size += ln
    packed = _varint_bytes(size) + bytes(body)
    assert dc.unsnappy(packed) == _old_unsnappy(packed)


def test_broken_snappy_is_refused_not_grown():
    import pytest
    with pytest.raises(ValueError):   # a length no data this short can hold
        dc.unsnappy(_varint_bytes(1 << 40) + b"\x00a")
    with pytest.raises(ValueError):   # a literal running past the end
        dc.unsnappy(bytes([12, 9 << 2]) + b"abcd")
    with pytest.raises(ValueError):   # a copy from before the start
        dc.unsnappy(bytes([12, 0]) + b"a" + bytes([((8 - 4) << 2) | 1, 4]))


def test_a_table_read_once_is_not_read_again(monkeypatch):
    """Each check read every table again, only to find it parsed before: a few MB
    each time, on a PC that was already short of memory."""
    f = folder() / "000005.ldb"
    f.write_bytes(b"not a table" * 1000)
    reads = []
    real = type(f).read_bytes

    def counted(self):
        reads.append(self.name)
        return real(self)
    monkeypatch.setattr(type(f), "read_bytes", counted)
    assert dc.read() == [] and dc.read() == []
    assert reads == ["000005.ldb"]


class _Clock:
    """Time as the decoder sees it: each look at the clock is `step` s later, and a pause
    takes as long as it's asked to. No real waiting, so nothing here depends on the PC."""

    def __init__(self, monkeypatch, step):
        self.now, self.step, self.slept = 0.0, step, []
        monkeypatch.setattr("time.perf_counter", self.look)
        monkeypatch.setattr("time.sleep", self.sleep)

    def look(self):
        self.now += self.step
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def _many_tags(n: int) -> bytes:
    """A packed block of n one-byte literals."""
    return _varint_bytes(n) + b"\x00a" * n


def test_decoding_a_big_table_lets_the_window_in(monkeypatch):
    """The loop kept Python's lock but for a moment at a time, and the window's every
    small step waited for it: seconds in all on a slow PC."""
    n = 20_000
    packed = _many_tags(n)
    clock = _Clock(monkeypatch, 0.002)   # a slow PC: every look finds 2 ms of work done
    assert dc.unsnappy(packed) == b"a" * n
    assert len(clock.slept) >= n // 1000   # often: never thousands of steps in one go
    assert all(0.002 <= s <= 0.01 for s in clock.slept)   # as long as the work, capped


def test_a_big_log_lets_the_window_in_too(monkeypatch):
    framed = (b"\0" * 4 + (1).to_bytes(2, "little") + b"\x01" + b"a") * 4000   # 8 B each
    clock = _Clock(monkeypatch, 0.002)
    assert dc._unframed(framed) == b"a" * 4000
    assert len(clock.slept) >= 4


def test_many_small_blocks_let_the_window_in_too(monkeypatch):
    """Each block is too short for a pause of its own; hundreds in a row aren't."""
    body, index = bytearray(), bytearray()
    for _ in range(50):
        packed = _many_tags(10)
        value = _varint_bytes(len(body)) + _varint_bytes(len(packed))
        index += bytes([0, 1, len(value)]) + b"k" + value
        body += packed + b"\x01"
    index += (0).to_bytes(4, "little") + (1).to_bytes(4, "little")
    foot = b"\0\0" + _varint_bytes(len(body)) + _varint_bytes(len(index))
    data = (bytes(body) + bytes(index) + b"\0" + foot.ljust(40, b"\0")
            + bytes.fromhex("57fb808b247547db"))
    clock = _Clock(monkeypatch, 0.0004)
    assert dc.table_blocks(data) == [b"a" * 10] * 50
    assert len(clock.slept) >= 5


def test_a_small_block_is_read_without_a_pause(monkeypatch):
    clock = _Clock(monkeypatch, 0.0)
    assert dc.unsnappy(_many_tags(2000)) == b"a" * 2000
    assert clock.slept == []


KEY = b"_https://discord.com\x00\x01MediaEngineStore"


def _value(profile: str) -> bytes:
    return b"\x01" + json.dumps({"default": dict(DEFAULTS, activeInputProfile=profile)},
                                separators=(",", ":")).encode()


def _table(*blocks) -> bytes:
    """A LevelDB table: each block a list of (key, sequence number, value; None: deleted),
    in the order LevelDB sorts them, keys cut to what differs from the one before."""
    def entries(rows):
        out, prev = bytearray(), b""
        for key, value in rows:
            shared = 0
            while shared < min(len(key), len(prev)) and key[shared] == prev[shared]:
                shared += 1
            out += (_varint_bytes(shared) + _varint_bytes(len(key) - shared)
                    + _varint_bytes(len(value)) + key[shared:] + value)
            prev = key
        return bytes(out) + (0).to_bytes(4, "little") + (1).to_bytes(4, "little")

    def internal(key, seq, value):
        return key + (seq << 8 | (value is not None)).to_bytes(8, "little")
    body, index = bytearray(), bytearray()
    for rows in blocks:
        blk = entries([(internal(k, s, v), v or b"") for k, s, v in rows])
        where = _varint_bytes(len(body)) + _varint_bytes(len(blk))
        last = internal(*rows[-1])
        index += bytes([0]) + _varint_bytes(len(last)) + bytes([len(where)]) + last + where
        body += blk + b"\0" * 5   # not packed, and its checksum
    index += (0).to_bytes(4, "little") + (1).to_bytes(4, "little")
    foot = b"\0\0" + _varint_bytes(len(body)) + _varint_bytes(len(index))
    return (bytes(body + index) + b"\0" * 5 + foot.ljust(40, b"\0")
            + bytes.fromhex("57fb808b247547db"))


def _profile(*blocks) -> str | None:
    dc._TABLES.clear()
    (folder() / "000005.ldb").write_bytes(_table(*blocks))
    got = dc.read()
    return got[0].profile if got else None


def test_a_table_holds_the_newest_version_first():
    """LevelDB sorts one key's versions newest first, the other way round from its log:
    taking the last one gave the settings from before the change."""
    new, old = (KEY, 30, _value("CUSTOM")), (KEY, 20, _value("STUDIO"))
    assert _profile([new, old]) == "CUSTOM"
    assert _profile([(b"A", 5, b"x"), new], [old, (KEY, 10, _value("STUDIO"))],
                    [(KEY + b"Z", 40, b"y")]) == "CUSTOM"   # on into the next block


def test_a_deleted_store_in_a_table_is_not_read():
    gone, old = (KEY, 30, None), (KEY, 20, _value("STUDIO"))
    assert _profile([gone, old]) is None
    assert _profile([gone], [old]) is None
    assert _profile([(KEY, 30, _value("CUSTOM")), (KEY, 25, None), old]) == "CUSTOM"


def test_the_same_store_under_two_addresses_the_last_written_wins():
    other = b"_https://old.example\x00\x01MediaEngineStore"   # sorted after KEY
    assert _profile([(KEY, 30, _value("CUSTOM")), (other, 20, _value("STUDIO"))]) == "CUSTOM"
    assert _profile([(KEY, 20, _value("STUDIO")), (other, 30, _value("CUSTOM"))]) == "CUSTOM"
    assert _profile([(KEY, 30, None), (other, 20, _value("STUDIO"))]) == "STUDIO"
