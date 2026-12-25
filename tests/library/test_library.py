import json
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from soundboard.sounds import library
from soundboard.sounds.library import SR, Config, SoundMeta, level_gain, trim_silence


def sine(db, seconds=2.0, hz=440):
    t = np.arange(int(seconds * SR)) / SR
    a = 10 ** (db / 20)
    return np.stack([np.sin(2 * np.pi * hz * t) * a] * 2, 1).astype(np.float32)


# ---------------------------------------------------------------- level_gain

def test_silence_gets_unity_gain():
    assert level_gain(np.zeros((SR, 2), np.float32)) == 1.0
    assert level_gain(np.zeros((0, 2), np.float32)) == 1.0


def test_quiet_sound_is_brought_up_to_target():
    x = sine(-25)                    # -28 dB RMS: within the 6x gain clamp of the target
    g = level_gain(x)
    rms = np.sqrt(((x * g).mean(axis=1) ** 2).mean())
    assert abs(20 * np.log10(rms) - library.TARGET_RMS_DB) < 1.0


def test_loud_sound_is_brought_down_and_gain_is_clamped():
    assert level_gain(sine(-1)) < 1.0
    assert 0.1 <= level_gain(sine(-90)) <= 6.0


def test_leading_silence_does_not_skew_the_level():
    x = sine(-30, seconds=1.0)
    padded = np.concatenate([np.zeros((5 * SR, 2), np.float32), x])
    assert abs(level_gain(x) - level_gain(padded)) / level_gain(x) < 0.05


# ---------------------------------------------------------------- trim_silence

def test_trim_keeps_a_small_pad_around_the_sound():
    x = np.zeros((SR, 2), np.float32)
    x[20000:30000] = 0.5
    y = trim_silence(x, pad_s=0.05)
    pad = int(0.05 * SR)
    assert len(y) == 10000 + 2 * pad - 1


def test_trim_all_silence_is_empty():
    assert len(trim_silence(np.zeros((1000, 2), np.float32))) == 0


# ---------------------------------------------------------------- Config

@pytest.mark.windows   # Windows paths (D:\...)
def test_config_round_trip(app_dir):
    inside = str(library.SOUNDS_DIR / "x.wav")
    c = Config(sound_vol=1.5, stop_hotkey="ctrl+alt+x", latency="high",
               sounds=[SoundMeta(id="abc", name="Boom", file=inside, hotkey="f5"),
                       SoundMeta(id="def", name="Out", file=r"D:\elsewhere\y.wav")])
    assert c.save()
    assert not list(app_dir.glob("*.tmp"))                # atomic replace cleaned up
    d = Config.load()
    assert d.sound_vol == 1.5 and d.stop_hotkey == "ctrl+alt+x" and d.latency == "high"
    assert d.sounds == c.sounds                           # absolute again in memory
    raw = json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))
    assert raw["version"] == library.CONFIG_VERSION
    assert raw["sounds"][0]["file"] == "x.wav"            # library files stored by name...
    assert raw["sounds"][1]["file"] == r"D:\elsewhere\y.wav"   # ...others as they are


def test_v1_config_is_migrated_and_rewritten_relative(app_dir):
    inside = str(library.SOUNDS_DIR / "old.wav")
    raw = {"sound_vol": 0.8, "sounds": [{"id": "a", "name": "n", "file": inside}]}  # no version
    library.CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    c = Config.load()
    assert c.version == library.CONFIG_VERSION and c.sounds[0].file == inside
    c.save()
    raw2 = json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))
    assert raw2["version"] == library.CONFIG_VERSION and raw2["sounds"][0]["file"] == "old.wav"


# v2 -> v3 moves tabs down past Browser, v3 -> v4 moves Voice / Setup up past Triggers
@pytest.mark.parametrize("old, new", [(0, 0), (1, 0), (2, 1), (3, 2), (4, 4), (5, 5)])
def test_v2_config_moves_tabs_down_past_the_removed_browser_tab(old, new):
    c = Config.from_raw({"version": 2, "tab": old, "browser_live": True,
                         "rec_hotkey": "ctrl+alt+r"})
    assert c.tab == new and not hasattr(c, "browser_live") and not hasattr(c, "rec_hotkey")


