"""Putting Discord back the way you talk on quit (soundboard.features.setup.discordtalk):
LevelDB's log format, the write into a fake Discord folder (never the real one: conftest),
what's put back and when nothing is touched, and the board remembering how you talk."""
import json
import struct

import pytest

from soundboard.features.setup import discordcfg as dc
from soundboard.features.setup import discordtalk as dt
from test_mainwindow import window  # noqa: F401 - the real window, offscreen

START_HELPER = dt.start_helper   # the real one (conftest swaps it out)

SOUND = {"activeInputProfile": "CUSTOM", "noiseCancellation": False,
         "echoCancellation": False, "automaticGainControl": False,
         "bypassSystemInputProcessing": False, "inputDeviceId": "default",
         "modeOptions": {"vadUseKrisp": False, "autoThreshold": False, "threshold": -50}}


def make_db(default: dict, client="discord", seq=500, manifest_seq=900, extra=b""):
    """A Discord settings folder: CURRENT, a MANIFEST whose edit records `manifest_seq`,
    and a log holding a put of the store at `seq` (plus `extra` bytes)."""
    f = dc._appdata() / client / "Local Storage" / "leveldb"
    f.mkdir(parents=True, exist_ok=True)
    (f / "CURRENT").write_text("MANIFEST-000002\n", "ascii")
    edit = (b"\x01" + dt._put_varint(26) + b"leveldb.BytewiseComparator"
            + b"\x02\x03" + b"\x03\x05" + b"\x04" + dt._put_varint(manifest_seq))
    (f / "MANIFEST-000002").write_bytes(dt.frame(edit, 0))
    value = dt.encode_value(json.dumps({"default": default, "stream": {}}, separators=(",", ":")))
    (f / "000003.log").write_bytes(dt.frame(dt.batch_put(seq, dt.KEY, value), 0) + extra)
    (f / "LOCK").write_bytes(b"")
    return f


def settings(client="discord", name="Discord"):
    return dc.read_client(client, name)


# ---------------------------------------------------------------- the log format

def test_crc32c_known_answer():
    assert dt.crc32c(b"123456789") == 0xE3069283


