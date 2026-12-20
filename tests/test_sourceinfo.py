"""A sound downloaded from YouTube, YouTube Music, TikTok or SoundCloud keeps where it
came from (link, channel, upload date, length, views) out of the download's own reply,
as SoundMeta.source and in the tags of its audio file; the pad menu opens, copies or
shows it. Other sounds get none of it."""
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from soundboard.sounds import library
from soundboard.sounds.soundfiles import origintag, sourceinfo
from soundboard.core.userdata import trash
from soundboard.online.youtube import ytdl
from engine.playback.engine import SR
from soundboard.sounds.library import Config, SoundMeta

INFO = {"id": "dQw4w9WgXcQ", "title": "Never Gonna Give You Up (Official Video)",
        "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "channel": "Rick Astley", "channel_url": "https://www.youtube.com/channel/UCuAXF",
        "upload_date": "20091025", "duration": 213, "view_count": 1700000000,
        "like_count": 18000000, "comment_count": 2300000}
SRC = {"site": "youtube", "link": INFO["webpage_url"], "title": INFO["title"],
       "channel": "Rick Astley", "channel_link": INFO["channel_url"],
       "uploaded": "2009-10-25", "seconds": 213, "views": 1700000000, "added": "2026-10-11"}


def _wav(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.zeros((SR // 5, 2), np.float32), SR, subtype="PCM_16")
    return path


def test_picks_the_easy_fields_and_never_likes_or_comments():
    src = sourceinfo.pick(INFO, "https://youtu.be/dQw4w9WgXcQ")
    assert {k: v for k, v in src.items() if k != "added"} == {
        k: v for k, v in SRC.items() if k != "added"}
    assert "likes" not in json.dumps(src) and "comment" not in json.dumps(src)


@pytest.mark.parametrize("url,site", [
    ("https://music.youtube.com/watch?v=abc", "ytmusic"),
    ("https://www.tiktok.com/@a/video/1", "tiktok"),
    ("https://soundcloud.com/a/b", "soundcloud"),
    ("https://m.youtube.com/watch?v=abc", "youtube")])
def test_each_kept_site(url, site):
    assert sourceinfo.pick({"webpage_url": url}, url)["site"] == site


@pytest.mark.parametrize("url,key,name", [
    ("https://www.instagram.com/reel/1", "instagram", "Instagram"),
    ("https://x.com/a/status/1", "x", "X"), ("https://vimeo.com/1", "vimeo", "Vimeo"),
    ("https://www.myinstants.com/media/sounds/a.mp3", "myinstants", "Myinstants"),
    ("https://www.some-other-site.example/v/1", "web", "some-other-site.example")])
def test_every_download_site_keeps_it_named_after_the_site(url, key, name):
    src = sourceinfo.pick({"webpage_url": url, "title": "x"}, url)
    assert src["site"] == key and sourceinfo.site_name(src) == name


@pytest.mark.parametrize("url", ["", "file:///C:/x.mp3", "C:/Music/x.mp3", "ftp://a/b"])
def test_not_a_web_link_keeps_nothing(url):
    assert sourceinfo.pick({"title": "x"}, url) == {}


def test_a_stored_source_is_cleaned():
    assert sourceinfo.clean(SRC) == SRC
    assert sourceinfo.clean({"link": "javascript:alert(1)", "site": "youtube"}) == {}
    assert sourceinfo.clean({"link": "https://a.example/w", "site": "youtube"})["site"] == "web"
    assert sourceinfo.clean("nonsense") == {} and sourceinfo.clean(None) == {}
    odd = sourceinfo.clean({"link": SRC["link"], "site": "bogus", "views": -3,
                            "channel_link": "file:///c:/x"})
    assert odd == {"link": SRC["link"], "site": "youtube"}


def _old_txt(audio) -> Path:
    """The text file an older version put next to a sound's audio."""
    p = Path(audio).with_suffix(".txt")
    p.write_text(f"Title:  x\nLink:   {SRC['link']}\n", encoding="utf-8-sig")
    return p


def test_only_our_own_text_file_is_ever_removed(tmp_path):
    audio = tmp_path / "Song.mp3"
    txt = _old_txt(audio)
    sourceinfo.remove(audio, {})
    sourceinfo.remove(audio, dict(SRC, link="https://youtu.be/another"))
    assert txt.exists()
    sourceinfo.remove(audio, SRC)
    assert not txt.exists()
    txt.write_text("the words of the song", encoding="utf-8")   # the user's
    sourceinfo.remove(audio, SRC)
    assert txt.exists()


def test_the_download_leaves_its_info_for_the_link_bar(tmp_path):
    f = tmp_path / "dQw4w9WgXcQ.webm"
    f.write_bytes(b"x")
    path, title = ytdl._found(INFO["webpage_url"], tmp_path, f, INFO)
    assert (path, title) == (f, "Never Gonna Give You Up")
    assert sourceinfo.read_from(tmp_path)["link"] == INFO["webpage_url"]
    other = tmp_path / "other"
    other.mkdir()
    g = other / "a.mp3"
    g.write_bytes(b"x")
    ytdl._found("C:/not/a/link.mp3", other, g, {"title": "a"})
    assert sourceinfo.read_from(other) == {}


def test_the_source_follows_the_sound_in_its_file(app_dir, tmp_path):
    m, _d = library.import_file(str(_wav(tmp_path / "id.wav")), "#1", name="Song",
                                folder="YouTube", source=dict(SRC))
    assert m.source == SRC and origintag.read(m.file) == SRC
    assert Config(sounds=[m]).save()
    assert Config.load().sounds[0].source == SRC   # kept in the settings
    copy = library.duplicate(m, "Song copy")
    assert copy.source == SRC and origintag.read(copy.file) == SRC
    library.delete_file(copy)
    trash.put_sound(m, 0)
    [it] = trash.items()
    back = trash.meta_of(trash.take(it.id))
    assert back.source == SRC and origintag.read(back.file) == SRC
    assert not list(library.SOUNDS_DIR.rglob("*.txt"))
    again, _d = library.import_file(back.file, "#1")   # (a friend adds the file)
    assert again.source == SRC


def test_an_older_text_file_goes_to_the_bin_and_back(app_dir, tmp_path):
    m, _d = library.import_file(str(_wav(tmp_path / "id.wav")), "#1", name="Song",
                                folder="YouTube")
    m.source = dict(SRC)
    txt = _old_txt(m.file)
    words = txt.read_bytes()
    copy = library.duplicate(m, "Song copy")   # no text file of its own: in its tags
    assert not Path(copy.file).with_suffix(".txt").exists()
    assert origintag.read(copy.file) == SRC and origintag.read(m.file) == {}
    trash.put_sound(m, 0)
    assert not txt.exists()
    [it] = trash.items()
    assert trash.meta_of(trash.take(it.id)).source == SRC
    assert txt.read_bytes() == words
    trash.put_sound(m, 0)
    trash.forget(trash.items()[0].id)   # for good: the text file too
    assert not list(app_dir.rglob("Song*.txt"))


def test_a_bin_set_aside_comes_back_whole_with_its_text_files(app_dir, tmp_path):
    m, _d = library.import_file(str(_wav(tmp_path / "id.wav")), "#1", name="Song")
    m.source = dict(SRC)
    _old_txt(m.file)
    trash.put_sound(m, 0)
    aside = tmp_path / "aside"
    trash.folder().rename(aside)
    assert trash.adopt(aside)   # nothing left behind in it
    assert list(trash.folder().rglob("Song.txt"))


def test_a_sound_from_elsewhere_has_no_source(app_dir, tmp_path):
    m, _d = library.import_file(str(_wav(tmp_path / "air_horn.wav")), "#1")
    assert m.source == {}
    assert Config(sounds=[m]).save()
    assert Config.load().sounds[0].source == {}


def test_the_link_bar_keeps_the_source_on_the_new_sound(qapp, monkeypatch, tmp_path):
    from soundboard.features.sounds import linkbar
    dl = tmp_path / "dl"
    dl.mkdir()
    path = dl / "dQw4w9WgXcQ.wav"
    path.write_bytes(b"x")
    sourceinfo.save_for(dl, INFO, INFO["webpage_url"])
    audio = tmp_path / "YouTube" / "Never Gonna Give You Up.wav"
    audio.parent.mkdir()
    meta = SoundMeta(id="x1", name="Never Gonna Give You Up", file=str(audio))
    data = np.zeros((480, 2), np.int16)
    monkeypatch.setattr(linkbar.ytdl, "download_audio", lambda url, **kw: (path, "Never"))
    monkeypatch.setattr(linkbar, "fingerprint", lambda p: "")

    def fake_import(p, color, *, source, **kw):
        meta.source = source
        return meta, data
    monkeypatch.setattr(linkbar, "import_file", fake_import)
    monkeypatch.setattr(linkbar.thumbs, "find_in", lambda folder: None)

    class Eng:
        def prepare(self, *a):
            pass
    bar = linkbar.LinkBar(engine=Eng(), cfg=Config(), color_for=lambda: "#fff",
                          known_for=dict)
    bar._work("add", INFO["webpage_url"], None, "#fff", {}, False)
    assert meta.source["link"] == INFO["webpage_url"]
    assert not audio.with_suffix(".txt").exists()


def test_details_box_shows_the_fields_and_opens_the_link(qapp, monkeypatch):
    from PySide6.QtWidgets import QLabel
    from soundboard.ui.kit import busy
    from soundboard.features.sounds import sourcedialog
    opened = []
    monkeypatch.setattr(busy, "open_url", lambda url, **kw: opened.append(url) or True)
    music = "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
    d = sourcedialog.SourceDialog(SoundMeta(id="a", name="Song", file="x.mp3",
                                            source=dict(SRC, link=music)))
    texts = {lab.text() for lab in d.findChildren(QLabel)}
    assert {"Uploaded", "2009-10-25", "3:33", "Views", "1,700,000,000 (when added)"} <= texts
    assert d.windowTitle() == "YouTube Music"
    d.btn_open.click()
    assert opened == [music]
    d.close()


def test_switched_off_new_downloads_keep_nothing_and_old_info_stays(qapp, monkeypatch,
                                                                    tmp_path):
    """Settings > Data & quality > Remember where it came from, off: a new download
    keeps no source or text file; one kept before stays, just not shown."""
    from soundboard.online.network import quality
    from soundboard.features.sounds import linkbar
    monkeypatch.setattr(quality, "current", quality.Prefs(keep_source=False))
    old = SoundMeta(id="o", name="Old", file=str(tmp_path / "old.mp3"), source=dict(SRC))
    assert sourceinfo.shown(old) == {} and old.source == SRC
    dl = tmp_path / "dl"
    dl.mkdir()
    path = dl / "v.wav"
    path.write_bytes(b"x")
    sourceinfo.save_for(dl, INFO, INFO["webpage_url"])
    audio = tmp_path / "Song.wav"
    meta = SoundMeta(id="x1", name="Song", file=str(audio))
    monkeypatch.setattr(linkbar.ytdl, "download_audio", lambda url, **kw: (path, "Song"))
    monkeypatch.setattr(linkbar, "fingerprint", lambda p: "")

    def fake_import(p, color, *, source, **kw):
        meta.source = source
        return meta, np.zeros((480, 2), np.int16)
    monkeypatch.setattr(linkbar, "import_file", fake_import)
    monkeypatch.setattr(linkbar.thumbs, "find_in", lambda folder: None)

    class Eng:
        def prepare(self, *a):
            pass
    bar = linkbar.LinkBar(engine=Eng(), cfg=Config(), color_for=lambda: "#fff",
                          known_for=dict)
    bar._work("add", INFO["webpage_url"], None, "#fff", {}, False)
    assert meta.source == {} and not audio.with_suffix(".txt").exists()
    monkeypatch.setattr(quality, "current", quality.Prefs())   # back on: it shows again
    assert sourceinfo.shown(old) == SRC


@pytest.mark.parametrize("sure", [True, False])
def test_delete_info_asks_then_drops_the_info_and_its_text_file(qapp, tmp_path, sure,
                                                                modal_answers):
    from soundboard.features.sounds import sourcedialog
    audio = tmp_path / "Song.mp3"
    audio.write_bytes(b"x")
    m = SoundMeta(id="a", name="Song", file=str(audio), source=dict(SRC))
    _old_txt(audio)
    modal_answers.add("confirm", sure)
    d = sourcedialog.SourceDialog(m)
    saved = []
    d.forgotten.connect(lambda was: saved.append(was))
    d.btn_forget.click()
    assert len(modal_answers.seen) == 1 and "Song" in modal_answers.seen[0][2]
    assert audio.exists()                                      # the sound always stays
    if sure:
        assert m.source == {} and not audio.with_suffix(".txt").exists() and saved == [SRC]
    else:
        assert m.source == SRC and audio.with_suffix(".txt").exists() and not saved
    d.deleteLater()


def test_link_key_matches_one_video_written_different_ways():
    k = sourceinfo.link_key
    same = ["https://www.youtube.com/watch?v=abc", "https://youtu.be/abc",
            "https://m.youtube.com/watch?v=abc&list=PL1&t=30",
            "https://music.youtube.com/watch?v=abc", "https://youtube.com/shorts/abc/"]
    assert {k(u) for u in same} == {"youtube.com/watch?v=abc"}
    assert k("https://www.youtube.com/watch?v=xyz") != k(same[0])
    assert k("https://www.tiktok.com/@a/video/1?lang=en") == k("https://tiktok.com/@a/video/1")
    assert k("C:/songs/a.mp3") == "" and k("") == ""


def test_inside_the_file_off_writes_a_text_file_instead(monkeypatch, tmp_path):
    """Settings > Data & quality > Keep it inside the sound file, off: the info goes in
    "Song.txt" beside the sound, the sound file isn't touched, and a text file of the
    user's own there is never written over."""
    from soundboard.online.network import quality
    from test_origintag import _sound
    monkeypatch.setattr(quality, "current", quality.Prefs(info_in_file=False))
    p = _sound(tmp_path / "Song.mp3")
    first = p.read_bytes()
    sourceinfo.keep(p, SRC)
    assert p.read_bytes() == first and origintag.read(p) == {}
    txt = sourceinfo.sidecar(p).read_text("utf-8-sig")
    assert SRC["link"] in txt and SRC["title"] in txt and txt.startswith("Title:")
    assert sourceinfo.has_sidecar(p, SRC)
    sourceinfo.remove(p, SRC)   # the Details box's Delete info
    assert not sourceinfo.sidecar(p).exists()
    sourceinfo.sidecar(p).write_text("my own words", "utf-8")
    sourceinfo.keep(p, SRC)
    assert sourceinfo.sidecar(p).read_text("utf-8") == "my own words"
    monkeypatch.setattr(quality, "current", quality.Prefs())   # on (the default)
    sourceinfo.keep(p, SRC)
    assert origintag.read(p) == SRC