@pytest.mark.parametrize("old, new", [(0, 0), (1, 1), (2, 2), (3, 4), (4, 5)])
def test_v3_config_moves_voice_and_setup_past_the_new_triggers_tab(old, new):
    assert Config.from_raw({"version": 3, "tab": old}).tab == new


def test_save_keeps_rotating_backups_only_when_something_changed(app_dir, monkeypatch):
    monkeypatch.setattr(library, "ROTATE_EVERY_S", 0)
    c = Config()
    for vol in (0.1, 0.2, 0.3, 0.4, 0.5):
        c.sound_vol = vol
        c.save()
    c.save()                                              # unchanged: no rotation
    backups = sorted(p.name for p in app_dir.glob("config.json.*"))
    assert backups == ["config.json.1", "config.json.2", "config.json.3"]
    assert json.loads((app_dir / "config.json.1").read_text())["sound_vol"] == 0.4
    assert json.loads((app_dir / "config.json.3").read_text())["sound_vol"] == 0.2


def test_backups_rotate_at_most_once_an_hour(app_dir, monkeypatch):
    c = Config()
    for vol in (0.1, 0.2, 0.3, 0.4):
        c.sound_vol = vol
        c.save()                         # 0.1 is there when 0.2 is saved: one rotation
    assert sorted(p.name for p in app_dir.glob("config.json.*")) == ["config.json.1"]
    assert json.loads((app_dir / "config.json.1").read_text())["sound_vol"] == 0.1
    monkeypatch.setattr(library, "_rotated", {library.CONFIG_PATH: -1e9})   # an hour on
    c.sound_vol = 0.5
    c.save()
    assert json.loads((app_dir / "config.json.1").read_text())["sound_vol"] == 0.4
    assert json.loads((app_dir / "config.json.2").read_text())["sound_vol"] == 0.1


def test_corrupt_config_is_set_aside_and_recovered_from_backup(app_dir, caplog):
    c = Config(sound_vol=0.42, sounds=[SoundMeta(id="k", name="Keep", file="k.wav")])
    c.save()
    c.sound_vol = 0.43
    c.save()                                              # config.json.1 now holds 0.42
    library.CONFIG_PATH.write_text("{not json", encoding="utf-8")
    with caplog.at_level("WARNING"):
        d = Config.load()
    assert d.sounds[0].name == "Keep" and d.sound_vol == 0.42
    assert list(app_dir.glob("config.json.broken-*"))
    assert "recovered settings from backup" in caplog.text


def test_unknown_and_missing_fields_are_tolerated(app_dir):
    raw = {"sound_vol": 0.5, "future_setting": 1,
           "sounds": [{"id": "a", "name": "n", "file": "f", "future_field": True}]}
    library.CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    c = Config.load()
    assert c.sound_vol == 0.5
    assert c.mon_vol == 0.7                                  # default kept
    assert c.sounds[0].id == "a" and c.sounds[0].volume == 1.0


def test_missing_config_gives_defaults(app_dir):
    assert Config.load() == Config.first_start()   # (straight into the mic: new users)


def test_corrupt_config_without_backups_gives_defaults_and_is_logged(app_dir, caplog):
    library.CONFIG_PATH.write_text("{not json", encoding="utf-8")
    with caplog.at_level("ERROR"):
        c = Config.load()
    assert c == Config()
    assert "unreadable" in caplog.text
    assert not library.CONFIG_PATH.exists()               # set aside, not overwritten


def test_valid_json_but_bad_config_falls_back_to_backup(app_dir):
    good = Config(sounds=[SoundMeta(id="a", name="A", file=str(app_dir / "a.wav"))])
    good.save()
    good.theme = "Ocean"
    good.save()                                   # a change: leaves config.json.1
    library.CONFIG_PATH.write_text('{"version": "two", "sounds": [{"name": 1}]}',
                                   encoding="utf-8")
    cfg = Config.load()                           # must not raise
    assert [s.id for s in cfg.sounds] == ["a"]


def test_damaged_sound_entries_are_skipped(app_dir):
    library.CONFIG_PATH.write_text(
        '{"version": 2, "sounds": [{"id": "a", "name": "A", "file": "a.wav"}, {"id": "b"}, 7]}',
        encoding="utf-8")
    assert [s.id for s in Config.load().sounds] == ["a"]