@pytest.mark.parametrize("offset", [0, 100, dt.BLOCK - 7, dt.BLOCK - 3, dt.BLOCK - 20])
@pytest.mark.parametrize("size", [10, 40_000, 100_000])
def test_frames_read_back_across_block_edges(offset, size):
    data = dt.frame(b"a" * (offset - dt.HEADER), 0) if offset else b""
    assert len(data) == offset
    rec = bytes(range(256)) * (size // 256) + b"!"
    data += dt.frame(rec, len(data))
    got = dt.read_records(data)
    assert got is not None and got[-1] == rec


def test_a_damaged_log_reads_as_none():
    data = bytearray(dt.frame(b"hello world", 0))
    data[-1] ^= 1
    assert dt.read_records(bytes(data)) is None
    assert dt.read_records(dt.frame(b"x" * 50, 0)[:-5]) is None   # cut off


def test_batch_value_round_trip():
    v = dt.encode_value('{"a":"Mikrofon (Ünïcode ✓)"}')
    assert v[:1] == b"\x00"   # not Latin-1: UTF-16
    assert dt.decode_value(dt.batch_value(dt.batch_put(7, dt.KEY, v))) == \
        '{"a":"Mikrofon (Ünïcode ✓)"}'


# ---------------------------------------------------------------- putting it back

def test_settings_read_right_across_a_log_block_edge(tmp_path):
    """Settings written across one of the log's 32 kB blocks have a header in the middle:
    the scan took the copy before them, so Discord mode's switch showed the old state."""
    make_db({**SOUND, "padding": "x" * 9000})
    for i in range(12):   # each ~9 kB: more than one edge
        store = dt.read_store("discord")
        store["default"]["noiseCancellation"] = bool(i % 2)
        store["default"]["echoCancellation"] = bool(i % 2)
        assert dt.write_store("discord", store, tmp_path / "bk")
        assert dt.read_store("discord") == store
        assert settings().krisp is bool(i % 2)
    log = (dc._appdata() / "discord" / "Local Storage" / "leveldb" / "000003.log").stat()
    assert log.st_size > 2 * dc.LOG_BLOCK


def test_unframed_leaves_what_isnt_a_log_alone():
    assert dc._unframed(b'not a log at all {"default":{}}') == b'not a log at all {"default":{}}'


def test_sound_mode_is_put_back_to_discords_defaults(tmp_path):
    f = make_db(SOUND)
    assert not dt.talking(settings())
    assert dt.restore({}, tmp_path / "bk", running=set()) == []
    s = settings()
    assert s.krisp and s.echo and s.agc and s.auto
    store = dt.read_store("discord")
    assert store["default"]["modeOptions"]["threshold"] == -50   # the rest kept
    assert store["stream"] == {}
    recs = dt.read_records((f / "000003.log").read_bytes())
    assert len(recs) == 2
    seq = struct.unpack_from("<Q", recs[-1])[0]
    assert seq == 901                                  # above the manifest's 900
    assert list((tmp_path / "bk" / "discord").glob("*.json"))   # the old settings kept first


def test_saved_talking_settings_win_over_the_defaults(tmp_path):
    make_db(SOUND)
    saved = {"discord": {"activeInputProfile": "VOICE_ISOLATION", "echoCancellation": True}}
    dt.restore(saved, tmp_path / "bk", running=set())
    s = settings()
    assert s.profile == "VOICE_ISOLATION" and s.echo
    assert s.agc and s.krisp   # not in the saved ones: Discord's defaults, not set_up's


def test_put_back_turns_on_what_discord_had_never_written(tmp_path):
    """Discord only writes a voice setting once it's changed, so how you talk was saved
    without echo cancellation, noise suppression and gain control (all at Discord's
    default, on). set_up turned them off: putting back turns them on again, not "already
    set up for talking"."""
    make_db({"activeInputProfile": "CUSTOM", "inputDeviceId": "default"})
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running=set(), headphones=True)
    saved = res["talk"]
    assert "echoCancellation" not in saved["discord"]
    s = settings()
    assert not s.echo and not s.krisp and not s.agc
    assert dt.to_restore(saved) == ["discord"]
    dt.restore(saved, tmp_path / "bk", running=set(), only={"discord"}, always=True)
    s = settings()
    assert s.echo and s.krisp and s.agc


def test_studio_is_left_for_custom(tmp_path):
    make_db(dict(SOUND, activeInputProfile="STUDIO"))
    dt.restore({}, tmp_path / "bk", running=set())
    assert settings().profile == "CUSTOM"


def test_a_running_discord_is_left_for_the_helper(tmp_path):
    f = make_db(SOUND)
    before = (f / "000003.log").read_bytes()
    assert dt.restore({}, tmp_path / "bk", running={"discord"}) == ["discord"]
    assert (f / "000003.log").read_bytes() == before


def test_a_locked_database_is_not_touched(tmp_path):
    import msvcrt
    f = make_db(SOUND)
    before = (f / "000003.log").read_bytes()
    with open(f / "LOCK", "r+b") as held:   # as an open Discord holds it
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            assert dt.restore({}, tmp_path / "bk", running=set()) == ["discord"]
        finally:
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
    assert (f / "000003.log").read_bytes() == before


def test_a_damaged_database_is_not_touched(tmp_path):
    f = make_db(SOUND, extra=b"\x01\x02\x03\x04\x05\x06\x07garbage")
    before = (f / "000003.log").read_bytes()
    assert dt.restore({}, tmp_path / "bk", running=set()) == []
    assert (f / "000003.log").read_bytes() == before
    assert not (tmp_path / "bk").exists()


def test_already_talking_is_left_alone(tmp_path):
    f = make_db(dict(SOUND, noiseCancellation=True))
    before = (f / "000003.log").read_bytes()
    dt.restore({}, tmp_path / "bk", running=set())
    assert (f / "000003.log").read_bytes() == before


