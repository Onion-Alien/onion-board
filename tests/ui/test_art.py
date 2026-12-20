"""Optional artwork (ui/kit/visuals/art.py): pictures are used when present, emoji / painted icons
when not, and the Voice tab shows the picture of whoever's talking for you."""
import pytest
from PySide6.QtGui import QColor, QImage

from soundboard.speech.voices import tts
from soundboard.ui.kit.visuals import art


def _png(folder, key, w=300, h=200):
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(QColor("#ff8800"))
    img.save(str(folder / f"{key}.png"))


@pytest.fixture
def art_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(art, "ART_DIR", tmp_path)
    art.reload()
    yield tmp_path
    art.reload()


def test_keys():
    assert art.voice_key("Stadium announcer") == "voice-stadium-announcer"
    assert art.voice_key("Walkie-talkie") == "voice-walkie-talkie"
    assert art.voice_key("Custom") == "voice-custom"


def test_missing_pictures_are_fine(qapp, art_dir):
    assert not art.exists("voice-robot")
    assert art.icon("voice-robot") is None
    assert art.pixmap("voice-robot", 32) is None
    assert art.first("voice-robot", "") == ""


def test_picture_is_cropped_square_with_round_corners(qapp, art_dir):
    _png(art_dir, "voice-robot")
    pm = art.pixmap("voice-robot", 40)
    assert (pm.width(), pm.height()) == (40, 40)
    img = pm.toImage()
    assert img.pixelColor(0, 0).alpha() == 0            # a rounded corner
    assert img.pixelColor(20, 20).name() == "#ff8800"   # the middle is the picture
    assert not art.icon("voice-robot").isNull()
    assert art.first("voice-demon", "voice-robot") == "voice-robot"


def test_tab_icon_accepts_a_picture(qapp, art_dir):
    from PySide6.QtWidgets import QTabWidget, QWidget

    from soundboard.ui.kit.visuals import icons
    _png(art_dir, "voice-robot")
    tabs = QTabWidget()
    tabs.addTab(QWidget(), "")
    icons.set_tab_icon(tabs, 0, "art:voice-robot", "#13ce66")
    assert not tabs.tabIcon(0).isNull()
    icons.set_tab_icon(tabs, 0, "art:voice-missing")    # gone: an empty icon, no crash
    icons.retheme()


class FakeEngine:
    voice_chain = None

    def play(self, *a, **k):
        pass

    def stop(self, sid):
        pass


@pytest.fixture
def panel(qapp, art_dir, monkeypatch):
    monkeypatch.setattr(tts.SapiTTS, "warm_up", lambda self: ["Microsoft Zira Desktop"])
    _png(art_dir, "voice-robot")
    from soundboard.features.voice.voicepanel import VoicePanel
    p = VoicePanel(FakeEngine(), {"enabled": False, "effects": {}}, {"voice": ""})
    yield p
    p.shutdown()
    p.deleteLater()


def test_voice_tiles_use_consistent_line_icons(panel):
    robot, demon = panel.fx._tile["Robot"], panel.fx._tile["Demon"]
    assert robot.text() == "Robot" and not robot.icon().isNull()
    assert demon.text() == "Demon" and not demon.icon().isNull()


def test_voice_tab_keeps_its_icon_and_reports_live_state(panel):
    assert panel.tab_icon() == "voice"                 # nothing on: the painted mask
    seen = []
    panel.active_changed.connect(seen.append)
    panel.fx.pick("Robot")
    assert panel.tab_icon() == "voice"
    assert seen and seen[-1] is True
    panel.fx.pick("Demon")                             # no picture for it
    assert panel.tab_icon() == "voice"


def test_exists_reads_no_picture(qapp, art_dir, monkeypatch):
    """Asking whether a picture is there (the Voice tab asks ~130 times while the
    window is built) looks at the folder; a picture is read only once it's drawn."""
    _png(art_dir, "voice-robot")
    read = []
    real = art.QImage
    monkeypatch.setattr(art, "QImage", lambda *a: read.append(a) or real(*a))
    assert art.exists("voice-robot") and not art.exists("voice-demon")
    assert art.icon("voice-robot") is not None and art.first("voice-demon", "voice-robot")
    assert read == []
    assert art.pixmap("voice-robot", 32) is not None and len(read) == 1


def test_a_picture_that_cant_be_read_draws_as_nothing(qapp, art_dir):
    (art_dir / "voice-robot.png").write_bytes(b"not a png")
    ic = art.icon("voice-robot")
    assert ic is not None
    assert not ic.pixmap(24, 24).isNull()   # an empty picture, no crash
    assert not art.exists("voice-robot")    # known now: the menus leave it out


