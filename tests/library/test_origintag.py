"""Where a sound came from, kept in the tags of its own file (sounds/soundfiles/origintag.py): every
format the library saves holds it, the audio and the tags already there stay as they
were, and a file that can't take it is left alone."""
import os

import numpy as np
import pytest
import soundfile as sf

from engine.playback.engine import SR
from soundboard.sounds.soundfiles import files, origintag
from soundboard.sounds import library
from soundboard.sounds.storage import shrink
from soundboard.online.network import quality
from soundboard.online.services import store
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen
from test_sourceinfo import SRC

FORMATS = {"mp3": ("MP3", None), "flac": ("FLAC", "PCM_16"), "ogg": ("OGG", "VORBIS"),
           "opus": ("OGG", "OPUS"), "wav": ("WAV", "PCM_16"), "aiff": ("AIFF", "PCM_16")}

@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


every = pytest.mark.parametrize("ext", FORMATS)


def _sound(path, title="", secs=1.0):
    t = np.arange(int(SR * secs)) / SR
    x = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    fmt, sub = FORMATS[path.suffix[1:]]
    with sf.SoundFile(path, "w", SR, 2, format=fmt, subtype=sub) as f:
        if title:
            f.title, f.artist = title, "Somebody"
        for at in range(0, len(x), SR):   # (libsndfile overflows on a long Vorbis write)
            f.write(np.stack([x, -x], axis=1)[at:at + SR])
    return path


@every
def test_written_read_changed_and_taken_out(tmp_path, ext):
    p = _sound(tmp_path / f"Song.{ext}", "My title")
    first = p.read_bytes()
    audio, _sr = sf.read(p, dtype="float32")
    odd = dict(SRC, title="Déjà vu 日本 🐰", link="https://example.com/é")
    for src in (SRC, odd, dict(odd, title="x" * 290)):
        origintag.write(p, src)
        assert origintag.read(p) == src
        assert np.array_equal(sf.read(p, dtype="float32")[0], audio)   # sample for sample
        with sf.SoundFile(p) as f:
            assert (f.title, f.artist) == ("My title", "Somebody")
    origintag.write(p, {})
    assert origintag.read(p) == {} and b"example.com" not in p.read_bytes()
    if ext != "aiff":   # (libsndfile's own AIFF has an odd chunk laid out its own way)
        assert len(p.read_bytes()) == len(first)
    assert np.array_equal(sf.read(p, dtype="float32")[0], audio)
    assert [f.name for f in tmp_path.iterdir()] == [p.name]   # nothing left beside it


@every
def test_a_comment_of_its_own_stays(tmp_path, ext):
    p = tmp_path / f"Song.{ext}"
    fmt, sub = FORMATS[ext]
    with sf.SoundFile(p, "w", SR, 2, format=fmt, subtype=sub) as f:
        f.comment = "mine"
        f.write(np.zeros((SR, 2), np.float32))
    origintag.write(p, SRC)
    origintag.write(p, {})
    with sf.SoundFile(p) as f:
        assert f.comment == "mine"


@pytest.mark.parametrize("version", [3, 4])
def test_an_mp3s_frames_and_picture_stay(tmp_path, version):
    p = _sound(tmp_path / "Song.mp3")
    size = origintag._sync if version == 4 else (lambda n: n.to_bytes(4, "big"))
    frames = b"".join(k + size(len(v)) + b"\0\0" + v for k, v in (
        (b"TIT2", b"\0Name"), (b"APIC", b"\0image/png\0\3\0" + bytes(range(256)) * 9)))
    tag = b"ID3" + bytes((version, 0, 0)) + origintag._sync(len(frames) + 50) + frames
    audio = p.read_bytes()
    p.write_bytes(tag + b"\0" * 50 + audio)   # (padding, as most programs leave)
    origintag.write(p, SRC)
    now = p.read_bytes()
    assert origintag.read(p) == SRC and frames in now and now.endswith(audio)
    assert now[3] == version


@pytest.mark.parametrize("name,data", [
    ("a.m4a", b"\0\0\0\x18ftypM4A "), ("a.mp3", b"ID3\2\0\0\0\0\0\0rest"),
    ("a.mp3", b"ID3\3\0\x80\0\0\0\0rest"), ("a.mp3", b"ID3\3\0\0\0\0\x7f\x7fshort"),
    # ID3v2.4 with a plain size where it should be a syncsafe one, as some programs write
    ("a.mp3", b"ID3\4\0\0\0\0\2\x14TIT2\0\0\1\x0a\0\0" + b"\0" + b"x" * 265),
    ("a.flac", b"fLaC\x84\xff\xff\xff"), ("a.ogg", b"OggS\0"), ("a.ogg", b""),
    ("a.wav", b"RIFF\xff\xff\xff\xffWAVE"), ("a.wav", b"RF64\0\0\0\0WAVEds64"),
    ("a.wav", b"RIFF\x0c\0\0\0WAVEdata\xff\0\0\0")])