def test_snapshot_takes_only_the_talking_keys():
    snap = dt.snapshot({"default": dict(SOUND, noiseCancellation=True)})
    assert snap["noiseCancellation"] is True
    assert snap["modeOptions.autoThreshold"] is False
    assert snap["modeOptions.threshold"] == -50          # your own slider, put back on quit
    assert "inputDeviceId" not in snap


# ---------------------------------------------------------------- in the board

def test_the_board_remembers_how_you_talk_once(window):  # noqa: F811
    talk = {"discord": {"noiseCancellation": True}}
    found = [dc.parse({"default": dict(SOUND, noiseCancellation=True)})]
    window.alertctl._on_discord((found, ("a",), talk))
    assert window.cfg.discord_talk == talk
    found = [dc.parse({"default": SOUND})]   # set up for sounds later: not taken
    window.alertctl._on_discord((found, ("b",), {"discord": {"noiseCancellation": False}}))
    assert window.cfg.discord_talk == talk


def test_quitting_hands_an_open_discord_to_the_helper(window, monkeypatch):  # noqa: F811
    started = []
    monkeypatch.setattr(dt, "restore", lambda saved, root, **k: ["discord"])
    monkeypatch.setattr(dt, "start_helper", lambda *a: started.append(a[2]))
    window.cfg.discord_restore = False
    window.alertctl.discord_quit()
    assert started == []
    window.cfg.discord_restore = True
    window.alertctl.discord_quit()
    assert started == []   # a Discord this app never wrote to is left as it is
    from soundboard.sounds.library import APP_DIR
    (APP_DIR / "discord-backup" / "discord").mkdir(parents=True)   # (set up once)
    asked = []
    monkeypatch.setattr(dt, "restore", lambda saved, root, **k: asked.append(k) or ["discord"])
    window.alertctl.discord_quit()
    assert started == [["discord"]] and asked == [{"only": ["discord"]}]


def _helper_job(monkeypatch, tmp_path, pending=("discord",)) -> list:
    """The job a quit leaves for the helper, in a fake app folder; its wait (the event
    loop) ends at once. Returns the notifications it shows."""
    from PySide6 import QtWidgets

    from soundboard.core.startup import bootmark
    from soundboard.ui.kit.appearance import theme

    class App:   # no second QApplication in the test run, no event loop
        instance = staticmethod(QtWidgets.QApplication.instance)   # conftest asks

        def __init__(self, *a):
            pass

        def setQuitOnLastWindowClosed(self, on):
            pass

        def exec(self):
            return 0

        def quit(self):
            pass
    shown = []

    class Tray:
        MessageIcon = QtWidgets.QSystemTrayIcon.MessageIcon

        def __init__(self, *a, **k):
            self.messageClicked = self

        def connect(self, *a):
            pass

        def setToolTip(self, *a):
            pass

        def show(self):
            pass

        def hide(self):
            pass

        def showMessage(self, title, *a):
            shown.append(title)
    monkeypatch.setattr(QtWidgets, "QApplication", App)
    monkeypatch.setattr(QtWidgets, "QSystemTrayIcon", Tray)
    monkeypatch.setattr(theme, "app_icon", lambda: None)
    monkeypatch.setattr(bootmark, "app_dir", lambda: tmp_path)
    # the wait (its own loop) ends at once; the notification is shown in this process
    # instead of by a second one (the fake QApplication above, no event loop)
    monkeypatch.setattr(dt, "_wait", lambda app, saved, pending: 0)
    monkeypatch.setattr(dt, "_start_notifier", lambda app: dt.cli([dt.NOTIFY]))
    dt.job_path(tmp_path).write_text(json.dumps({"saved": {}, "pending": list(pending)}),
                                     "utf-8")
    return shown


def test_the_uninstaller_puts_discord_back_at_once(monkeypatch, tmp_path):
    """The uninstaller can't leave the helper waiting (it's removing its exe): `--now`
    puts back a closed Discord and ends, or says one is still open (exit code 2)."""
    f = make_db(SOUND)
    before = (f / "000003.log").read_bytes()
    monkeypatch.setattr(dt, "running_clients", lambda: {"discord"})
    _helper_job(monkeypatch, tmp_path)
    assert dt.cli(["--now"]) == 2 == dt.STILL_OPEN
    assert (f / "000003.log").read_bytes() == before   # never into an open Discord
    assert not dt.job_path(tmp_path).exists()           # nothing left to wait for it

    monkeypatch.setattr(dt, "running_clients", lambda: set())
    _helper_job(monkeypatch, tmp_path)
    assert dt.cli(["--now"]) == 0
    s = settings()
    assert s.krisp and s.echo and s.agc
    assert not dt.job_path(tmp_path).exists()


