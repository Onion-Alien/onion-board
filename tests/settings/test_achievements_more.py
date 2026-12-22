"""The achievements for Autoplay, Edit sound's cuts and combining, Storage, Clean mic,
the newer voices, Community and the rest (soundboard.core.community.achievements)."""
from types import SimpleNamespace

import pytest

from soundboard.core.community import achievements as ach
from soundboard.core.reports import usage
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


@pytest.fixture
def cfg():
    c = SimpleNamespace(achievements={}, sounds=[])
    ach.attach(c, now=0.0, today="2026-10-19", month=10)
    yield c
    ach.detach()


@pytest.mark.parametrize("key, earned", [
    ("autoplay-started", "autopilot"), ("autoplay-when-times", "clockwork"),
    ("overlap-sounds", "pile_up"), ("clean-mic-test", "before_and_after"),
    ("voice-train-made", "clone_wars"), ("clip-voice-added", "copycat"),
    ("voice-import-done", "imported_goods"), ("mic-effect-on", "direct_line"),
    ("resource-ram-released", "spring_cleaning"),
    ("resource-monitor-opened", "under_the_hood"),
])
def test_a_feature_used_once_earns_its_achievement(cfg, monkeypatch, key, earned):
    monkeypatch.setattr(usage, "enabled", lambda: False)
    assert not ach.got(earned)
    usage.used(key)
    assert ach.got(earned)


def test_features_used_many_times(cfg, monkeypatch):
    monkeypatch.setattr(usage, "enabled", lambda: False)
    for __ in range(99):
        usage.used("autoplay-played")
        usage.used("text-to-speech")
    assert not ach.got("hands_free") and not ach.got("speechwriter")
    usage.used("autoplay-played")
    usage.used("text-to-speech")
    assert ach.got("hands_free") and ach.got("speechwriter")
    for __ in range(10):
        usage.used("overlay-opened")
    assert ach.got("heads_up")


def test_timed_counts_only_between_two_ticks_that_saw_it_on(cfg):
    ach.timed("clean_s", True, now=0.0)
    ach.timed("clean_s", True, now=5 * ach.HOUR)
    ach.timed("clean_s", False, now=6 * ach.HOUR)   # off: that hour doesn't count
    ach.timed("clean_s", True, now=7 * ach.HOUR)
    assert ach.value("clean_s") == 5 * ach.HOUR and not ach.got("clean_freak")
    ach.timed("clean_s", True, now=12 * ach.HOUR)
    assert ach.got("clean_freak")


def test_combining_sounds(cfg):
    ach.combined("new1", ["a", "b"])
    assert ach.got("frankensound") and not ach.got("mega_mix")
    ach.combined("new2", [f"s{i}" for i in range(10)])
    assert ach.got("mega_mix") and not ach.got("russian_doll")
    ach.combined("new3", ["c", "new1"])   # new1 was made by combining
    assert ach.got("russian_doll")


def test_downvotes_and_the_pitch_voices(cfg):
    for i in range(10):
        ach.voted(f"id{i}", -1)
    ach.voted("id0", -1)
    assert ach.value("downvotes") == 10 and ach.got("harsh_critic")
    for name in ach.PITCH_VOICES[:-1]:
        ach.voice_picked(name)
    ach.voice_picked("Robot")
    assert not ach.got("pitch_perfect")
    ach.voice_picked(ach.PITCH_VOICES[-1])
    assert ach.got("pitch_perfect")


def test_the_hunt_goals_can_be_reached():
    assert ach.max_score() >= ach.BY_ID["hall_of_famer"].goal
    assert sum(a.hidden for a in ach.ALL) >= ach.BY_ID["trophy_cabinet"].goal
    assert sum(not a.hidden for a in ach.ALL) <= 30   # still mostly secret


def test_repeat_counts_each_time_round(window, cfg):  # noqa: F811
    pc = window.playctl
    for __ in range(10):
        pc._count_loop("s0", 0.95)
        pc._count_loop("s0", 0.05)
    assert ach.got("stuck_in_my_head")


def test_a_seek_to_another_song_starts_the_count_again(window, cfg):  # noqa: F811
    pc = window.playctl
    pc._count_loop("s0", 0.95)
    pc._count_loop("s1", 0.05)
    assert ach.value("repeat_loops") == 0


def test_the_usage_tick_counts_pictures_and_never_raises(window, cfg):  # noqa: F811
    for m in window.cfg.sounds:
        m.image = "pic.png"
    window._tick_achievements()
    assert ach.value("pictured") == len(window.cfg.sounds) > 0
    window.tick_usage()


def test_press_again_to_stop_counts(window, cfg, monkeypatch):  # noqa: F811
    window.cfg.press_again_stops = True
    sid = window.cfg.sounds[0].id
    window.cfg.sounds[0].mode = "solo"
    monkeypatch.setattr(window.playctl, "_on_or_coming", lambda s: True)
    window.playctl.press(sid)
    assert ach.value("press_stop") == 1
