"""Tests for usage tracking added across Autoplay, voice add-ons, storage,
resource monitor, playback/config settings, mic notices, deleted items, video
window, and Community submissions."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject

from soundboard.core.reports import usage, usagenames
from soundboard.sounds.config import Config, SoundMeta
from soundboard.features.autoplay import model as auto_model
from soundboard.ui.rail import tabinfo
from soundboard.ui.window import taboff


def _capture_used(monkeypatch) -> list[str]:
    seen: list[str] = []

    def record(name: str):
        assert name in usage.FEATURES, f"{name!r} is not in usage.FEATURES"
        seen.append(name)

    monkeypatch.setattr(usage, "used", record)
    return seen


def test_tab_and_autoplay_constants_match_sources():
    assert set(usage.TABS) == set(tabinfo.TAB_KEYS)
    assert set(usagenames._TOGGLE_TABS) == set(taboff.KEYS)
    assert "added-autoplay-tab" in usage.STEPS
    assert set(usage.AUTOPLAY_WHEN) == {w[0] for w in auto_model.WHEN}
    assert set(usage.AUTOPLAY_EVENTS) == set(auto_model.EVENTS)
    assert {p[0] for p in auto_model.PRESETS} | {"scratch"} == set(usage.AUTOPLAY_PRESETS)
    for k in usagenames._TOGGLE_TABS:
        assert f"more-tabs-added-{k}" in usage.FEATURES
        assert f"tab-hidden-{k}" in usage.FEATURES


def test_features_now_covers_audited_settings():
    base = set(usage.features_now(Config()))
    tracked = {
        "autoplay-configured", "resource-auto-release", "save-edits-over-original",
        "overlap-sounds", "press-again-stops", "category-auto-switch", "instant-replay",
        "song-fade-on",
        "midi-hotkeys", "scoped-hotkeys", "eq-on", "ducking-on", "mic-gate",
    }
    assert not (tracked & base)

    cfg = Config(
        autoplays=[{"name": "Break"}],
        ram_release_interval=300,
        save_edits_on_disk=True,
        save_edits_over_original=True,
        overlap_sounds=True,
        press_again_stops=True,
        song_fade=4.0,
        category_programs={"game.exe": "Memes"},
        category_programs_on=True,
        replay_hotkey="ctrl+alt+r",
        scoped_hotkeys=True,
        eq_enabled=True,
        duck_db=-6.0,
        mic_gate=True,
        sounds=[SoundMeta(id="s1", name="One", file="one.wav", hotkey="midi:note:60:Pad")],
    )
    now = set(usage.features_now(cfg))
    assert tracked <= now <= set(usage.FEATURES)

    # category_programs_on=False disables category-auto-switch
    cfg_off = Config(category_programs={"game.exe": "Memes"}, category_programs_on=False,
                     save_edits_on_disk=False, save_edits_over_original=True)
    now_off = set(usage.features_now(cfg_off))
    assert "category-auto-switch" not in now_off
    assert "save-edits-over-original" not in now_off


def test_autoplay_runner_and_tab_usage(monkeypatch, qapp):
    from soundboard.features.autoplay.tab import AutoplayTab

    seen = _capture_used(monkeypatch)
    played_calls = []

    class FakePlayCtl:
        def play_auto(self, sid, ears=False, volume=1.0):
            played_calls.append(sid)
            return "playing"

        def drop_auto(self, sid):
            pass

        def starting(self):
            return False

    class FakeEngine:
        mic_enabled = False
        mic_muted = False
        mic_stream = None
        level_mic = 0.0

        def playing(self):
            return set()

    class FakeMW(QObject):
        def __init__(self):
            super().__init__()
            self.cfg = Config(sounds=[SoundMeta(id="s1", name="One", file="one.wav")])
            self.pads = {}
            self._meta = {"s1": self.cfg.sounds[0]}
            self._shut_down = False
            self.playctl = FakePlayCtl()
            self.engine = FakeEngine()
            self.tabctl = SimpleNamespace(tab_shown=lambda _k: False)

        def set_option(self, key, val):
            setattr(self.cfg, key, val)

    mw = FakeMW()
    tab = AutoplayTab(mw)
    try:
        a = tab.add_preset("event")
        assert "autoplay-created" in seen
        assert "autoplay-preset-event" in seen

        seen.clear()
        a.everything = True
        a.event = "talk"
        tab.run.start(a)
        assert seen == ["autoplay-started", "autoplay-when-event", "autoplay-event-talk"]

        seen.clear()
        tab.run.next_now(a)
        assert seen == ["autoplay-next", "autoplay-played"]

        seen.clear()
        tab.duplicate(a)
        assert seen == ["autoplay-duplicated"]

        # Empty pool triggers autoplay-stopped-error
        seen.clear()
        mw.cfg.sounds = []
        tab.run._fire(a)
        assert seen == ["autoplay-stopped-error"]
    finally:
        tab.shutdown()
        tab.deleteLater()
        qapp.processEvents()


def test_clip_voice_and_pocket_tts_usage(monkeypatch, qapp, tmp_path):
    from soundboard.features.voice.ai.clipvoicesection import ClipVoiceSection
    from soundboard.features.voice.speech.pocketttssection import (
        ClipVoicesSection as PocketSection,
        MakeVoiceDialog,
    )

    seen = _capture_used(monkeypatch)

    # Voice from a clip
    sec = ClipVoiceSection()
    try:
        monkeypatch.setattr(sec, "_fill", lambda: None)
        sec._add_done(None, "bad clip")
        assert seen == ["clip-voice-add-failed"]

        seen.clear()
        sec._add_done({"id": "c1", "name": "Test"}, "")
        assert seen == ["clip-voice-added"]

        seen.clear()
        monkeypatch.setattr("soundboard.speech.ai.clipvoices.clip_bytes", lambda _i: b"")
        monkeypatch.setattr("soundboard.speech.ai.clipvoices.remove", lambda _i: None)
        sec._remove_clip({"id": "c1", "name": "Test"})
        assert seen == ["clip-voice-removed"]
    finally:
        sec.deleteLater()

    # Pocket TTS MakeVoiceDialog
    seen.clear()
    dlg = MakeVoiceDialog()
    try:
        dlg._done(None, "oops")
        assert seen == ["pocket-tts-make-failed"]

        seen.clear()
        dlg._done(SimpleNamespace(name="Voice"), "")
        assert seen == ["pocket-tts-made"]
    finally:
        dlg.deleteLater()

    # Pocket TTS section actions
    seen.clear()
    psec = PocketSection(folder=tmp_path)
    try:
        psec._pick_card("v1", True)
        psec._pick_card("v1", False)
        assert seen == ["pocket-tts-card"]

        seen.clear()
        monkeypatch.setattr("soundboard.speech.voices.pocketttsvoices.remove", lambda _v: {})
        monkeypatch.setattr(psec, "refresh", lambda: None)
        psec.remove_voice(SimpleNamespace(name="V", slug="v", id="v1", path=tmp_path / "v"))
        assert seen == ["pocket-tts-removed"]
    finally:
        psec.deleteLater()
        qapp.processEvents()


def test_voice_trainer_usage(monkeypatch, qapp, tmp_path):
    from soundboard.features.voice.ai.trainvoicesection import TrainControl, TrainSection

    seen = _capture_used(monkeypatch)
    ctl = TrainControl()
    job = SimpleNamespace(
        id="j1", data=tmp_path, out=tmp_path, step=0, total=100,
        state="ready", error="", started=0.0, started_step=0,
        model="", voice_id="",
        can_resume=lambda: True, save=lambda: None, tidy=lambda: None,
    )
    ctl.module = SimpleNamespace(installed=True)
    ctl.gpu = None
    monkeypatch.setattr(ctl, "can_train", lambda: True)
    monkeypatch.setattr(ctl, "_start", lambda _j, _s, _a: True)

    assert ctl.train(job, resume=False)
    assert seen == ["voice-train-started"]

    seen.clear()
    assert ctl.train(job, resume=True)
    assert seen == ["voice-train-resumed"]

    # Training stopped
    seen.clear()
    job.state = "training"
    ctl._ended(job, code=1, stopped=True)
    assert seen == ["voice-train-stopped"]

    # Training failed with known error kind
    seen.clear()
    ctl.job = job
    job.state = "training"
    ctl._on_event({"type": "error", "kind": "memory", "text": "oom"})
    ctl._ended(job, code=1, stopped=False)
    assert seen == ["voice-train-failed", "voice-train-failed-memory"]

    # Export failed
    seen.clear()
    job.state = "exporting"
    job.voice_id = ""
    ctl._ended(job, code=1, stopped=False)
    assert seen == ["voice-train-failed", "voice-train-failed-export"]

    # Export succeeded -> voice-train-made
    seen.clear()
    job.state = "exporting"
    job.voice_id = "v1"
    ctl._ended(job, code=0, stopped=False)
    assert seen == ["voice-train-made"]

    # Opening wizard
    seen.clear()
    sec = TrainSection()
    try:
        monkeypatch.setattr("soundboard.features.voice.ai.trainvoicewizard.TrainVoiceDialog",
                            lambda *a, **k: SimpleNamespace(show=lambda: None,
                                                            raise_=lambda: None,
                                                            close=lambda: None))
        sec.open_wizard(None)
        assert seen == ["voice-train-opened"]
    finally:
        sec.shutdown()
        sec.deleteLater()
        qapp.processEvents()


def test_voice_import_usage(monkeypatch, qapp):
    from soundboard.speech.ai import aivoiceimport as imp
    from soundboard.features.voice.ai.aivoiceimport import ImportSection

    seen = _capture_used(monkeypatch)
    panel = SimpleNamespace(_resync=lambda: None, module=None, installing=lambda: False)
    sec = ImportSection(panel)
    sec.store = SimpleNamespace(reload=lambda: None, full=lambda: False)
    sec.rvc = SimpleNamespace(reload=lambda: None, full=lambda: False)
    try:
        sec._can = True
        monkeypatch.setattr(imp, "inspect",
                            lambda _p: (_ for _ in ()).throw(imp.Refused("bad")))
        sec.start(Path("bad.bin"))
        assert seen == ["voice-import-refused"]

        seen.clear()
        monkeypatch.setattr(sec, "refresh", lambda: None)
        sec._done(True, [{"id": "b1", "name": "B"}], "")
        assert seen == ["voice-import-done", "voice-import-done-beatrice"]

        seen.clear()
        monkeypatch.setattr("soundboard.speech.ai.rvcvoices.is_rvc",
                            lambda vid: vid.startswith("rvc:"))
        sec._done(True, [{"id": "rvc:r1", "name": "R"}], "")
        assert seen == ["voice-import-done", "voice-import-done-rvc"]

        seen.clear()
        sec._done(False, [], "stopped")
        assert seen == ["voice-import-stopped"]

        seen.clear()
        sec._done(False, [], "bad-file")
        assert seen == ["voice-import-failed"]
    finally:
        sec.deleteLater()
        qapp.processEvents()


def test_deleted_video_and_submissions_usage(monkeypatch, qapp, tmp_path):
    from soundboard.ui.kit.deleted import DeletedDialog
    from soundboard.features.sounds.videowindow import VideoWindow
    from soundboard.features.store.members import Submissions

    seen = _capture_used(monkeypatch)
    fake_source = SimpleNamespace(KEEP_DAYS=30, items=lambda kind=None: [],
                                  take=lambda _i: None, forget=lambda _i: None)
    d = DeletedDialog("sound", "sounds", lambda _it: True, source=fake_source)
    try:
        assert seen == ["deleted-opened"]
        seen.clear()
        d._brought_back(1, [])
        assert seen == ["deleted-restored"]
        seen.clear()
        d._forgotten()
        assert seen == ["deleted-purged"]
    finally:
        d.deleteLater()

    seen.clear()
    vw = VideoWindow()
    try:
        monkeypatch.setattr(vw, "show", lambda: None)
        monkeypatch.setattr(vw, "raise_", lambda: None)
        monkeypatch.setattr(vw, "activateWindow", lambda: None)
        vw.show_for("s1", "Clip", tmp_path / "clip.mp4")
        assert seen == ["video-window-opened"]
    finally:
        vw.deleteLater()

    seen.clear()
    monkeypatch.setattr(Submissions, "load", lambda self: None)
    sd = Submissions("install-id")
    try:
        assert seen == ["store-submissions-opened"]
    finally:
        sd.deleteLater()
        qapp.processEvents()