def test_the_helper_started_again_by_the_installer_says_nothing(monkeypatch, tmp_path):
    """After an update the installer starts the helper it stopped again (`--quiet`): it
    goes on waiting for Discord, without a second notification."""
    told = _helper_job(monkeypatch, tmp_path)
    assert dt.cli(["--quiet"]) == 0
    assert told == []
    assert dt.job_path(tmp_path).exists()   # still waiting: the job's kept
    assert dt.cli([]) == 0
    assert told == ["Discord is still set up for sounds"]


def test_the_helper_waits_without_qt_and_puts_discord_back_once_it_closes(monkeypatch,
                                                                          tmp_path):
    """The waiting helper is a plain loop: no Qt, no window (with Qt it sat at ~80 MB
    for up to 12 hours). Discord open: another look every HELPER_POLL_S; closed: put
    back, the job dropped, done. The notification is a short-lived copy's job."""
    f = make_db(SOUND)
    before = (f / "000003.log").read_bytes()
    still_open = [{"discord"}, {"discord"}]
    monkeypatch.setattr(dt, "running_clients",
                        lambda: still_open.pop() if still_open else set())
    monkeypatch.setattr(dt, "board_running", lambda: False)
    slept = []
    monkeypatch.setattr(dt, "_sleep", slept.append)
    dt.job_path(tmp_path).write_text(json.dumps({"saved": {}, "pending": ["discord"]}),
                                     "utf-8")
    assert dt._wait(tmp_path, {}, ["discord"]) == 0
    assert slept == [dt.HELPER_POLL_S] * 2             # waited while it was open
    assert (f / "000003.log").read_bytes() != before   # put back once it had closed
    assert not dt.job_path(tmp_path).exists()
    assert dt._helper_cmd(dt.ARG, dt.NOTIFY)[-2:] == [dt.ARG, dt.NOTIFY]


def test_the_helper_waits_for_the_app_that_started_it_to_end(monkeypatch, tmp_path):
    """Started while Onion Board is still closing, the helper took it for one opened again
    and gave up: on a slow quit Discord was never put back."""
    import subprocess
    import sys
    from soundboard.core.startup import bootmark
    monkeypatch.setattr(bootmark, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(dt, "_spawn", lambda cmd: None)
    closing = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        monkeypatch.setattr(dt.os, "getpid", lambda: closing.pid)
        assert START_HELPER(tmp_path, {}, ["discord"], quiet=True)
        monkeypatch.setattr(dt, "board_running", lambda: closing.poll() is None)
        monkeypatch.setattr(dt, "running_clients", set)
        put_back = []
        monkeypatch.setattr(dt, "restore", lambda *a, **k: put_back.append(k["only"]) or [])
        import threading
        threading.Timer(0.5, closing.stdin.close).start()   # it ends a little later
        assert dt.cli([dt.QUIET]) == 0
        assert put_back == [{"discord"}]
    finally:
        closing.kill()
        closing.wait(10)


def test_the_helper_never_loads_qt_or_numpy(tmp_path):
    """`main.py --discord-restore` starts the helper before the app's own imports, and
    what its wait uses (the process list, the app's mutex) loads neither Qt nor numpy:
    it sits there for up to 12 hours, so it has to stay a few MB."""
    import os
    import subprocess
    import sys
    import textwrap
    from pathlib import Path
    from soundboard.core.startup import singleinstance
    assert dt.instance_name() == singleinstance.INSTANCE_NAME
    main = str(Path(dt.__file__).resolve().parents[3] / "main.py")
    code = textwrap.dedent(f"""
        import atexit, runpy, sys
        def report():
            from soundboard.features.setup import discordtalk as dt
            dt.running_clients(); dt.board_running()
            heavy = {{m.split('.')[0] for m in sys.modules}}
            print('HEAVY', sorted(heavy & {{'PySide6', 'shiboken6', 'numpy', 'sounddevice'}}))
        atexit.register(report)
        sys.argv = [{main!r}, '--discord-restore']
        runpy.run_path({main!r}, run_name='__main__')
        """)
    env = dict(os.environ, ONIONBOARD_PROFILE_DIR=str(tmp_path))   # (no job there: ends)
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True,
                         text=True, timeout=60, env=env)
    assert "HEAVY []" in out.stdout, out.stdout + out.stderr
    assert "no job" in (tmp_path / "discord-restore.log").read_text("utf-8")