def test_what_it_doesnt_know_is_left_alone(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    with pytest.raises(origintag.Unsupported):
        origintag.write(p, SRC)
    assert p.read_bytes() == data and origintag.read(p) == {}
    assert len(list(tmp_path.iterdir())) == 1


def test_a_damaged_or_cut_file_never_changes(tmp_path):
    for ext in FORMATS:
        good = _sound(tmp_path / f"Song.{ext}", "T").read_bytes()
        p = tmp_path / f"cut.{ext}"
        for n in (*range(0, 120, 7), len(good) // 2):
            p.write_bytes(good[:n])
            try:
                origintag.write(p, SRC)
            except (origintag.Unsupported, OSError):
                assert p.read_bytes() == good[:n]
            else:   # (cut after its tags, or an MP3 with none: all still there)
                assert origintag.read(p) == SRC
                origintag.write(p, {})
                assert len(p.read_bytes()) == n and p.read_bytes()[-2:] == good[:n][-2:]


def test_a_full_disk_or_an_open_file_leaves_it_as_it_was(tmp_path, monkeypatch):
    p = _sound(tmp_path / "Song.mp3")
    was = p.read_bytes()
    with monkeypatch.context() as mp:
        def full(*_a):
            raise OSError(28, "No space left on device")
        mp.setattr(origintag.shutil, "copyfileobj", full)
        with pytest.raises(OSError):
            origintag.write(p, SRC)
    with monkeypatch.context() as mp:
        def locked(*_a):
            raise PermissionError(13, "in use")
        mp.setattr(origintag.os, "replace", locked)
        with pytest.raises(OSError):
            origintag.write(p, SRC)
    assert p.read_bytes() == was and len(list(tmp_path.iterdir())) == 1


def test_a_read_only_file_keeps_the_info_on_the_sound_only(app_dir, tmp_path, monkeypatch):
    src = _sound(tmp_path / "id.mp3")
    monkeypatch.setattr(origintag.os, "replace",
                        lambda *_a: (_ for _ in ()).throw(PermissionError(13, "no")))
    m, _d = library.import_file(str(src), "#1", name="Song", source=dict(SRC))
    assert m.source == SRC and origintag.read(m.file) == {}
    assert [f.name for f in (app_dir / "sounds").rglob("*") if f.is_file()] == ["Song.mp3"]


@pytest.mark.parametrize("save_format", ["mp3", "flac"])
def test_a_converted_download_has_it_in_the_file(app_dir, tmp_path, monkeypatch, save_format):
    monkeypatch.setattr(quality, "current", quality.Prefs(save_format=save_format))
    src = _sound(tmp_path / "id.wav").rename(tmp_path / "id.au")   # (not one kept as it is)
    m, _d = library.import_file(str(src), "#1", name="Song", source=dict(SRC))
    assert m.file.endswith(save_format) and origintag.read(m.file) == SRC


def test_switched_off_nothing_goes_in_or_comes_out(app_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(quality, "current", quality.Prefs(keep_source=False))
    src = _sound(tmp_path / "id.mp3")
    m, _d = library.import_file(str(src), "#1", source={})
    assert m.source == {} and origintag.read(m.file) == {}
    origintag.write(src, SRC)
    m, _d = library.import_file(str(src), "#1")
    assert m.source == {}


def test_edits_and_shrinking_keep_it(app_dir, tmp_path):
    p = _sound(tmp_path / "Song.wav", secs=2)
    origintag.write(p, SRC)
    data = np.zeros((SR, 2), np.float32)
    assert origintag.read(files.save_edited_copy(p, data)) == SRC
    assert origintag.read(files.save_edit_mp3(p, data)) == SRC
    home = library.SOUNDS_DIR / "YouTube"
    home.mkdir(parents=True)
    wave = p.rename(home / "Song.wav")
    s = shrink.Shrinker([shrink.Candidate(wave, ["a"], wave.stat().st_size, 2.0, 1)],
                        lambda old, new: None)
    assert s.run().shrunk == 1
    assert origintag.read(home / "Song.mp3") == SRC


def test_a_backup_brings_it_back(app_dir, tmp_path):
    from soundboard.core.userdata import backup
    m, _d = library.import_file(str(_sound(tmp_path / "id.mp3")), "#1", name="Song",
                                source=dict(SRC))
    z = tmp_path / "board.zip"
    backup.export(z, [m])
    [back] = backup.install(backup.read(z), set()).sounds
    assert back.source == SRC


@every
def test_the_same_sound_is_still_known_with_its_tag(tmp_path, ext, monkeypatch):
    p = _sound(tmp_path / f"Song.{ext}", secs=0.5 if ext in ("wav", "aiff") else 1)
    origintag.write(p, {"link": "https://example.com"})
    origintag.write(p, {})   # (laid out the way it writes it)
    was = files.fingerprint(str(p))
    origintag.write(p, SRC)
    assert files.fingerprint(str(p)) == was
    monkeypatch.setattr(files, "FP_PART", 1000)   # (a long one: only its two ends count)
    long = files.fingerprint(str(p))
    origintag.write(p, {})
    assert files.fingerprint(str(p)) == long != was


def test_the_store_never_gets_the_link(tmp_path, monkeypatch):
    p = _sound(tmp_path / "Song.mp3")
    plain = p.read_bytes()
    assert origintag.bytes_without(p) == plain
    origintag.write(p, SRC)
    sent = []
    monkeypatch.setattr(store, "_request", lambda *a, **_k: sent.append(a[3]) or b'{"id": "1"}')
    store.upload("me", str(p), "Song")
    assert plain in sent[0] and b"youtube.com" not in sent[0]


def test_leftovers_of_a_crash_go(app_dir):
    d = library.SOUNDS_DIR / "YouTube"
    d.mkdir(parents=True)
    old, new = d / "a.mp3.tagging-1a2b", d / "b.mp3.tagging-1a2b"
    for p in (old, new):
        p.write_bytes(b"x")
    os.utime(old, (0, 0))
    files.clear_edits(library.Config())
    assert not old.exists() and new.exists()


def _wait(qapp, done):
    import time
    end = time.monotonic() + 15
    while not done() and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert done()


def test_delete_info_clears_the_file_and_says_so_when_it_cant(window, qapp, tmp_path,
                                                               monkeypatch):
    m, data = library.import_file(str(_sound(tmp_path / "id.mp3")), "#1", name="Song",
                                  source=dict(SRC))
    window.cfg.sounds.append(m)
    window._meta[m.id] = m
    was, m.source = m.source, {}
    window.srcctl.forget(m, was)
    _wait(qapp, lambda: origintag.read(m.file) == {})
    assert m.source == {}
    origintag.write(m.file, SRC)
    said = []
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: said.append(text))

    def locked(*_a):
        raise OSError(13, "in use")
    monkeypatch.setattr(origintag, "write", locked)
    window.srcctl.forget(m, was)
    _wait(qapp, lambda: said)
    assert m.source == SRC and "Song" in said[0]


JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 4 + b"\xff\xd9"   # (only stored, never shown)


@pytest.mark.parametrize("ext", ["mp3", "wav", "aiff"])
def test_cover_picture_added_once_and_kept(tmp_path, ext):
    p = _sound(tmp_path / f"Song.{ext}", "My title")
    audio, _sr = sf.read(p, dtype="float32")
    origintag.write(p, SRC)
    origintag.write_cover(p, JPEG)
    assert p.read_bytes().count(b"APIC") == 1
    assert b"image/jpeg\0\x03\0" + JPEG in p.read_bytes()   # the front cover, whole
    assert origintag.read(p) == SRC
    assert np.array_equal(sf.read(p, dtype="float32")[0], audio)
    with sf.SoundFile(p) as f:
        assert f.title == "My title"
    origintag.write_cover(p, b"\xff\xd8 another \xff\xd9")   # one of its own stays
    assert JPEG in p.read_bytes() and b"another" not in p.read_bytes()
    origintag.write(p, {})   # Delete info: the picture isn't where it came from
    assert origintag.read(p) == {} and JPEG in p.read_bytes()
    assert [f.name for f in tmp_path.iterdir()] == [p.name]


def test_no_cover_in_other_formats(tmp_path):
    p = _sound(tmp_path / "Song.flac")
    first = p.read_bytes()
    with pytest.raises(origintag.Unsupported):
        origintag.write_cover(p, JPEG)
    assert p.read_bytes() == first


def test_a_download_saved_as_mp3_gets_its_thumbnail_as_cover(app_dir, qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QColor, QImage
    from soundboard.sounds.boards import thumbs
    monkeypatch.setattr(quality.current, "save_format", "mp3")
    pic = QImage(1920, 1080, QImage.Format.Format_RGB32)
    pic.fill(QColor("#c04020"))
    pic.save(str(tmp_path / "thumb.webp"))
    cover = thumbs.cover_jpeg(tmp_path / "thumb.webp")
    back = QImage.fromData(cover)
    assert (back.width(), back.height()) == (thumbs.COVER_MAX, 720)
    meta, _data = library.import_file(str(_sound(tmp_path / "dl.mp3", secs=40)), "#888",
                                      name="Song", folder="YouTube", source=SRC, cover=cover)
    assert meta.file.endswith(".mp3")
    assert cover in open(meta.file, "rb").read() and origintag.read(meta.file) == SRC


def test_add_after_preview_still_gets_a_cover_and_the_usual_tags(app_dir, qapp, tmp_path,
                                                                 monkeypatch):
    """Preview downloads without the thumbnail, and Add then imports that same file: the
    song's cover is the picture the pad gets, and music players and Explorer see the
    title, artist, year and the rest the text file used to have."""
    from PySide6.QtGui import QColor, QImage
    from soundboard.sounds.library import Config
    from soundboard.sounds.soundfiles import sourceinfo
    from soundboard.sounds.boards import thumbs
    from soundboard.features.sounds import linkbar
    from test_sourceinfo import INFO
    monkeypatch.setattr(quality.current, "save_format", "mp3")
    dl = tmp_path / "dl"
    dl.mkdir()
    path = _sound(dl / "dQw4w9WgXcQ.mp3", secs=40)
    sourceinfo.save_for(dl, INFO, INFO["webpage_url"])   # (no thumbnail beside it)
    pic = QImage(480, 360, QImage.Format.Format_RGB32)
    pic.fill(QColor("#2050c0"))
    monkeypatch.setattr(linkbar.thumbs, "youtube_cover", lambda url, sid: thumbs.store(pic, sid))
    monkeypatch.setattr(linkbar, "fingerprint", lambda p: "")
    added = []
    monkeypatch.setattr(linkbar, "import_file",
                        lambda *a, **kw: added.append(library.import_file(*a, **kw)) or added[-1])

    class Eng:
        def prepare(self, *a):
            pass
    bar = linkbar.LinkBar(engine=Eng(), cfg=Config(), color_for=lambda: "#fff", known_for=dict)
    bar._work("add", INFO["webpage_url"], ("preview", path), "#fff", {}, False)
    meta = added[0][0]
    data = open(meta.file, "rb").read()
    assert meta.image and b"APIC\0" in data and b"image/jpeg\0\x03\0\xff\xd8" in data
    assert origintag.read(meta.file)["link"] == INFO["webpage_url"]
    for frame in (b"TIT2", b"TPE1", b"TYER", b"TPUB", b"WOAS", b"WOAR", b"COMM",
                  b"TIT3", b"TIT1", b"TENC"):
        assert frame in data[:data.index(b"APIC")]
    assert INFO["title"].encode() in data and b"Rick Astley" in data and b"Views:" in data


@pytest.mark.parametrize("ext", ["mp3", "flac", "ogg", "opus"])   # (what libsndfile reads tags of)
def test_the_usual_tags_are_written_and_taken_out_again(tmp_path, ext):
    p = _sound(tmp_path / f"Song.{ext}")
    first = p.read_bytes()
    origintag.write(p, SRC)
    with sf.SoundFile(p) as f:
        assert (f.title, f.artist) == (SRC["title"], SRC["channel"])
        assert f.date.startswith("2009") and f.comment == "https://youtu.be/dQw4w9WgXcQ"
    origintag.write(p, {})
    assert p.read_bytes() == first
    with sf.SoundFile(p) as f:
        assert (f.title, f.artist, f.comment) == ("", "", "")


@pytest.mark.parametrize("ext", ["mp3", "flac"])
def test_one_thing_a_tag_and_all_gone_again_in_another_language(tmp_path, monkeypatch, ext):
    """Explorer's Properties shows one short line of a tag: each holds one thing."""
    p = _sound(tmp_path / f"Song.{ext}")
    first = p.read_bytes()
    origintag.write(p, SRC)
    for said in (b"Uploaded: 2009-10-25", b"Views: 1,700,000,000 (when added)",
                 b"Added: 2026-10-11"):
        assert p.read_bytes().count(said) == 1
    monkeypatch.setattr(origintag, "_", lambda text, **kw: "日本 " + kw.get("n", ""))
    origintag.write(p, {})   # tagged in English, taken out in another language
    assert p.read_bytes() == first
