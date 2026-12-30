"""Record a sound with the mic: the engine's take (raw or through the voice changer,
never mixed up with the mic test's recording), its spool, and the window."""
import threading

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from soundboard.sounds import library
from engine.capture import recorder
from engine.playback import mapped
from engine.playback.engine import SR, Engine
from engine.capture.recorder import MicTake
from soundboard.features.sounds.imports import recordmic
from soundboard.features.sounds.imports.recordmic import RecordDialog, next_name, quiet_bounds

from conftest import clip_read, clips_saved, process_events
from test_mainwindow import window  # noqa: F401  (the real MainWindow)
from enginemix import block

BLOCK = 480


def mic_engine(rate=SR) -> Engine:
    e = Engine()
    e.names["mic"] = "Test mic"
    e.mic_stream = object()   # stands in for an open mic
    e.rates["mic"] = rate
    return e


def feed(e: Engine, value: float, blocks: int, rate=None):
    n = BLOCK if rate is None else rate // 100
    for _ in range(blocks):
        e._mic(np.full((n, 1), value, np.float32))


class Halver:
    """A voice chain stand-in that halves the mic."""
    def process(self, x, rate):
        return x * np.float32(0.5)


# ------------------------------------------------------------------ the engine's take

def test_take_gets_the_raw_mic_or_the_changed_one():
    e = mic_engine()
    e.voice_chain = Halver()
    raw = e.start_mic_take(processed=False)
    feed(e, 0.4, 3)
    assert e.stop_mic_take() is raw and len(raw) == 3
    assert np.allclose(np.concatenate(raw), 0.4)
    fx = e.start_mic_take(processed=True)
    feed(e, 0.4, 2)
    e.stop_mic_take()
    assert np.allclose(np.concatenate(fx), 0.2)
    feed(e, 0.4, 2)   # stopped: nothing more lands anywhere
    assert len(fx) == 2 and not e.taking


def test_take_blocks_are_copies_not_the_drivers_buffer():
    e = mic_engine()
    blocks = e.start_mic_take()
    buf = np.full((BLOCK, 2), 0.3, np.float32)
    e._mic(buf)
    buf[:] = 0.9   # PortAudio reuses its buffer for the next block
    assert np.allclose(blocks[0], 0.3)


def test_take_leaves_the_mic_test_recording_alone():
    e = mic_engine()
    e.start_test_record(1.0)
    blocks = e.start_mic_take()
    feed(e, 0.25, 2)
    e.stop_mic_take()
    test = e.take_mic_recording()
    assert test is not None and len(test[0]) == 2 * BLOCK   # the test got its own copy
    assert len(blocks) == 2
    assert e._mic_rec is None   # and taking it didn't touch the take


# ------------------------------------------------------------------ the spool

def test_mic_take_spools_to_disk_and_resamples_to_sr(app_dir):
    e = mic_engine(rate=44100)
    t = MicTake(e, spool_path=app_dir / "take.wav")
    feed(e, 0.5, 50, rate=44100)   # half a second at 44.1 kHz
    assert t.pump() == 50 * 441
    assert (app_dir / "take.wav").exists() and not t._blocks
    feed(e, 0.5, 50, rate=44100)
    data = t.stop()
    assert data.dtype == np.float32 and data.shape[1] == 2
    assert abs(len(data) - SR) <= 2   # one second, now at 48 kHz
    assert abs(float(np.median(data)) - 0.5) < 0.01
    assert not (app_dir / "take.wav").exists() and not e.taking


def test_mic_take_stops_at_the_cap(app_dir, monkeypatch):
    monkeypatch.setattr("engine.capture.recorder.MAX_SECONDS", 0.05)
    e = mic_engine()
    t = MicTake(e, spool_path=app_dir / "take.wav")
    feed(e, 0.5, 10)   # 0.1 s
    t.pump()
    assert t.full and t.frames == int(0.05 * SR)
    assert len(t.stop()) == int(0.05 * SR)


def test_mic_take_cancel_forgets_it(app_dir):
    e = mic_engine()
    t = MicTake(e, spool_path=app_dir / "take.wav")
    feed(e, 0.5, 3)
    t.pump()
    t.cancel()
    assert not e.taking and not (app_dir / "take.wav").exists()