def test_the_installer_stops_the_helper_and_starts_it_again():
    """The helper runs the exe, so Windows listed it as Onion Board still open on the
    installer's Preparing to Install page: the installer stops it first (PrepareToInstall
    runs before that check) and starts it again once the files are in; the uninstaller
    stops it and puts Discord back at once."""
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[2] / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text("utf-8")
    def body(head):   # a procedure of the script, to its end
        rest = iss[iss.index(head):]
        return rest[:rest.index("\nend;")]
    assert "StopDiscordHelper" in body("function PrepareToInstall(")
    assert "StartDiscordHelper" in body("procedure CurStepChanged(")
    assert "'--discord-restore --quiet'" in iss
    unins = body("procedure CurUninstallStepChanged(")
    assert "StopDiscordHelper" in unins and "'--discord-restore --now'" in unins
    assert unins.index("StopDiscordHelper") < unins.index("--uninstall-count")


def test_put_back_by_hand_also_does_a_half_set_discord(tmp_path):
    """the Mic effect card's Put Discord back: quitting leaves a Discord with some clean-up
    on alone, the button puts the rest back too."""
    assert not dt.installed()
    half = dict(SOUND, noiseCancellation=True)
    make_db(half)
    assert dt.installed()
    assert dt.to_restore({}) == ["discord"]
    dt.restore({}, tmp_path / "bk", running=set())
    assert not settings().echo                         # on quit: left alone
    assert dt.restore({}, tmp_path / "bk", running=set(), only={"discord"}, always=True) == []
    s = settings()
    assert s.krisp and s.echo and s.agc
    assert dt.to_restore({}) == []                     # nothing left to put back


def test_put_back_waits_for_an_open_discord_to_close(window, monkeypatch, tmp_path):  # noqa: F811
    """Discord open: the card leaves it to the window, which puts it back once Discord's
    gone and says so."""
    from soundboard.features.setup.devices.audiorecovery import RecoveryCard
    toasts = []
    monkeypatch.setattr(window, "toast", lambda text, kind="", *a, **k: toasts.append(text))
    card = RecoveryCard(window)
    card._discord_back(["discord"], ["discord"])
    assert window.alertctl.discord_pending == {"discord"}
    assert "Close Discord" in toasts[-1]
    window.alertctl._on_discord(([], None, {}, ["discord"]))
    assert window.alertctl.discord_pending == set()
    assert "back the way you talk" in toasts[-1]
    card._discord_back([], [])
    assert "already" in toasts[-1]
    card.deleteLater()


def test_set_up_window_puts_discord_back_too(window, monkeypatch):  # noqa: F811
    """The "set up for your sounds" window shows the Mic effect card's Put Discord back
    row, and its button really does it (it used to be a picture of the button)."""
    import time
    from PySide6.QtWidgets import QApplication
    from soundboard.features.setup.guides.chatguide import DiscordFixed
    toasts, asked = [], []
    monkeypatch.setattr(window, "toast", lambda text, kind="", *a, **k: toasts.append(text))
    monkeypatch.setattr(dt, "to_restore", lambda saved: ["discord"])
    monkeypatch.setattr(dt, "restore", lambda saved, root, **k: asked.append(k) or [])
    box = DiscordFixed(window, "Discord", [("Echo Cancellation", "On", "Off")], False,
                       mw=window)
    assert not box.back.button.isHidden()
    box.back.button.click()
    end = time.monotonic() + 5
    while not toasts and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert asked and asked[0]["only"] == {"discord"} and asked[0]["always"]
    assert "back the way you talk" in toasts[-1]
    assert box.result() == DiscordFixed.DialogCode.Accepted   # its news is old now
    box.deleteLater()