def test_a_failed_copy_into_the_library_raises_and_leaves_nothing(app_dir, tmp_path,
                                                                   monkeypatch):
    import pytest
    import soundfile as sf
    src = tmp_path / "boom.wav"
    sf.write(src, np.zeros((SR // 10, 2), np.float32), SR)

    def half_copy(a, b):
        open(b, "wb").write(b"RIFF")    # a partial file, then the disk fills up
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(library.shutil, "copy2", half_copy)
    with pytest.raises(OSError, match="disk isn't full"):
        library.import_file(str(src), "#123456")
    assert not list(library.SOUNDS_DIR.glob("*"))


def _old_folder(tmp_path, monkeypatch):
    r"""An old %APPDATA%\Soundboard with a v0.1.0-style config (full paths)."""
    old, new = tmp_path / "Soundboard", tmp_path / "OnionBoard"
    monkeypatch.setattr(library, "OLD_APP_DIR", old)
    monkeypatch.setattr(library, "APP_DIR", new)
    monkeypatch.setattr(library, "SOUNDS_DIR", new / "sounds")
    monkeypatch.setattr(library, "CONFIG_PATH", new / "config.json")
    (old / "sounds").mkdir(parents=True)
    (old / "sounds" / "a_x.wav").write_bytes(b"RIFF")
    (old / "config.json").write_text(json.dumps({"version": 1, "sounds": [
        {"id": "a", "name": "x", "file": str(old / "sounds" / "a_x.wav")}]}), "utf-8")
    return old, new


def test_migration_moves_the_old_folder_and_fixes_full_paths(tmp_path, monkeypatch):
    old, new = _old_folder(tmp_path, monkeypatch)
    library.migrate_from_soundboard()
    assert not old.exists() and (new / "sounds" / "a_x.wav").exists()
    cfg = library.Config.load()
    assert Path(cfg.sounds[0].file) == new / "sounds" / "a_x.wav"


def test_migration_still_runs_when_the_installer_made_the_new_folder(tmp_path, monkeypatch):
    old, new = _old_folder(tmp_path, monkeypatch)
    new.mkdir()
    (new / "cable-restart-pending").write_text("1")
    library.migrate_from_soundboard()
    assert (new / "config.json").exists() and (new / "sounds" / "a_x.wav").exists()
    assert (new / "cable-restart-pending").read_text() == "1"


def test_migration_leaves_an_existing_new_config_alone(tmp_path, monkeypatch):
    old, new = _old_folder(tmp_path, monkeypatch)
    new.mkdir()
    (new / "config.json").write_text("{}", "utf-8")
    library.migrate_from_soundboard()
    assert (new / "config.json").read_text("utf-8") == "{}" and old.exists()


def test_non_finite_numbers_in_a_config_fall_back_to_defaults():
    assert not library.fits_type(1.0, float("nan"))
    assert not library.fits_type(1.0, float("inf"))
    assert library.fits_type(1.0, 2)


def test_live_tabs_default_to_a_dot_and_preserve_saved_preferences():
    assert Config.from_raw({"live_tab_tint": False}).live_tab_green is False
    assert Config().live_tab_green is False
    assert Config.from_raw({"live_tab_green": False}).live_tab_green is False
    assert Config.from_raw({"live_tab_green": True}).live_tab_green is True


def test_ffmpeg_finding_no_sound_says_so_in_words(tmp_path, monkeypatch):
    """A link to a page with only a picture on it: ffmpeg's "[out#0/f32le @ 0000…]
    Output file does not contain any stream" was shown as is."""
    import io
    pic = tmp_path / "page.jpg"
    pic.write_bytes(b"\xff\xd8\xff\xe0 not a sound")

    class Ffmpeg:   # what ffmpeg does with it: no audio out, this on stderr, exit -22
        def __init__(self, args, stdout=None, stderr=None, **kw):
            stderr.write(b"[out#0/f32le @ 0000020f82c35040] Output file does not contain "
                         b"any stream\r\nError opening output file -.\r\nError opening "
                         b"output files: Invalid argument")
            self.stdout, self.returncode = io.BytesIO(b""), 4294967274

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            pass

    monkeypatch.setattr(library, "_ffmpeg", lambda: "ffmpeg.exe")
    monkeypatch.setattr(library.subprocess, "Popen", Ffmpeg)
    with pytest.raises(RuntimeError) as e:
        library.decode(str(pic))
    assert str(e.value) == "this file has no audio in it"
    assert library._ffmpeg_words("[in#0 @ 01] Invalid data found when processing input") \
        == "It isn't a sound file that can be read, or it's damaged."
    assert library._ffmpeg_words("something new") == "something new"


def test_settings_named_like_the_windows_own_state_are_ignored():
    # in config.json they made Config(**known) fail, and a good config was set aside
    c = Config.from_raw({"read_only": True, "load_note": "hi", "mon_vol": 0.5})
    assert c.mon_vol == 0.5 and c.read_only is False and c.load_note == ""


def test_settings_reach_the_disk_before_they_replace_the_old_file(app_dir, monkeypatch):
    """Renamed over config.json without a flush, a power cut could leave it empty or
    full of NULs."""
    # Both writes are synchronous. The process-wide hooks also see unrelated
    # background saves, which can interleave their own flush and rename.
    writer = threading.current_thread()
    steps, real_fsync, real_replace = [], library.os.fsync, Path.replace

    def fsync(fd):
        if threading.current_thread() is writer:
            steps.append("fsync")
        real_fsync(fd)

    def replace(self, target):
        if threading.current_thread() is writer:
            steps.append(("replace", Path(target).name))
        return real_replace(self, target)

    monkeypatch.setattr(library.os, "fsync", fsync)
    monkeypatch.setattr(Path, "replace", replace)
    library.atomic_write_text(app_dir / "x.json", "{}")
    assert steps == ["fsync", ("replace", "x.json")]
    steps.clear()
    assert Config(sound_vol=0.3).save()
    assert steps[-2:] == ["fsync", ("replace", "config.json")]
    assert not list(app_dir.glob("*.tmp"))


def test_a_write_that_cant_reach_the_disk_leaves_the_old_file(app_dir, monkeypatch):
    assert Config(sound_vol=0.3).save()

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(library.os, "fsync", full)
    assert not Config(sound_vol=0.9).save()
    assert json.loads(library.CONFIG_PATH.read_text())["sound_vol"] == 0.3
    assert not list(app_dir.glob("*.tmp"))


def test_a_config_locked_for_a_moment_still_saves(app_dir, monkeypatch):
    """An antivirus scan holding config.json open made one save fail outright."""
    real, locked = Path.replace, [2]

    def replace(self, target):
        if Path(target) == library.CONFIG_PATH and locked[0]:
            locked[0] -= 1
            raise PermissionError(32, "being used by another process")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    c = Config(sound_vol=0.42)
    assert c.save()
    assert json.loads(library.CONFIG_PATH.read_text())["sound_vol"] == 0.42
    locked[0] = 99                                        # never lets go: still a failure
    c.sound_vol = 0.5
    assert not c.save()


def test_a_config_locked_for_two_seconds_still_saves(app_dir, monkeypatch):
    """A lock that outlasted the old ~0.75 s of retries showed "Couldn't save your
    settings"; config.json now waits up to CONFIG_LOCK_WAIT_S, still failing past it."""
    from soundboard.sounds import saving
    real, clock, held_for = Path.replace, [0.0], [2.0]

    def replace(self, target):
        if Path(target) == library.CONFIG_PATH and clock[0] < held_for[0]:
            raise PermissionError(32, "being used by another process")
        return real(self, target)

    def sleep(s):
        clock[0] += s

    monkeypatch.setattr(Path, "replace", replace)
    # (its clock too: the tries count towards the wait, and take no time here)
    monkeypatch.setattr(saving, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0]))
    c = Config(sound_vol=0.42)
    assert c.save()
    assert json.loads(library.CONFIG_PATH.read_text())["sound_vol"] == 0.42
    clock[0], held_for[0] = 0.0, saving.CONFIG_LOCK_WAIT_S + 1   # held past the wait
    c.sound_vol = 0.5
    assert not c.save()
    assert clock[0] == pytest.approx(saving.CONFIG_LOCK_WAIT_S)
    assert not list(app_dir.glob("*.tmp"))


def test_lowering_the_sounds_while_you_talk_is_off_by_default():
    """Ducking is off by default: settings that got the old -12 dB default go back to
    Off once; another depth someone picked stays, and -12 dB picked after that stays."""
    assert library.Config().duck_db == 0.0
    assert library.Config.first_start().duck_db == 0.0
    old = library.Config().to_raw()
    old.pop("duck_off")
    got = library.Config.from_raw({**old, "duck_on": True, "duck_db": -12.0})
    assert got.duck_db == 0.0 and got.duck_on    # older versions don't switch it back on
    assert library.Config.from_raw({**old, "duck_on": True, "duck_db": -20.0}).duck_db == -20.0
    old.pop("duck_on")
    old.pop("duck_db")   # saved before ducking existed
    assert library.Config.from_raw(old).duck_db == 0.0
    picked = library.Config.from_raw({**old, "duck_db": -12.0, "duck_on": True, "duck_off": True})
    assert picked.duck_db == -12.0
    assert library.Config.from_raw(picked.to_raw()).duck_db == -12.0


def test_clean_up_my_mic_moves_to_clean_mic_once_for_voice_changer_users():
    """The voice changer's old Clean up my mic started on and only ran under a voice:
    whoever used the voice changer gets Clean mic on (Normal) once; nobody else."""
    old = library.Config().to_raw()
    old.pop("clean_moved")
    old["clean_on"] = True   # (Clean mic on for everyone: test_clean_mic_default.py)
    NORMAL = {"on": True, "strength": "normal"}

    def clean(voice_fx, speech=None):
        raw = {**old, "voice_fx": voice_fx, "speech": speech if speech is not None else {}}
        return library.Config.from_raw(raw).speech.get("clean")

    assert clean({"enabled": True, "effects": {}}) == NORMAL        # it was on by itself
    assert clean({"enabled": False, "preset": "Robot"}) == NORMAL   # a voice picked, off now
    assert clean({"enabled": False, "preset": "Custom",
                  "effects": {"echo": {"on": True}, "cleanup": {"on": True, "gate": 0.9}}}) \
        == NORMAL                                                   # their own mix
    assert clean({"enabled": True, "effects": {"cleanup": {"on": False}}}) is None   # off
    assert clean({"enabled": False, "preset": "Custom",
                  "effects": {"cleanup": {"on": True}}}) is None    # never used a voice
    assert clean({}) is None and clean("damaged") is None
    mine = {"on": False, "strength": "light"}                       # Clean mic already set
    assert clean({"enabled": True}, {"clean": mine}) == mine
    got = library.Config.from_raw({**old, "voice_fx": {"enabled": True},
                                   "speech": {"voice": "Zira", "rate": 2}})
    assert got.speech == {"voice": "Zira", "rate": 2, "clean": NORMAL} and got.clean_moved
    # once: switched off afterwards, it stays off
    got.speech["clean"] = {"on": False, "strength": "normal"}
    assert library.Config.from_raw(got.to_raw()).speech["clean"]["on"] is False
    assert library.Config.first_start().clean_moved                 # new users: nothing to move


def test_settings_with_the_old_clean_up_effect_load_and_older_versions_read_ours():
    from engine.dsp import voicefx
    from soundboard.voices import savedvoices
    spec = voicefx.clean_spec({"enabled": True, "effects": {
        "cleanup": {"on": True, "gate": 0.6, "hiss": 0.5}, "pitch": {"on": True}},
        "custom": {"cleanup": {"on": True}}})
    assert spec["effects"] == {"pitch": {"on": True}} and spec["custom"] == {}
    assert savedvoices.clean_effects({"cleanup": {"on": True}, "echo": {"on": True}}) \
        == {"echo": {"on": True}}
    assert savedvoices.from_shared({"cleanup": {}, "echo": {}})[1] == []   # no "unknown" note
    # an older version opening these settings: plain JSON, clean_moved kept as an extra
    # (so moving back and forth never repeats the move), the voice changer as it knows it
    raw = library.Config.from_raw({"voice_fx": {"enabled": True}}).to_raw()
    assert json.loads(json.dumps(raw)) == raw and raw["clean_moved"] is True
    assert "cleanup" not in raw["voice_fx"].get("effects", {})