def test_a_picture_is_kept_once_per_size_and_let_go_on_release(qapp, art_dir, monkeypatch):
    """A voice picture looks the same in every state: one pixmap per size, not one per
    size, mode and state. A release lets the full-size picture go; it's read again."""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QIcon
    _png(art_dir, "voice-robot")
    ic = art.icon("voice-robot")
    drawn = []
    real = art.pixmap
    monkeypatch.setattr(art, "pixmap", lambda key, px: drawn.append(px) or real(key, px))
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Disabled, QIcon.Mode.Selected, QIcon.Mode.Active):
        for state in (QIcon.State.Off, QIcon.State.On):
            assert not ic.pixmap(QSize(32, 32), 1.0, mode, state).isNull()
    assert drawn == [32]
    assert "voice-robot" in art._images
    art.release()
    assert not art._images and not art._icons
    assert art.exists("voice-robot")
    assert not art.icon("voice-robot").pixmap(24, 24).isNull()   # read again


def _wait_events(qapp, pred, timeout=3.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def test_preset_tile_reads_picture_off_the_ui_thread(qapp, art_dir, monkeypatch):
    """PresetTile.paintEvent never blocks the UI thread on disk I/O: it paints its
    stand-in at once, reads the PNG on a worker, and repaints once it arrives."""
    import threading
    import time
    from soundboard.features.effects.presettile import INSET, PIC_H, PresetTile

    monkeypatch.setattr(art, "LOAD_ASYNC", True)
    _png(art_dir, "live-underwater")
    tile = PresetTile("Underwater", "Underwater")
    tile.resize(150, tile.height_for(150))
    gate, real = threading.Event(), art.QImage
    monkeypatch.setattr(art, "QImage", lambda *a: (gate.wait(3) if a else None, real(*a))[1])
    t0 = time.monotonic()
    img = tile.grab().toImage()
    assert time.monotonic() - t0 < 0.5
    px = img.pixelColor(tile.width() // 2, INSET + PIC_H // 2)
    assert px.name() != "#ff8800"                   # the stand-in for now
    assert art.loading("live-underwater")
    repaints = []
    monkeypatch.setattr(tile, "update", lambda *a: repaints.append(a))
    gate.set()
    assert _wait_events(qapp, lambda: repaints)     # repainted once it's in
    assert not art.loading("live-underwater")
    img = tile.grab().toImage()
    px = img.pixelColor(tile.width() // 2, INSET + PIC_H // 2)
    assert px.name() == "#ff8800"                   # the picture shows


def test_picture_released_while_read_is_not_cached(qapp, art_dir, monkeypatch):
    """If art.release() runs while a picture is still being read on the worker, the
    late result is ignored instead of repopulating the cache."""
    import threading

    monkeypatch.setattr(art, "LOAD_ASYNC", True)
    _png(art_dir, "live-underwater")
    gate, real = threading.Event(), art.QImage
    monkeypatch.setattr(art, "QImage", lambda *a: (gate.wait(3) if a else None, real(*a))[1])
    assert art.image("live-underwater") is None and art.loading("live-underwater")
    art.release()
    gate.set()
    _wait_events(qapp, lambda: False, 0.25)
    assert "live-underwater" not in art._images


def test_a_picture_read_in_time_is_drawn_at_once(qapp, art_dir, monkeypatch):
    """On a disk that answers, a tile never shows its stand-in first (no flicker)."""
    monkeypatch.setattr(art, "LOAD_ASYNC", True)
    monkeypatch.setattr(art, "READ_WAIT_S", 5.0)
    _png(art_dir, "live-underwater")
    assert art.image("live-underwater") is not None and not art.loading("live-underwater")
    assert art.image("live-missing") is None and not art.loading("live-missing")


def test_a_slow_disk_is_waited_for_once_not_per_picture(qapp, art_dir, monkeypatch):
    import threading

    monkeypatch.setattr(art, "LOAD_ASYNC", True)
    gate, real, waits = threading.Event(), art.QImage, []
    monkeypatch.setattr(art, "QImage", lambda *a: (gate.wait(3) if a else None, real(*a))[1])
    job_wait = threading.Event.wait
    monkeypatch.setattr(art._Job, "__init__", _counted(art._Job.__init__, waits, job_wait))
    for i in range(30):
        _png(art_dir, f"live-{i}")
        assert art.image(f"live-{i}") is None
    assert len(waits) == 1
    gate.set()
    assert _wait_events(qapp, lambda: not any(art.loading(f"live-{i}") for i in range(30)))
    assert all(art.image(f"live-{i}") is not None for i in range(30))


def _counted(init, waits, real_wait):
    """_Job.__init__ whose `done` notes each wait on it."""
    def made(job, *a):
        init(job, *a)
        done = job.done
        job.done = type("Done", (), {
            "set": staticmethod(done.set),
            "wait": staticmethod(lambda s: (waits.append(s), real_wait(done, s))[1])})()
    return made
