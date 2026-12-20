"""Settings > Data & quality: low data mode, download / video formats, the radio cap."""
import pytest
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel

from soundboard.sounds import library
from soundboard.online.network import quality
from soundboard.features.radio import radio
from soundboard.online.youtube import ytdl
from soundboard.features.settings.settings import SettingsDialog
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


@pytest.fixture(autouse=True)
def fresh_prefs():
    quality.load({})
    yield
    quality.load({})


def test_saved_prefs_load_and_odd_values_keep_their_defaults():
    p = quality.from_raw({"download": "small", "radio_kbps": 64, "patient": True,
                          "save_video": 1, "video_height": 999, "web_extras": "no"})
    assert (p.download, p.radio_kbps, p.patient) == ("small", 64, True)
    assert p.save_video is False and p.video_height == 720 and p.web_extras is True
    assert quality.from_raw({"download": "huge", "radio_kbps": 5}).to_raw() == \
        quality.Prefs().to_raw()
    assert quality.from_raw(None).to_raw() == quality.Prefs().to_raw()


def test_low_data_mode_is_every_choice_at_its_lightest():
    assert not quality.current.low_data
    quality.change(**quality.LOW)
    assert quality.current.low_data
    quality.change(radio_kbps=128)     # one choice back up: no longer "low data"
    assert not quality.current.low_data
    quality.change(**quality.NORMAL)
    assert quality.current.to_raw() == quality.Prefs().to_raw()


def test_radio_cap_keeps_stations_under_it_and_unknown_ones():
    st = [radio.Station(uuid=str(k), name=str(k), url="http://example.com/s", bitrate=k)
          for k in (0, 32, 64, 128, 320)]
    assert radio.fits(st) == st and radio._kbps_query() == ""
    quality.change(radio_kbps=64)
    assert [s.bitrate for s in radio.fits(st)] == [0, 32, 64]
    assert radio._kbps_query() == "&bitrateMax=64"
    assert radio._patience() == 1.0
    quality.change(patient=True)
    assert radio._patience() > 1.0


def test_download_format_follows_the_quality(monkeypatch):
    monkeypatch.setattr(ytdl.net, "ytdlp_proxy", lambda *a, **k: None)
    assert ytdl._opts()["format"] == "bestaudio/best"
    quality.change(download="small")
    assert ytdl._opts()["format"].startswith("bestaudio[abr<=")
    assert ytdl._opts()["max_filesize"] == ytdl.MAX_BYTES


def test_video_merges_with_ffmpeg_and_falls_back_to_single_files(monkeypatch):
    monkeypatch.setattr(ytdl.net, "ytdlp_proxy", lambda *a, **k: None)
    quality.change(video_height=480)
    monkeypatch.setattr(library, "_ffmpeg", lambda: "ffmpeg.exe")
    o = ytdl._opts(video=True)
    assert o["format"].startswith("bv*[height<=480]") and o["merge_output_format"] == "mp4"
    assert o["ffmpeg_location"] == "ffmpeg.exe" and o["max_filesize"] == ytdl.VIDEO_MAX_BYTES
    monkeypatch.setattr(library, "_ffmpeg", lambda: None)
    o = ytdl._opts(video=True)
    assert "+" not in o["format"] and "merge_output_format" not in o
    assert o["format"].startswith("b[height<=480]")


@pytest.mark.parametrize("ff", ["ffmpeg.exe", None])
def test_video_falls_back_to_the_sound_when_no_video_fits(monkeypatch, ff):
    """SoundCloud has no video, and YouTube has no single files with both (so without
    ffmpeg none fits): the format ends in the sound alone, else yt-dlp says "Requested
    format is not available" and the whole Add fails."""
    monkeypatch.setattr(ytdl.net, "ytdlp_proxy", lambda *a, **k: None)
    monkeypatch.setattr(library, "_ffmpeg", lambda: ff)
    assert ytdl._opts(video=True)["format"].endswith("/bestaudio/best")
    quality.change(download="small")
    assert ytdl._opts(video=True)["format"].endswith("/" + quality.current.audio_format())