def no_memory(monkeypatch, on, name):
    """`on.name` raises MemoryError; call what's returned to have it back."""
    real = getattr(on, name)

    def full(*_a, **_k):
        raise MemoryError
    monkeypatch.setattr(on, name, full)
    return lambda: monkeypatch.setattr(on, name, real)


@pytest.mark.parametrize("where", ["read", "resample"])
def test_a_take_theres_no_memory_for_can_be_asked_again(app_dir, monkeypatch, where):
    e = mic_engine(rate=44100)
    t = MicTake(e, spool_path=app_dir / "take.wav")
    feed(e, 0.5, 100, rate=44100)
    back = no_memory(monkeypatch, *((recorder.sf, "read") if where == "read"
                                    else (recorder, "resample")))
    with pytest.raises(MemoryError):
        t.stop()
    back()
    assert abs(len(t.stop()) - SR) <= 2 and not (app_dir / "take.wav").exists()


def test_a_recording_theres_no_memory_for_stays_in_the_window(qapp, app_dir, monkeypatch):
    e = mic_engine()
    d = make_dialog(e, [])
    d.start()
    feed(e, 0.5, 100)
    back = no_memory(monkeypatch, recorder.sf, "read")
    warned = []
    monkeypatch.setattr(recordmic.errors, "warn", lambda *a, **_k: warned.append(a[2]))
    d.stop()
    assert isinstance(warned[0], MemoryError) and d.take is not None and d.data is None
    back()
    d.stop()   # Stop again
    assert len(warned) == 1 and d.take is None and len(d.data) == SR
    d.discard()


@pytest.mark.parametrize("how", ["read", "closed", "no memory"])
def test_the_window_goes_on_while_a_long_take_is_read(qapp, app_dir, monkeypatch, how):
    monkeypatch.setattr(recordmic, "WAIT_S", 0.5)
    warned = []
    monkeypatch.setattr(recordmic.errors, "warn", lambda *a, **_k: warned.append(a[2]))
    go, real, on = threading.Event(), MicTake.stop, []

    def stop(self):
        on.append(threading.current_thread())
        assert go.wait(20)
        if how == "no memory" and len(on) == 1:
            raise MemoryError
        return real(self)
    monkeypatch.setattr(MicTake, "stop", stop)
    e = mic_engine()
    d = make_dialog(e, [])
    d.start()
    path = d.take.spool_path
    feed(e, 0.5, 100)
    d._tick()
    d.stop()
    assert d.data is None and not d.btn_rec.isEnabled() and not d.start()
    assert process_events(qapp, lambda: on, timeout=5)
    assert on[0] is not threading.main_thread()
    if how == "closed":
        assert d._unsaved()
        d.discard()
    go.set()
    if how == "no memory":
        assert process_events(qapp, lambda: warned, timeout=5)
        assert d.take is not None and d.btn_rec.isEnabled() and path.exists()
        d.stop()
    if how != "closed":
        assert process_events(qapp, lambda: d.data is not None, timeout=5)
        assert len(d.data) == SR and d.btn_save.isVisibleTo(d)
        d.discard()
    assert process_events(qapp, lambda: not path.exists(), timeout=5)
    assert d.data is None and not e.taking
    d.deleteLater()


@pytest.mark.parametrize("how", ["save", "closed", "thrown away", "again"])
def test_a_long_take_is_saved_from_its_file_which_then_goes(qapp, app_dir, how):
    e = mic_engine()
    sent = []
    d = RecordDialog(e, lambda: False, lambda: [], lambda data, name: sent.append(data),
                     lambda: None)
    d.start()
    path = d.take.spool_path
    x = np.random.default_rng(1).normal(0, 0.1, (35 * SR, 2)).astype(np.float32)
    x[:SR] = 0
    e._take.append(x)
    d.stop()
    assert mapped.is_stream(d.data) and abs(d.trim.values()[0] - 0.95) < 0.02
    if how == "thrown away":
        d.discard()
    elif how == "again":
        d.record_again()
        d.discard()
    else:
        d.save()
        assert mapped.is_stream(sent[0]) and 33 * SR < len(sent[0]) < 35 * SR
        if how == "closed":   # while it's being saved: its file is still needed
            d.reject()
            assert path.exists()
        assert float(np.abs(np.asarray(sent[0])).max()) > 0.1
        d.saved_later(False)
        assert path.exists() == (how == "save")   # not saved: still in the window
        if how == "save":
            d.save()
            d.saved_later(True)
    assert not path.exists() and not recorder._in_use
    d.deleteLater()