# ---------------------------------------------------------------- setting it up for sounds

TALK = {"activeInputProfile": "CUSTOM", "noiseCancellation": True, "echoCancellation": True,
        "automaticGainControl": True, "bypassSystemInputProcessing": False,
        "mode": "VOICE_ACTIVITY", "inputDeviceId": "default",
        "modeOptions": {"vadUseKrisp": True, "autoThreshold": True, "threshold": -50}}


def test_set_up_saves_how_you_talk_then_clears_what_chops_sounds(tmp_path):
    """Discord set for talking: the talking settings are handed back to be saved,
    then every clean-up that chops sounds goes off; the rest (the mic, the
    threshold) stays, and a copy of the folder is kept first."""
    make_db(TALK)
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running=set())
    assert [n for n, _b, _a in res["done"]] == ["Discord"]
    assert res["talk"]["discord"]["noiseCancellation"] is True   # how they talk, saved
    s = settings()
    assert not s.problems(True) and s.profile == "CUSTOM"
    store = dt.read_store("discord")
    assert store["default"]["inputDeviceId"] == "default"
    assert store["default"]["modeOptions"]["threshold"] == dt.THRESHOLD_DB == -65
    assert res["talk"]["discord"]["modeOptions.threshold"] == -50   # put back on quit
    assert list((tmp_path / "bk" / "discord").iterdir())
    # ...and putting it back gives the talking settings again (the Mic effect card)
    dt.restore(res["talk"], tmp_path / "bk", running=set(), always=True)
    assert dt.talking(settings())


def test_set_up_keeps_echo_cancellation_on_speakers(tmp_path):
    """Speakers, or never asked: echo cancellation stays on (the mic hears the
    speakers); the rest goes off as on headphones. Put back on quit all the same."""
    make_db(TALK)
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running=set())
    assert res["done"]
    s = settings()
    assert s.echo and not s.krisp and not s.agc and not s.auto
    assert not dt.talking(s) and not s.problems(True)
    dt.restore(res["talk"], tmp_path / "bk", running=set())   # quitting
    assert dt.talking(settings())


def test_set_up_on_speakers_turns_echo_cancellation_back_on(tmp_path):
    """Set up before (echo cancellation off), now on speakers: it goes back on."""
    make_db(SOUND)
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running=set())
    assert res["done"] and settings().echo
    f = make_db(SOUND)   # on headphones a Discord set up for sounds is left alone
    before = (f / "000003.log").read_bytes()
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running=set(), headphones=True)
    assert res["done"] == [] and (f / "000003.log").read_bytes() == before


def test_set_echo_changes_only_echo_cancellation(tmp_path):
    make_db(SOUND)
    res = dt.set_echo(False, tmp_path / "bk", running=set())
    assert [n for n, _b, _a in res["done"]] == ["Discord"]
    s = settings()
    assert s.echo and not s.krisp and not s.agc
    store = dt.read_store("discord")
    assert store["default"]["modeOptions"]["threshold"] == -50   # the rest as it was
    assert dt.set_echo(False, tmp_path / "bk", running=set())["done"] == []   # right
    assert dt.set_echo(True, tmp_path / "bk", running={"discord"})["running"] == ["discord"]
    dt.set_echo(True, tmp_path / "bk", running=set())
    assert not settings().echo


def test_set_echo_leaves_a_discord_set_for_talking(tmp_path):
    f = make_db(TALK)
    before = (f / "000003.log").read_bytes()
    assert dt.set_echo(True, tmp_path / "bk", running=set())["done"] == []
    assert (f / "000003.log").read_bytes() == before


def test_studio_on_the_cable_is_left_alone_on_speakers(tmp_path):
    """Studio has no echo cancellation of its own: on the cable it's the clean choice."""
    f = make_db(dict(SOUND, activeInputProfile="STUDIO"))
    before = (f / "000003.log").read_bytes()
    assert dt.set_up({}, tmp_path / "bk", on_mic=False, running=set())["done"] == []
    assert (f / "000003.log").read_bytes() == before