def test_save_video_copies_under_the_title_without_clobbering(tmp_path):
    quality.change(video_dir=str(tmp_path / "vids"))
    src = tmp_path / "abc.mp4"
    src.write_bytes(b"video")
    a = ytdl.save_video(src, 'A: "Song" / live')
    b = ytdl.save_video(src, 'A: "Song" / live')
    assert a.parent == tmp_path / "vids" and a.read_bytes() == b"video"
    assert a != b and b.name.endswith("(2).mp4") and src.exists()
    audio = tmp_path / "abc.m4a"
    audio.write_bytes(b"x")
    assert ytdl.save_video(audio, "Song") is None     # the site only gave the sound


def test_settings_page_switches_low_data_mode_and_saves_it(window):  # noqa: F811
    d = SettingsDialog(window, "data")
    page = d.tabs.currentWidget().widget()
    assert {"Low data mode", "Downloads", "Radio", "Sounds from the web"} <= {
        lb.text() for lb in page.findChildren(QLabel)}
    assert not d.data_low.isChecked()
    assert not d._data_widgets["video_height"].isEnabled()   # until videos are kept
    d.data_low.setChecked(True)
    assert quality.current.low_data and window.cfg.data["download"] == "small"
    assert d._data_widgets["radio_kbps"].currentData() == quality.LOW_RADIO_KBPS
    assert not d._data_widgets["web_extras"].isChecked()
    d._data_widgets["download"].setCurrentIndex(0)           # one back to best
    assert not d.data_low.isChecked() and quality.current.download == "best"
    box = next(b for b in page.findChildren(QCheckBox) if b.text() == "Also save the video")
    box.setChecked(True)
    assert window.cfg.data["save_video"] and d._data_widgets["video_height"].isEnabled()
    assert isinstance(d._data_widgets["video_height"], QComboBox)
    keep = next(b for b in page.findChildren(QCheckBox)
                if b.text() == "Remember where it came from")
    assert keep.isChecked() and quality.current.keep_source       # on by default
    inside = next(b for b in page.findChildren(QCheckBox)
                  if b.text() == "Keep it inside the sound file")
    assert inside.isChecked() and quality.current.info_in_file    # on by default
    inside.setChecked(False)
    assert window.cfg.data["info_in_file"] is False and not quality.current.info_in_file
    inside.setChecked(True)
    keep.setChecked(False)
    assert window.cfg.data["keep_source"] is False and not quality.current.keep_source
    assert not inside.isEnabled()   # nothing to keep anywhere
    d.data_low.setChecked(True)                                  # not part of low data
    assert not quality.current.keep_source
    d.close()