# ------------------------------------------------------------------ helpers

def test_next_name_counts_past_the_highest():
    assert next_name([]) == "Recording 1"
    assert next_name(["Boom", "Recording 1", "Recording 7", "Recording x"]) == "Recording 8"


def test_quiet_bounds_cut_hiss_off_both_ends():
    hiss = np.full((SR, 2), 0.006, np.float32)   # a mic's noise floor, above -54 dBFS
    voice = np.full((SR // 2, 2), 0.5, np.float32)
    a, b = quiet_bounds(np.concatenate([hiss, voice, hiss]))
    pad = int(0.05 * SR)
    assert a == SR - pad and abs(b - (SR + SR // 2 + pad)) <= 1
    assert quiet_bounds(hiss) == (0, SR)   # all hiss: nothing to cut against


# ------------------------------------------------------------------ the window

def make_dialog(e, saved, voice=False, names=("Boom",)):
    devices = []
    d = RecordDialog(e, lambda: voice, lambda: list(names),
                     lambda data, name: saved.append((data, name)) or True,
                     lambda: devices.append(1))
    d.devices_opened = devices
    return d


def record(d, e, quiet_blocks=50, loud_blocks=50):
    assert d.start()
    feed(e, 0.0, quiet_blocks)
    feed(e, 0.5, loud_blocks)
    feed(e, 0.0, quiet_blocks)
    d._tick()
    d.stop()


def test_record_stop_save_adds_one_trimmed_pad(qapp, app_dir):
    e, saved = mic_engine(), []
    d = make_dialog(e, saved)
    assert d.opt_fx.isHidden() and not d.source.isHidden()   # voice changer off: mic or playing
    record(d, e)
    assert d.data is not None and len(d.data) == 150 * BLOCK
    assert d.name.text() == "Recording 1"
    s, end = d.trim.values()
    assert s > 0.4 and end < 1.1   # the silent half seconds are cut off
    assert d.save()
    (data, name), = saved
    assert name == "Recording 1"
    assert abs(len(data) - (50 * BLOCK + 2 * int(0.05 * SR))) <= 2
    assert d.result() == RecordDialog.Accepted and not e.taking
    d.deleteLater()


def test_the_window_gets_each_new_height_in_one_go(qapp, app_dir):
    """Stop shows the review part: the window was asked for a height per part shown, without
    what words that wrap need. Windows refused one ("Unable to set geometry ...
    recorddialogWindow"). Record again left it taller than ever, mostly empty."""
    from PySide6.QtCore import QEvent, QObject
    e, heights = mic_engine(), []
    d = make_dialog(e, [])

    def settle():
        for _ in range(10):
            qapp.processEvents()

    class Heights(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Resize:
                heights.append(ev.size().height())
            return False
    watch = Heights()

    def need():
        return d.layout().totalHeightForWidth(d.width())
    d.show()
    settle()
    opened = d.height()
    d.installEventFilter(watch)
    record(d, e)
    settle()
    review = d.height()
    assert review == need() and heights in ([review], [])   # never another on the way
    heights.clear()
    d.record_again()
    settle()
    assert len(heights) <= 1 and need() <= d.height() <= opened + 8
    d.discard()
    d.deleteLater()


@pytest.mark.parametrize("lang", ["en", "de"])
def test_in_a_low_window_it_keeps_its_width_and_scrolls(qapp, app_dir, monkeypatch, lang):
    """A wide window 380 px high: Stop stretched it across all of it (580 to 1020 px), and
    Record again left it that wide."""
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QWidget
    from soundboard import i18n
    from soundboard.ui.kit.layout import fit
    was = i18n.current()
    i18n.set_language(lang)
    above = QWidget()
    above.setGeometry(0, 30, 1100, 680)
    monkeypatch.setattr(fit, "screen_room", lambda *_: QRect(0, 0, 1280, 720))
    above.show()
    e = mic_engine()

    def settle():
        for _ in range(10):
            qapp.processEvents()

    def opened():
        d = make_dialog(e, [])
        d.setParent(above, d.windowFlags())
        d.show()
        settle()
        return d
    d = opened()
    try:
        record(d, e)
        settle()
        width = d.width()   # what it takes where there's room (its rows, in this font)
        d.discard()
        d.deleteLater()
        above.resize(1100, 380)
        d = opened()
        tall = d.height()
        for _ in range(2):   # (the second take: it scrolls already)
            record(d, e)
            settle()
            assert d.width() <= width
            assert d.height() == fit.room(d).height()
            assert d.frame.body_scroll is not None
            for b in (d.btn_again, d.btn_save):   # under what scrolls, inside the window
                foot = b.mapToGlobal(b.rect().bottomLeft()).y()
                assert b.isVisible() and foot <= above.geometry().bottom()
            d.record_again()
            settle()
            assert d.width() <= width and d.height() <= tall + 8   # no empty room kept
            d.discard()
            settle()
    finally:
        i18n.set_language(was)
        d.discard()
        d.deleteLater()
        above.close()
        above.deleteLater()


def test_through_the_voice_changer_records_the_changed_voice(qapp, app_dir):
    e, saved = mic_engine(), []
    e.voice_chain = Halver()
    d = make_dialog(e, saved, voice=True)
    assert not d.opt_fx.isHidden()
    d.opt_fx.setChecked(True)
    record(d, e, quiet_blocks=0)
    assert abs(float(d.data.max()) - 0.25) < 1e-6
    d.discard()
    d.deleteLater()


def test_close_with_an_unsaved_take_asks_once_and_keeps_it_on_no(qapp, app_dir,
                                                                 modal_answers):
    e, saved = mic_engine(), []
    d = make_dialog(e, saved)
    record(d, e)
    modal_answers.add("confirm", False)
    d.reject()
    assert len(modal_answers.seen) == 1 and d.data is not None   # kept
    modal_answers.add("confirm", True)
    d.reject()
    assert len(modal_answers.seen) == 2 and d.data is None and not saved
    d.deleteLater()


def test_no_mic_says_so_and_offers_devices(qapp, app_dir):
    e, saved = Engine(), []
    e.names["mic"] = None
    d = make_dialog(e, saved)
    assert not d.problem.isHidden() and "No mic" in d.problem_text.text()
    assert not d.btn_rec.isEnabled() and not d.start()
    e.names["mic"] = "Broken mic"   # picked, but it didn't open
    e.errors["mic"] = "The device is in use."
    d._show_state()
    assert "can't open" in d.problem_text.text() and "in use" in d.problem_text.text()
    d.btn_devices.click()
    assert d.devices_opened == [1] and not saved
    d.deleteLater()


def test_silence_from_the_mic_is_reported(qapp, app_dir):
    e, saved = mic_engine(), []
    d = make_dialog(e, saved)
    d.start()
    for _ in range(int(recordmic.NO_SOUND_S * 1000 / recordmic.PUMP_MS) + 1):
        d._tick()   # no blocks at all
    assert "Nothing is coming" in d.status.text()
    d.stop()
    assert d.data is None and "Nothing was recorded" in d.status.text()
    d.deleteLater()


def test_the_window_adds_a_recording_as_a_selected_pad(window, monkeypatch):  # noqa: F811
    before = window.cfg.to_raw()
    toasts = []
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: toasts.append(text))
    e = window.engine
    e.names["mic"], e.mic_stream = "Test mic", object()
    try:
        d = RecordDialog(e, lambda: False, lambda: [m.name for m in window.cfg.sounds],
                         window.soundctl.add_recording, lambda: None, window)
        n = len(window.cfg.sounds)
        record(d, e)
        assert window.cfg.to_raw() == before   # a take changes no setting
        d.save()   # (window.soundctl tells it how that went once it's on the board)
        clips_saved()
        assert len(window.cfg.sounds) == n + 1
        m = window.cfg.sounds[-1]
        assert m.name == "Recording 1" and window.current == m.id and m.id in window.pads
        assert library.Path(m.file).exists()
        assert len([t for t in toasts if "Added" in t]) == 1   # one toast, not two alike
        d.deleteLater()
    finally:
        e.mic_stream = None


def test_a_recording_of_a_playing_pad_gets_its_picture(window, tmp_path):  # noqa: F811
    from PySide6.QtGui import QColor, QImage

    from soundboard.sounds.boards import thumbs
    img = QImage(64, 64, QImage.Format_RGB32)
    img.fill(QColor("#00ff00"))
    src = window.meta("s0")
    assert thumbs.set_image(src, img)
    e = out_engine("main")
    saved = []
    d = RecordDialog(e, lambda: False, lambda: [],
                     lambda *a: saved.append(a) or window.soundctl.add_recording(*a), lambda: None,
                     playing_name=lambda: "Airhorn", playing_picture=lambda: src.image)
    d.opt_play.setChecked(True)
    assert d.start()
    for _ in range(50):
        e._play_take.append(np.full((BLOCK, 2), 0.3, np.float32))
    d._tick()
    d.stop()
    d.save()
    clips_saved()
    assert saved[0][2] == src.image
    m = window.cfg.sounds[-1]
    assert m.name == "Airhorn" and m.image and m.image != src.image   # its own copy
    assert library.Path(m.image).is_file()
    thumbs.clear(src)   # the old pad's picture going doesn't take the copy with it
    assert library.Path(m.image).is_file()
    RecordDialog.last_source = "mic"
    d.deleteLater()


def test_the_main_window_names_the_playing_pads_picture(window, monkeypatch):  # noqa: F811
    from PySide6.QtGui import QColor, QImage

    from soundboard.sounds.boards import thumbs
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor("#0000ff"))
    assert thumbs.set_image(window.meta("s0"), img)
    window.current = "s0"
    monkeypatch.setattr(window.engine, "state", lambda sid: (0.1, False))
    assert window.soundctl._playing_picture() == window.meta("s0").image
    monkeypatch.setattr(window.engine, "state", lambda sid: None)   # stopped: nothing
    assert window.soundctl._playing_picture() == ""


def test_cancel_adds_nothing(window, modal_answers):  # noqa: F811
    e = window.engine
    e.names["mic"], e.mic_stream = "Test mic", object()
    try:
        n = len(window.cfg.sounds)
        d = RecordDialog(e, lambda: False, lambda: [], window.soundctl.add_recording, lambda: None,
                         window)
        record(d, e)
        modal_answers.add("confirm", True)
        d.reject()
        assert len(window.cfg.sounds) == n and not e.taking
        d.deleteLater()
    finally:
        e.mic_stream = None


# ------------------------------------------------------------------ what's playing

def out_engine(*outs) -> Engine:
    e = Engine()
    e.dest, e.limiter_on, e.send_mono = None, False, False   # no shaping, exact samples
    for o in outs:
        setattr(e, f"{o}_stream", object())
        e.names[o] = f"fake {o}"
    return e


def test_play_take_records_the_sounds_and_radio_without_the_mic():
    e = out_engine("main")
    e.play("song", np.full((SR, 2), 0.25, np.float32), 1.0, loop=True)
    e.radio_live = False                      # the radio not sent out: still recorded

    def run(blocks):
        for _ in range(blocks):
            e._mic(np.full((BLOCK, 2), 0.5, np.float32))   # your mic, on its way out
            e.feed_radio(np.full((BLOCK, 2), 0.1, np.float32))
            block(e, "main")
    run(15)                                   # past the fade-in and the rings' cushions
    blocks = e.start_play_take()
    assert e.play_take_out == "main" and e.play_taking
    run(4)
    assert e.stop_play_take() is blocks and not e.play_taking
    took = len(blocks)
    assert took and np.allclose(blocks[-1][-10:], 0.25 + 0.1, atol=1e-3)
    run(3)
    assert len(blocks) == took                # stopped: nothing more lands


def test_play_take_comes_from_the_headphones_with_no_send_device():
    e = out_engine("mon")
    e.monitor_sounds = True
    e.play("song", np.full((SR, 2), 0.25, np.float32), 1.0, loop=True)
    for _ in range(3):
        block(e, "mon")
    blocks = e.start_play_take()
    assert e.play_take_out == "mon"
    for _ in range(4):
        block(e, "mon")
    e.stop_play_take()
    assert blocks and np.allclose(blocks[-1][-10:], 0.25, atol=1e-3)


def test_the_window_records_whats_playing_and_names_it(app_dir):
    e = out_engine("main")
    saved = []
    d = RecordDialog(e, lambda: False, lambda: ["Boom"],
                     lambda data, name: saved.append((data, name)) or True, lambda: None,
                     playing_name=lambda: "Haddaway - What Is Love")
    d.opt_play.setChecked(True)
    assert not d.problem.isVisibleTo(d) and d.btn_rec.isEnabled()   # no mic needed
    assert d.start() and d.take.playing
    for _ in range(50):
        e._play_take.append(np.full((BLOCK, 2), 0.3, np.float32))
    d._tick()
    d.stop()
    assert d.data is not None and abs(len(d.data) - 50 * BLOCK) <= 2
    assert d.name.text() == "Haddaway - What Is Love"
    assert d.save() and saved[0][1] == "Haddaway - What Is Love"
    assert RecordDialog.last_source == "play"
    RecordDialog.last_source = "mic"
    d.deleteLater()


def test_recording_silence_from_whats_playing_says_nothing_played(app_dir):
    e = out_engine("main")
    d = RecordDialog(e, lambda: False, lambda: [], lambda *a: True, lambda: None)
    d.opt_play.setChecked(True)
    assert d.start()
    e._play_take.append(np.zeros((BLOCK, 2), np.float32))
    d.stop()
    assert d.data is None and "nothing played" in d.status.text()
    RecordDialog.last_source = "mic"
    d.deleteLater()


def test_whats_playing_needs_an_open_device(app_dir):
    e = Engine()
    d = RecordDialog(e, lambda: False, lambda: [], lambda *a: True, lambda: None)
    d.opt_play.setChecked(True)
    assert "No audio device" in d.problem_text.text() and not d.start()
    d.deleteLater()


def test_the_record_window_leaves_the_board_usable(window):  # noqa: F811
    window.soundctl.record_dialog()
    d = window.soundctl._record_dlg
    assert d is not None and d.isVisible() and not d.isModal()
    window.soundctl.record_dialog()                     # a second click brings the same one up
    assert window.soundctl._record_dlg is d
    d.reject()
    assert window.soundctl._record_dlg is None


def test_quick_start_records_your_voice_changed_while_the_voice_changer_is_on(app_dir):
    for voice_on, source in ((True, "fx"), (False, "mic")):
        e = both_engine()
        d = RecordDialog(e, lambda v=voice_on: v, lambda: [], lambda *a: True, lambda: None)
        d.opt_play.setChecked(True)          # whatever was picked last time
        assert d.quick_start()
        assert RecordDialog.last_source == source
        assert d.take is not None and not d.take.playing and not d.take.both
        assert d.btn_rec.isChecked()
        d.discard()
        RecordDialog.last_source = "mic"
        d.deleteLater()


def test_the_voice_tabs_record_button_opens_the_record_window(window):  # noqa: F811
    window.voice.bar.record_button.click()
    d = window.soundctl._record_dlg
    assert d is not None and d.isVisible()
    d.discard()
    d.reject()
    assert window.soundctl._record_dlg is None
    RecordDialog.last_source = "mic"


def test_the_voice_tabs_record_keeps_it_in_recordings_not_sounds(window):  # noqa: F811
    from soundboard.sounds.clips.clipshelf import VoiceClip, clips_dir
    recs = window.voice.recordings
    sounds = len(window.cfg.sounds)
    window.soundctl.record_dialog(quick=True)
    d = window.soundctl._record_dlg
    d.discard()
    d.data = np.full((SR, 2), 0.2, np.float32)
    d.name.setText("Bruh")
    assert d.save()
    clips_saved()
    assert len(window.cfg.sounds) == sounds                 # not a pad
    c = recs.shelf.snapshot()[0]
    assert c.name == "Bruh" and isinstance(c, VoiceClip)
    assert c.path.parent == clips_dir("voice-clips") and c.path.is_file()
    assert not recs.isHidden() and recs.title.isChecked()
    assert "Recordings" in recs.title.text() and recs.count.text() == "1"
    RecordDialog.last_source = "mic"


def test_recordings_play_for_me_through_mic_and_add_to_sounds(window, monkeypatch):  # noqa: F811
    recs = window.voice.recordings
    c = recs.shelf.add(np.full((SR // 2, 2), 0.2, np.float32), "Take", "My voice")
    played = []
    monkeypatch.setattr(window.engine, "play",
                        lambda sid, data, gain, mode="", preview=False: played.append(
                            (sid, preview)) or object())
    window.resize(1200, 800)
    window.show()
    window.tabs.setCurrentWidget(window.voice)
    recs.title.setChecked(True)
    QApplication.processEvents()
    it = recs._items[c.id]
    recs.list.setCurrentItem(it)                                # picked: its buttons show
    it.setSelected(True)   # (as a click does: current alone, from the focus, isn't picked)
    row = recs.row_actions.buttons
    assert recs.row_actions.isVisibleTo(recs) and recs._actions_item is it
    assert all(b.toolTip() and b.accessibleName() for b in row.values())
    assert not recs.btn_add.isVisibleTo(recs)                   # no bar above the list
    recs.toggle_play(it)                                        # the round play button
    clip_read(recs)
    row["mic"].click()
    clip_read(recs)
    assert played == [("voiceclips:preview", True), ("voiceclips-send", False)]
    sounds = len(window.cfg.sounds)
    row["add"].click()
    assert process_events(QApplication.instance(), lambda: len(window.cfg.sounds) > sounds)
    assert len(window.cfg.sounds) == sounds + 1 and window.cfg.sounds[-1].name == "Take"
    assert recs.shelf.get(c.id) is not None                  # still in the list too
    recs.stop()


# ------------------------------------------------------------------ both at once

def both_engine() -> Engine:
    e = out_engine("main")
    e.names["mic"] = "Test mic"
    e.mic_stream = object()
    e.rates["mic"] = SR
    return e


def test_mix_voice_lowers_whats_playing_while_you_talk():
    sound = np.full((SR, 2), 0.5, np.float32)
    voice = np.zeros((SR, 2), np.float32)
    voice[SR // 2:] = 0.2   # talking in the second half
    out = recorder.mix_voice(voice, sound, -12.0)
    assert len(out) == SR and out.dtype == np.float32
    assert abs(float(out[SR // 4, 0]) - 0.5) < 1e-3          # quiet: the sound as it was
    ducked = float(out[-1, 0]) - 0.2                          # talking: the sound at -12 dB
    assert abs(ducked - 0.5 * 10 ** (-12 / 20)) < 0.01
    loud = recorder.mix_voice(np.full((100, 2), 0.9, np.float32),
                              np.full((200, 2), 0.9, np.float32), -12.0)
    assert len(loud) == 200 and float(np.max(np.abs(loud))) < 0.991   # never clips


def test_the_window_records_your_voice_and_whats_playing_together(app_dir):
    e = both_engine()
    e.duck_db = 0.0   # ducking off for calls: the recording still keeps the voice on top
    saved = []
    d = RecordDialog(e, lambda: False, lambda: ["Boom"],
                     lambda data, name: saved.append((data, name)) or True, lambda: None)
    d.opt_both.setChecked(True)
    assert not d.problem.isVisibleTo(d) and d.btn_rec.isEnabled()
    assert d.start() and d.take.both and e.taking and e.play_taking
    for _ in range(60):
        e._play_take.append(np.full((BLOCK, 2), 0.3, np.float32))
    feed(e, 0.001, 10)   # the room, then you talk (the ducker learns the room first)
    feed(e, 0.25, 50)
    d._tick()
    d.stop()
    assert not e.taking and not e.play_taking
    assert d.data is not None and abs(len(d.data) - 60 * BLOCK) <= 2
    mid = float(d.data[len(d.data) // 2, 0])
    assert abs(mid - (0.25 + 0.3 * 10 ** (-12 / 20))) < 0.02   # voice on top of the song
    assert d.save() and saved[0][1] == "Recording 1"
    assert RecordDialog.last_source == "both"
    assert not (app_dir / "mictake.tmp.wav").exists()
    assert not (app_dir / "playtake.tmp.wav").exists()
    RecordDialog.last_source = "mic"
    d.deleteLater()


def test_both_needs_the_mic_and_an_open_device(app_dir):
    e = out_engine("main")   # no mic picked
    d = RecordDialog(e, lambda: False, lambda: [], lambda *a: True, lambda: None)
    d.opt_both.setChecked(True)
    assert "No mic" in d.problem_text.text() and not d.start()
    d.deleteLater()
    e = mic_engine()         # a mic, but no audio device open
    d = RecordDialog(e, lambda: False, lambda: [], lambda *a: True, lambda: None)
    d.opt_both.setChecked(True)
    assert "No audio device" in d.problem_text.text() and not d.start()
    d.deleteLater()


def test_cancelling_both_leaves_nothing_behind(app_dir):
    e = both_engine()
    d = RecordDialog(e, lambda: False, lambda: [], lambda *a: True, lambda: None)
    d.opt_both.setChecked(True)
    assert d.start()
    feed(e, 0.25, 5)
    d._tick()
    d.discard()
    assert not e.taking and not e.play_taking
    assert not (app_dir / "mictake.tmp.wav").exists()
    assert not (app_dir / "playtake.tmp.wav").exists()
    RecordDialog.last_source = "mic"
    d.deleteLater()