def test_set_up_keeps_talking_settings_already_saved(tmp_path):
    make_db(TALK)
    res = dt.set_up({"discord": {"echoCancellation": True}}, tmp_path / "bk", on_mic=True,
                    running=set())
    assert res["talk"] == {} and res["done"]


def test_set_up_leaves_a_right_discord_alone(tmp_path):
    f = make_db(SOUND)
    before = (f / "000003.log").read_bytes()
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running=set(), headphones=True)
    assert res["done"] == [] and res["running"] == []
    assert (f / "000003.log").read_bytes() == before


def test_set_up_never_writes_into_a_running_discord(tmp_path):
    f = make_db(TALK)
    before = (f / "000003.log").read_bytes()
    res = dt.set_up({}, tmp_path / "bk", on_mic=True, running={"discord"})
    assert res["running"] == ["discord"] and res["done"] == []
    assert (f / "000003.log").read_bytes() == before


TOKEN_KEY = b"_https://discord.com\x00\x01token"
TOKEN = b"\x01\"mfa.FAKE-LOGIN-TOKEN\""


def _with_token(f):
    """A login entry in the same log, the way Discord keeps it next to the voice settings."""
    log_path = f / "000003.log"
    data = log_path.read_bytes()
    log_path.write_bytes(data + dt.frame(dt.batch_put(501, TOKEN_KEY, TOKEN), len(data)))


def test_a_write_keeps_only_the_voice_settings(tmp_path):
    """Each write used to keep a copy of Discord's log (its login among it): now only
    the MediaEngineStore JSON it replaces, and nothing else from the folder."""
    f = make_db(SOUND)
    _with_token(f)
    (f / "000005.ldb").write_bytes(b"someone's login")
    dt.restore({}, tmp_path / "bk", running=set())
    [kept] = list((tmp_path / "bk" / "discord").iterdir())
    assert kept.suffix == ".json"
    raw = kept.read_bytes()
    assert b"FAKE-LOGIN-TOKEN" not in raw and b"token" not in raw and b"login" not in raw
    assert json.loads(raw) == {"default": SOUND, "stream": {}}   # as it was before
    assert b"FAKE-LOGIN-TOKEN" in (f / "000003.log").read_bytes()   # Discord's own: as is


def test_the_kept_voice_settings_put_discord_back(tmp_path):
    make_db(SOUND)
    dt.restore({}, tmp_path / "bk", running=set())
    assert dt.talking(settings())
    [kept] = list((tmp_path / "bk" / "discord").glob("*.json"))
    assert dt.write_store("discord", json.loads(kept.read_text("utf-8")), tmp_path / "bk")
    assert dt.read_store("discord") == {"default": SOUND, "stream": {}}
    assert not dt.talking(settings())


def test_only_a_few_recent_voice_settings_are_kept(tmp_path):
    import os
    import time
    make_db(SOUND)
    bk = tmp_path / "bk" / "discord"
    bk.mkdir(parents=True)
    stale = bk / "20200101-000000-000000000.json"
    stale.write_text("{}", "utf-8")
    os.utime(stale, (time.time() - 30 * 86400,) * 2)
    for _ in range(5):
        dt.write_store("discord", {"default": SOUND}, tmp_path / "bk")
    kept = list(bk.glob("*.json"))
    assert len(kept) == dt.BACKUPS and stale not in kept