def test_sounds_are_saved_as_the_picked_format(app_dir, tmp_path):
    import numpy as np
    import soundfile as sf
    x = np.zeros((library.SR // 10, 2), np.float32)
    assert quality.current.save_format == "mp3"               # the default
    assert library.save_clip(x, "a", "#1")[0].file.endswith(".mp3")
    quality.change(save_format="flac")
    clip = library.save_clip(x, "b", "#1")[0]
    assert clip.file.endswith(".flac") and sf.info(clip.file).subtype == "PCM_16"
    src = tmp_path / "video.mp4"                                # needs converting
    sf.write(tmp_path / "v.wav", x, library.SR)
    (tmp_path / "v.wav").rename(src)
    real = library._read
    library._read, was = (lambda p, *a, **k: (real(p)[0], True)), library._read
    try:
        assert library.import_file(str(src), "#1")[0].file.endswith(".flac")
    finally:
        library._read = was
    assert quality.from_raw({"save_format": "wav"}).save_format == "mp3"


def test_a_newer_versions_data_settings_are_kept_on_a_change():
    quality.load({"download": "small", "from_newer": 3})
    assert quality.change(patient=True)["from_newer"] == 3


def test_settings_page_picks_the_sound_quality(window):  # noqa: F811
    d = SettingsDialog(window, "storage")
    sq = d.storage_quality
    assert [sq.itemData(i) for i in range(sq.count())] == list(quality.SOUND_QUALITIES)
    assert sq.currentData() == "high"                         # the default: as always
    sq.setCurrentIndex(sq.findData("original"))
    assert quality.current.save_format == "flac" and window.cfg.data["save_format"] == "flac"
    sq.setCurrentIndex(sq.findData("small"))
    assert window.cfg.data["save_format"] == "mp3" and window.cfg.data["mp3_quality"] == "small"
    assert quality.current.sound_quality == "small"
    d.close()


def _ff(monkeypatch, state, why=""):
    """The FFmpeg check (MainWindow.check_ffmpeg) found ``state``."""
    from soundboard.online.tools import ffmpegget
    h = ffmpegget.Health(state, "9.0.1" if state == ffmpegget.OK else "", why=why)
    monkeypatch.setattr(ffmpegget, "_last", h)
    return h


def _data_page(window):  # noqa: F811
    """Settings > Updates, where FFmpeg's row is."""
    window.setctl.open_settings("updates")   # Settings is a page in the window
    return window.setctl._settings_dlg


def test_settings_always_shows_ffmpeg_and_what_to_do(window, monkeypatch):  # noqa: F811
    from soundboard.online.tools import ffmpegget
    d = None
    for state, pill, button in ((ffmpegget.OK, "Working: version 9.0.1", "Reinstall"),
                                (ffmpegget.MISSING, "Missing", "Get FFmpeg"),
                                (ffmpegget.BROKEN, "Won't start", "Fix it")):
        _ff(monkeypatch, state, "some of its files are gone")
        d = _data_page(window)
        d.privacy._ffmpeg_sync()
        assert not d.ff_box.isHidden() and d.ff_state.text() == pill
        assert not d.btn_ffmpeg.isHidden() and d.btn_ffmpeg.text() == button
        if state == ffmpegget.BROKEN:
            assert "some of its files are gone" in d.ff_note.text()


def test_settings_says_why_it_wasnt_got_but_still_offers_it(window, monkeypatch):  # noqa: F811
    from soundboard.online.tools import ffmpegget
    from soundboard.online.network import net
    _ff(monkeypatch, ffmpegget.MISSING)
    net.configure_features(["ffmpeg_download"])
    d = _data_page(window)
    d.privacy._ffmpeg_sync()
    assert d.btn_ffmpeg.text() == "Get FFmpeg" and not d.btn_ffmpeg.isHidden()
    assert "switched off" in d.ff_note.text()
    net.configure_features()


def test_settings_checks_ffmpeg_when_nobody_has_yet(window, qapp):  # noqa: F811
    from conftest import process_events
    from soundboard.online.tools import ffmpegget
    assert ffmpegget.last() is None
    d = _data_page(window)
    process_events(qapp, lambda: d.ff_state.text() not in ("", "Checking…"))
    assert d.ff_state.text() == "Working: version 7.1"   # (conftest's FFmpeg works)


def test_settings_follows_the_download_and_a_fix(window, monkeypatch):  # noqa: F811
    from soundboard.online.tools import ffmpegget
    _ff(monkeypatch, ffmpegget.MISSING)
    window.setctl.open_settings("data")   # its video hint follows FFmpeg too
    d = _data_page(window)                # FFmpeg's row: Updates > Helper programs
    d.privacy._ffmpeg_sync()
    assert "360p" in d._save_video_hint.text()
    window.ffctl.getting, window.ffctl.percent = True, 42
    window.ffctl.news()
    assert "42%" in d.ff_note.text() and d.btn_ffmpeg.text() == "Getting FFmpeg…"
    h = _ff(monkeypatch, ffmpegget.OK)
    window.ffctl.getting = False
    window.ffctl.on_answer(h, "")               # the fix worked
    assert d.ff_state.text() == "Working: version 9.0.1" and d.btn_ffmpeg.text() == "Reinstall"
    assert "ready" in d.ff_note.text() and "360p" not in d._save_video_hint.text()


def test_updates_shows_ffmpeg_working_when_opened_first(window, monkeypatch):  # noqa: F811
    from soundboard.online.tools import ffmpegget
    _ff(monkeypatch, ffmpegget.OK)
    d = _data_page(window)   # straight to Updates: Data & quality never built
    assert d.ff_state.text() == "Working: version 9.0.1" and d.btn_ffmpeg.text() == "Reinstall"


def _song(path, secs=6.0):
    """A noisy stereo clip at SR: loud enough that the MP3 sizes differ like music's."""
    import numpy as np
    import soundfile as sf
    rng = np.random.default_rng(1)
    t = np.arange(int(library.SR * secs)) / library.SR
    x = 0.3 * np.sin(2 * np.pi * 220 * t)[:, None] + 0.1 * rng.standard_normal((len(t), 2))
    sf.write(path, x.astype(np.float32), library.SR)
    return x.astype(np.float32)


def test_the_mp3_quality_picks_the_files_size(app_dir, tmp_path):
    import os
    x = _song(tmp_path / "s.wav")
    sizes = {}
    for q in ("high", "good", "small", "tiny"):
        quality.change(**quality.quality_fields(q))
        sizes[q] = os.path.getsize(library.save_clip(x, q, "#1")[0].file)
    assert sizes["high"] > sizes["good"] > sizes["small"] > sizes["tiny"]
    quality.change(**quality.quality_fields("original"))
    assert library.save_clip(x, "o", "#1")[0].file.endswith(".flac")
    assert quality.current.sound_quality == "original"


def test_a_file_from_the_pc_is_resaved_only_when_it_comes_out_smaller(app_dir, tmp_path):
    """High (the default, as before): a WAV from the PC stays a WAV. Below it, a WAV is
    saved as an MP3 at that size; a file already about that small stays as it is."""
    from pathlib import Path
    wav = tmp_path / "big.wav"
    _song(wav)
    assert quality.current.mp3_quality == "high"
    assert library.import_file(str(wav), "#1")[0].file.endswith(".wav")
    quality.change(**quality.quality_fields("good"))
    meta = library.import_file(str(wav), "#1")[0]
    assert meta.file.endswith(".mp3") and Path(meta.file).stat().st_size < wav.stat().st_size
    small = Path(meta.file)                                   # an MP3 at "good" already
    assert library.import_file(str(small), "#1")[0].file.endswith(".mp3")
    assert not library.decoding.shrinks(small)
    linked = library.import_file(str(wav), "#1", copy=False)[0]   # a link: never touched
    assert linked.file == str(wav.absolute())


def test_old_settings_keep_the_quality_they_had():
    assert quality.from_raw({"save_format": "mp3"}).sound_quality == "high"
    assert quality.from_raw({"save_format": "flac"}).sound_quality == "original"
    assert quality.from_raw({"mp3_quality": "loud"}).mp3_quality == "high"


def test_the_library_presets():
    assert quality.preset_of("high", True) == "balanced"      # the defaults: as always
    assert quality.preset_of(quality.Prefs().sound_quality, True) == "balanced"
    assert quality.preset_of("original", True) == "best"
    assert quality.preset_of("small", False) == "small"
    assert quality.preset_of("good", True) == ""              # their own mix
    assert quality.song_mb("tiny") < quality.song_mb("good") < quality.song_mb("original")
    sizes = [quality.song_words(q) for q in quality.SOUND_QUALITIES]
    assert len(set(sizes)) == len(sizes) and "." not in "".join(sizes)   # each its own