def test_old_copies_of_discords_files_are_removed(tmp_path, caplog):
    """What older versions kept (a folder per write, the log or the whole Local Storage
    in it) goes on the first write or the next start; anything else there stays."""
    import logging
    bk = tmp_path / "bk"
    for client, stamp in (("discord", "20261020-101010"), ("discordcanary", "20261021-111111")):
        old = bk / client / stamp
        old.mkdir(parents=True)
        (old / "000003.log").write_bytes(TOKEN)
        (old / "000005.ldb").write_bytes(TOKEN)
    (bk / "discord" / "notes").mkdir()                       # not one of ours: left
    (bk / "discord" / "20261020-101010-000000001.json").write_text("{}", "utf-8")
    with caplog.at_level(logging.INFO, logger=dt.log.name):
        assert dt.drop_old_copies(bk) == 2
    assert sorted(p.name for p in (bk / "discord").iterdir()) == \
        ["20261020-101010-000000001.json", "notes"]
    assert list((bk / "discordcanary").iterdir()) == []
    assert (bk / "discordcanary").is_dir()   # still marks a Discord this app wrote to
    assert "FAKE" not in caplog.text and "removed 2 old copies" in caplog.text
    assert dt.drop_old_copies(bk) == 0 and dt.drop_old_copies(tmp_path / "none") == 0
    old = bk / "discord" / "20261022-121212"                 # ...and on a write
    old.mkdir()
    (old / "000003.log").write_bytes(TOKEN)
    make_db(SOUND)
    dt.restore({}, bk, running=set())
    assert not old.exists()


def test_the_board_removes_old_copies_once_it_starts(window, monkeypatch):  # noqa: F811
    from soundboard.sounds.library import APP_DIR
    old = APP_DIR / "discord-backup" / "discord" / "20261020-101010"
    old.mkdir(parents=True)
    (old / "000003.log").write_bytes(TOKEN)
    monkeypatch.setattr(window.alertctl._discord_poll, "run", lambda fn: fn())
    monkeypatch.setattr(window.alertctl, "_on_discord", lambda res: None)
    window.alertctl._discord_tick()
    assert not old.exists() and (APP_DIR / "discord-backup" / "discord").is_dir()


def test_quitting_doesnt_wait_out_a_disk_that_cant_start_the_helper(window,  # noqa: F811
                                                                    monkeypatch):
    """Discord's files answered too late, and so did the helper's job file: that was
    waited for with no limit, the window gone and the app never marked as closed."""
    import threading
    import time

    from soundboard.sounds.library import APP_DIR
    from soundboard.ui.window.notices import alertcontrol
    gate, asked = threading.Event(), []
    monkeypatch.setattr(alertcontrol, "DISCORD_QUIT_S", 0.1)
    monkeypatch.setattr(alertcontrol, "HELPER_START_S", 0.2, raising=False)
    monkeypatch.setattr(dt, "restore", lambda *a, **k: gate.wait(6) and [])
    monkeypatch.setattr(dt, "start_helper",
                        lambda *a, **k: (asked.append((a[2], k)), gate.wait(6)))
    (APP_DIR / "discord-backup" / "discord").mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    try:
        window.alertctl.discord_quit()
        took = time.monotonic() - t0
    finally:
        gate.set()
    assert asked == [(["discord"], {"quiet": True})]
    assert took < 3, f"{took:.1f} s"


def test_quitting_reads_discords_tables_without_pauses(window, monkeypatch):  # noqa: F811
    """A read pauses to keep the window smooth. On quit the window's gone and quitting
    waits for the read, a table nobody has read before included."""
    import itertools
    from types import SimpleNamespace

    from soundboard.sounds.library import APP_DIR
    table = dc._folder("discord") / "000005.ldb"
    table.parent.mkdir(parents=True)
    table.write_bytes(b"not yet read")
    monkeypatch.setattr(dt, "running_clients", set)
    # any table: one packed block of 5,000 steps, on a clock that finds each look 2 ms late
    monkeypatch.setattr(dc, "table_blocks",
                        lambda _data: [dc.unsnappy(b"\x88\x27" + b"\x00a" * 5000)])
    slept, ticks = [], itertools.count()
    monkeypatch.setattr(dc, "time", SimpleNamespace(
        perf_counter=lambda: next(ticks) * 0.002, sleep=slept.append))
    dc.read()
    assert slept   # with the window up it pauses
    slept.clear()
    dc._TABLES.clear()
    (APP_DIR / "discord-backup" / "discord").mkdir(parents=True, exist_ok=True)
    window.alertctl.discord_quit()
    assert any(k[0] == str(table) for k in dc._TABLES)   # it was read, and
    assert slept == []
