"""Imported RVC voices: telling an RVC model from the rest, converting it with the
voice-import add-on (stand-ins here: the real one needs torch and onnxruntime), keeping
them apart from the live AI voices, saying a sound in one, the card's section, and the
add-on's own numpy parts (rvc.py)."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

from soundboard.addons import modules
from soundboard.speech.ai import aivoiceimport as imp
from soundboard.speech.ai import rvcvoices
from test_mainwindow import window  # noqa: F401  (the real MainWindow)
from tests.conftest import held_open, process_events

ROOT = Path(__file__).resolve().parent.parent.parent
CONVERTER = ROOT / "addons" / "voice-import"


def pth(folder: Path, name="My_Voice_e200_s4000.pth", head=b"PK") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_bytes(head + bytes(imp.MIN_BYTES))
    return f


# ---------------------------------------------------------------- what was dropped
def test_an_rvc_model_is_found_and_named_without_its_step_counts(tmp_path):
    found = imp.inspect(pth(tmp_path))
    assert found.kind == "rvc" and found.name == "My Voice" and found.info is None


def test_an_older_pickled_pth_and_an_exported_onnx_are_rvc_too(tmp_path):
    assert imp.inspect(pth(tmp_path, "old.pth", b"\x80\x02")).kind == "rvc"
    assert imp.inspect(pth(tmp_path, "Exported.onnx", b"\x08\x07")).kind == "rvc"


def test_an_rvc_voices_folder_leads_to_its_pth_and_its_index_alone_is_refused(tmp_path):
    f = pth(tmp_path / "voice")
    (tmp_path / "voice" / "added_IVF1_Flat_voice_v2.index").write_bytes(b"x")
    assert imp.inspect(tmp_path / "voice").checkpoint == f
    f.unlink()
    with pytest.raises(imp.Refused) as e:
        imp.inspect(tmp_path / "voice")
    assert e.value.why == "index"


def test_a_beatrice_checkpoint_is_still_beatrice(tmp_path):
    ck = tmp_path / "checkpoint_robin_00010000.pt.gz"
    ck.write_bytes(b"\x1f\x8b" + bytes(imp.MIN_BYTES))
    assert imp.inspect(ck).kind == "beatrice"


# ---------------------------------------------------------------- keeping them
def test_rvc_voices_have_their_own_list_the_live_helper_never_reads(app_dir):
    (imp.models_dir() / "rvc-0123456789ab").mkdir(parents=True)
    s = rvcvoices.Store()
    s.add([rvcvoices.clean({"id": "rvc-0123456789ab", "name": "Robin", "sr": 40000})])
    assert rvcvoices.path().is_file() and not imp.path().exists()
    assert imp.Store().voices == [] and s.panel_voices() == []
    assert [v["id"] for v in rvcvoices.voices()] == ["rvc-0123456789ab"]
    # its helper environment (the live voice's) knows nothing of it
    assert str(rvcvoices.path()) not in imp.helper_vars().values()


def test_a_saved_rvc_voice_never_points_outside_the_models_folder(app_dir):
    rvcvoices.path().write_text(json.dumps({"voices": [
        {"id": "rvc-0123456789ab", "name": "Fine", "sr": 48000},
        {"id": "rvc-0123456789ab", "model": "..\\..\\Windows", "name": "Escape"},
        {"id": "imp-abc", "name": "Wrong kind"},
        {"id": "rvc-../../x", "name": "Bad id"}, "not a voice"]}), encoding="utf-8")
    assert [v["name"] for v in rvcvoices.Store().voices] == ["Fine"]


def test_delete_and_undo_an_rvc_voice(app_dir):
    vid = "rvc-0123456789ab"
    (imp.models_dir() / vid).mkdir(parents=True)
    s = rvcvoices.Store()
    s.add([rvcvoices.clean({"id": vid, "name": "Robin"})])
    gone = s.remove(vid)
    assert rvcvoices.voices() == [] and not (imp.models_dir() / vid).exists()
    assert s.restore(gone) and [v["id"] for v in rvcvoices.voices()] == [vid]


# ---------------------------------------------------------------- converting
FAKE_CONVERT = r'''
import json, sys
from pathlib import Path
a = sys.argv[1:]
mode = Path(__file__).with_name("mode.txt").read_text()
if "--rvc" in a:
    out = Path(a[a.index("--out") + 1])
    print(json.dumps({"step": "load"}), flush=True)
    if mode.startswith("error:"):
        print(json.dumps({"error": mode[6:], "text": "nope"}), flush=True)
        sys.exit(1)
    out.mkdir(parents=True)
    (out / "rvc.onnx").write_bytes(b"x")
    (out / "voice.json").write_text(json.dumps({"sr": 40000}))
    print(json.dumps({"step": "stream"}), flush=True)
    print(json.dumps({"done": {"sr": 40000, "speakers": [{"index": 0}]}}), flush=True)
'''
FAKE_RVC = r'''
import json, os, sys, wave
from pathlib import Path
a = sys.argv[1:]
mode = Path(__file__).with_name("mode.txt").read_text()
if "--self-test" in a and mode.startswith("test:"):
    print(json.dumps({"error": mode[5:], "text": "Fail: voice.onnx failed"}))
    sys.exit(1)
if "--self-test" in a and mode == "crash":
    os._exit(0xC0000409 - (1 << 32))
if "--self-test" in a:
    print("real-time factor 0.210", flush=True)
    sys.exit(0)
src, out = a[a.index("--say") + 1], a[a.index("--out") + 1]
with wave.open(src) as w:
    n = w.getnframes()
    assert w.getframerate() == 16000
print(json.dumps({"progress": 0.5}), flush=True)
with wave.open(out, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(40000)
    w.writeframes(b"\x10\x00" * (n * 40000 // 16000))
print(json.dumps({"done": out}), flush=True)
'''


def _converter(tmp_path, mode="ok", ready=True):
    d = tmp_path / "voice-import"
    d.mkdir(parents=True, exist_ok=True)
    (d / "main.py").write_text(FAKE_CONVERT, encoding="utf-8")
    (d / "rvc.py").write_text(FAKE_RVC, encoding="utf-8")
    (d / "mode.txt").write_text(mode, encoding="utf-8")
    if ready:
        sh = d / "rvc-shared"
        sh.mkdir(exist_ok=True)
        for f in ("contentvec.onnx", "fcpe.onnx", "fcpe.npz", "ready.json"):
            (sh / f).write_bytes(b"x")
    return modules.ModuleInfo(id=imp.ADDON_ID, name="", version="1.1.0", description="",
                              kind="service", path=d,
                              command=[sys.executable, str(d / "main.py")])


def test_an_rvc_import_converts_checks_it_says_something_and_keeps_it(app_dir, tmp_path):
    conv = _converter(tmp_path)
    steps = []
    (v,) = rvcvoices.run_import(conv, imp.inspect(pth(tmp_path / "m")), "Robin", steps.append)
    assert steps == ["load", "stream", "test"]
    assert v["name"] == "Robin" and v["rtf"] == 0.21 and v["sr"] == 40000
    assert v["id"] == v["model"] and rvcvoices.is_rvc(v["id"])
    assert (imp.models_dir() / v["id"] / "rvc.onnx").is_file()
    assert [x["id"] for x in rvcvoices.Store().voices] == [v["id"]]
    assert not list(imp.models_dir().glob("*.part"))


def test_the_first_rvc_import_fetches_the_rvc_files_first(app_dir, tmp_path, monkeypatch):
    conv = _converter(tmp_path, ready=False)
    calls = []

    def setup(c, on_step, cancelled):
        calls.append(c)
        _converter(tmp_path)          # (what the download leaves)
    monkeypatch.setattr(rvcvoices, "setup", setup)
    rvcvoices.run_import(conv, imp.inspect(pth(tmp_path / "m")), "Robin")
    assert calls == [conv]


@pytest.mark.parametrize("why", ["unsafe", "not-rvc", "version"])
def test_a_failed_rvc_import_says_why_and_leaves_nothing(app_dir, tmp_path, why):
    conv = _converter(tmp_path, "error:" + why)
    with pytest.raises(imp.Failed) as e:
        rvcvoices.run_import(conv, imp.inspect(pth(tmp_path / "m")), "Robin")
    assert e.value.why == why
    assert rvcvoices.Store().voices == [] and not any(imp.models_dir().iterdir())


@pytest.mark.parametrize("mode, why, words", [
    ("test:memory", "memory", ["memory", "Fail"]),          # it needs about 1.4 GB
    ("test:setup", "setup", ["setup", "Fail"]),
    ("test:bad-file", "wont-run", ["wont-run", "Fail"]),
    ("crash", "wont-run", ["wont-run", "err-3221226505"])])
def test_a_voice_that_fails_its_test_line_says_why(app_dir, tmp_path, mode, why, words):
    """Too little memory was told as "couldn't say a test line on this PC, pick another
    model", and the count had no reason at all."""
    conv = _converter(tmp_path, mode)
    with pytest.raises(imp.Failed) as e:
        rvcvoices.run_import(conv, imp.inspect(pth(tmp_path / "m")), "Robin")
    assert e.value.why == why and e.value.words() == words
    assert rvcvoices.Store().voices == [] and not any(imp.models_dir().iterdir())


def test_onnxruntime_added_to_an_older_converter_gets_the_cpp_runtime_too(
        app_dir, tmp_path, monkeypatch):
    """A converter from before RVC had been given it already, so what the first RVC import
    then installed never was, and couldn't load on a PC without it."""
    dll = tmp_path / "MSVCP140.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(modules, "_runtime_files", lambda: [dll])
    conv = _converter(tmp_path, ready=False)
    site = conv.path / ".venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    modules.cpp_runtime(conv.path / ".venv")

    def run(argv, *_a):
        if "pip" in argv:
            (site / "onnxruntime").mkdir()
            (site / "onnxruntime" / "state.pyd").write_bytes(b"x")
        else:
            assert (site / "onnxruntime" / "MSVCP140.dll").is_file()   # before it's needed
            _converter(tmp_path)
        return 0
    monkeypatch.setattr(imp, "_run", run)
    rvcvoices.setup(conv)


def test_a_sound_is_said_in_an_rvc_voice_at_its_own_rate_and_length(app_dir, tmp_path):
    conv = _converter(tmp_path)
    (v,) = rvcvoices.run_import(conv, imp.inspect(pth(tmp_path / "m")), "Robin")
    mono = np.zeros(44100, np.float32)
    seen = []
    y = rvcvoices.render(mono, 44100, v["id"], 3.0, conv=conv, progress=seen.append)
    assert len(y) == len(mono) and y.dtype == np.float32 and abs(y.max() - 16 / 32768) < 1e-3
    assert seen == [0.5]
    with pytest.raises(rvcvoices.Unavailable):
        rvcvoices.render(mono, 44100, "rvc-ffffffffffff", conv=conv)


def test_soundvoice_sends_rvc_voices_to_their_own_converter(monkeypatch):
    from soundboard.speech.ai import soundvoice
    got = []
    monkeypatch.setattr(rvcvoices, "render", lambda m, r, v, p, **k: got.append((v, p)) or m)
    soundvoice.render(np.zeros(10, np.float32), 16000, "rvc-0123456789ab", 2.0)
    assert got == [("rvc-0123456789ab", 2.0)]


# ---------------------------------------------------------------- the card's section
def test_rvc_voices_get_sounds_only_cards_in_the_section(qapp, app_dir, tmp_path):
    from tests.voice.test_voice_import import _panel
    vid = "rvc-0123456789ab"
    (imp.models_dir() / vid).mkdir(parents=True)
    rvcvoices.Store().add([rvcvoices.clean({"id": vid, "name": "Robin"})])
    p = _panel(tmp_path)
    try:
        s = p.sec_import
        t = s._rvc_tiles[vid]
        assert s.grid.indexOf(t) >= 0 and vid not in p._tile       # not a live voice card
        assert not t.isCheckable() and t.detail == "For sounds only"
        t.click()
        assert not s.note.isHidden() and "Edit sound" in s.note.text()
        s.delete_rvc(vid)
        assert vid not in s._rvc_tiles and s.undo_bar.active()
        s.undo_bar.undo()
        assert vid in s._rvc_tiles and s.grid.indexOf(s._rvc_tiles[vid]) >= 0
    finally:
        p.shutdown()
        p.deleteLater()


def test_the_rvc_import_dialog_says_sounds_only_and_what_it_downloads(qapp, tmp_path):
    from PySide6.QtWidgets import QLabel, QWidget

    from soundboard.features.voice.ai.aivoiceimport import ImportDialog
    w = QWidget()
    d = ImportDialog(imp.inspect(pth(tmp_path)), False, w, rvc_first=True)
    try:
        text = " ".join(lb.text() for lb in d.findChildren(QLabel))
        assert "sounds only" in text and f"{rvcvoices.SHARED_MB} MB" in text
        assert not d.ok.isChecked() and not d.go.isEnabled()
        d.ok.setChecked(True)
        assert d.go.isEnabled()
    finally:
        d.deleteLater()
        w.deleteLater()


def test_a_whole_rvc_import_from_the_card(qapp, app_dir, tmp_path, monkeypatch):
    from soundboard.features.voice.ai import aivoiceimport as ui
    from tests.voice.test_voice_import import _panel
    p = _panel(tmp_path)
    conv = _converter(tmp_path / "f")
    s = p.sec_import
    s.converter = conv
    monkeypatch.setattr(conv.__class__, "installed", property(lambda _s: True))
    opened = []
    monkeypatch.setattr(ui.ImportDialog, "open", lambda d: opened.append(d))
    try:
        s.start(pth(tmp_path / "m"))
        (d,) = opened
        d.ok.setChecked(True)
        d.done(1)
        assert process_events(qapp, lambda: not s.busy() and s._rvc_tiles, timeout=30)
        assert s.fail.isHidden() and s.work.isHidden()
        (t,) = s._rvc_tiles.values()
        assert s.grid.indexOf(t) >= 0
    finally:
        p.shutdown()
        p.deleteLater()


def test_rvc_voices_join_the_sound_voice_picker_once_the_converter_can_say_them(
        app_dir, tmp_path, monkeypatch):
    from soundboard.features.sounds.editor.voicepicker import Catalog
    from soundboard.features.voice.ai.aivoiceimport import add_rvc_to_catalog
    vid = "rvc-0123456789ab"
    (imp.models_dir() / vid).mkdir(parents=True)
    rvcvoices.Store().add([rvcvoices.clean({"id": vid, "name": "Robin"})])
    cat = Catalog()
    monkeypatch.setattr(rvcvoices, "converter", lambda: None)
    add_rvc_to_catalog(cat)
    assert cat.ai == [] and not cat.ai_ready
    monkeypatch.setattr(rvcvoices, "converter", lambda: object())
    add_rvc_to_catalog(cat)
    assert [v["id"] for v in cat.ai] == [vid] and cat.ai_ready


# ---------------------------------------------------------------- the add-on's own parts
@pytest.fixture
def rvc_mod():
    sys.path.insert(0, str(CONVERTER))
    try:
        import rvc
        yield rvc
    finally:
        sys.path.remove(str(CONVERTER))
        sys.modules.pop("rvc", None)


def test_rvc_pitch_steps_match_rvcs_own(rvc_mod):
    f0 = np.array([0.0, 50.0, 100.0, 440.0, 1100.0, 3000.0], np.float32)
    c = rvc_mod.coarse(f0)
    assert c.dtype == np.int64 and c[0] == 1 and c[1] == 1 and c[4] == 255 and c[5] == 255
    assert list(c) == sorted(c) and 1 < c[2] < c[3] < 255


def test_the_pitch_trackers_decoder_and_frame_count(rvc_mod):
    p = rvc_mod.Pitch.__new__(rvc_mod.Pitch)
    p.cents = np.linspace(1900, 6800, 360).astype(np.float32)
    p.f0_min = 32.7
    lat = np.zeros((3, 360), np.float32)
    lat[0, 100] = 0.9                       # a clear peak
    lat[1, 200] = 0.001                     # too unsure: no voice
    f0 = p._decode(lat)
    assert abs(f0[0] - 10 * 2 ** (p.cents[100] / 1200)) < 0.5 and f0[1] == 0 and f0[2] == 0
    # the mel front end: one frame per 10 ms, plus one
    p.n_fft = p.win = 1024
    p.hop, p.clip = 160, 1e-5
    p.window = np.hanning(1024).astype(np.float32)
    p.basis = np.ones((128, 513), np.float32)
    assert p.mel(np.zeros(16000, np.float32)).shape[1] == 128


def test_the_converter_is_pinned_and_fetches_rvc_only_from_our_release():
    src = (CONVERTER / "convert.py").read_text(encoding="utf-8")
    assert "github.com/Onion-Alien/onion-board/releases/download/rvc-voices/" in src
    sys.path.insert(0, str(CONVERTER))
    try:
        import convert
        assert len(convert.RVC_SHA) == 64 and int(convert.RVC_SHA, 16)
        assert all(not n.startswith(("/", "..")) and ".." not in n for n in convert.RVC_FILES)
    finally:
        sys.path.remove(str(CONVERTER))
        sys.modules.pop("convert", None)
    reqs = (CONVERTER / "requirements.txt").read_text()
    assert "onnxruntime==" in reqs
    ignored = (CONVERTER / ".gitignore").read_text()
    assert "rvc-shared/" in ignored


def test_the_rvc_files_download_is_checked_and_unpacked(tmp_path, monkeypatch):
    """A real zip of the right names, served by a stand-in urlopen."""
    pytest.importorskip("onnx")
    import io
    import zipfile

    import onnx
    from onnx import TensorProto, helper
    sys.path.insert(0, str(CONVERTER))
    try:
        import convert
        g = helper.make_graph([helper.make_node("Add", ["x", "w"], ["y"])], "g",
                              [helper.make_tensor_value_info("x", TensorProto.FLOAT, [2])],
                              [helper.make_tensor_value_info("y", TensorProto.FLOAT, [2])])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("contentvec.graph.onnx", helper.make_model(g).SerializeToString())
            npz = io.BytesIO()
            np.savez(npz, w=np.array([1, 2], np.float16))
            z.writestr("contentvec.f16.npz", npz.getvalue())
            for n in convert.RVC_FILES[2:]:
                z.writestr(n, b"x")
        data = buf.getvalue()
        import hashlib
        monkeypatch.setattr(convert, "RVC_SHA", hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(convert, "RVC_SHARED", tmp_path / "rvc-shared")
        monkeypatch.setattr(convert, "HERE", tmp_path)

        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        import urllib.request
        monkeypatch.setattr(urllib.request, "urlopen", lambda u, timeout=0: R(data))
        assert convert.download_rvc(lambda s: None) == 0 and convert.rvc_ready()
        m = onnx.load(str(tmp_path / "rvc-shared" / "contentvec.onnx"))
        (w,) = m.graph.initializer
        assert w.name == "w" and w.data_type == TensorProto.FLOAT
        monkeypatch.setattr(urllib.request, "urlopen", lambda u, timeout=0: R(b"bad"))
        monkeypatch.setattr(convert, "RVC_SHARED", tmp_path / "other")
        assert convert.download_rvc(lambda s: None) == 1
    finally:
        sys.path.remove(str(CONVERTER))
        sys.modules.pop("convert", None)



def test_a_failed_import_is_counted_with_its_reason_and_told(qapp, app_dir, tmp_path,
                                                             monkeypatch):
    from soundboard.features.voice.ai import aivoiceimport as ui
    from tests.voice.test_voice_import import _panel
    counted = []
    monkeypatch.setattr(ui.usage, "failed", lambda *a: counted.append(a))
    p = _panel(tmp_path)
    s = p.sec_import
    s.converter = conv = _converter(tmp_path / "f", "test:memory")
    monkeypatch.setattr(conv.__class__, "installed", property(lambda _s: True))
    try:
        s._go(imp.inspect(pth(tmp_path / "m")), "Robin")
        assert process_events(qapp, lambda: not s.busy(), timeout=30)
        assert counted == [("voice-import", "rvc", "memory", "Fail")]
        assert "memory" in s.lbl_fail.text() and not s.b_retry.isHidden()
    finally:
        p.shutdown()
        p.deleteLater()


PATH = ("Edit sound", "Advanced", "Effects", "Voice")


def test_the_way_to_a_sounds_voice_names_what_is_on_the_screen_in_every_language():
    """Edit sound's Voice is only in its Advanced view: each text that sends you there says
    so, with the very words the window shows in that language."""
    way = " → ".join(PATH)
    for f in sorted((ROOT / "assets" / "lang").glob("*.json")):
        said = json.loads(f.read_text(encoding="utf-8"))
        assert not [k for k in said if "Edit sound → Effects" in k], f.name
        texts = [k for k in said if way in k]
        assert len(texts) == 8, f.name   # 4 for RVC voices, 3 for clip voices, a voice combo's
        for k in texts:
            assert " → ".join(said[w] for w in PATH) in said[k].translate(
                {ord("←"): "→", ord("«"): None, ord("»"): None}), f.name


def test_edit_sounds_voice_is_where_the_import_says(window):  # noqa: F811
    from soundboard.features.sounds.editor.dialogs import EditDialog
    for advanced in (False, True):
        d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: "playing", window,
                       advanced=advanced)
        try:
            d.show()
            assert (d.switch.advanced.text(), d.windowTitle()[:10]) == PATH[1::-1]
            if advanced:
                d.adv.show_section("effects")
            assert d.effects.voice.isVisible() == advanced
        finally:
            d.close()
            d.deleteLater()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses")
def test_an_rvc_import_waits_for_a_scanner_in_its_new_files(app_dir, tmp_path, monkeypatch):
    """Minutes of converting were thrown away for one file open for a moment."""
    conv, real, holds = _converter(tmp_path), imp._run, []

    def run(*a, **k):
        code = real(*a, **k)
        for part in imp.models_dir().glob("*.part"):
            holds.append(held_open(next(p for p in part.rglob("*") if p.is_file()), 0.5))
            holds[-1].__enter__()
        return code
    monkeypatch.setattr(imp, "_run", run)
    (v,) = rvcvoices.run_import(conv, imp.inspect(pth(tmp_path / "m")), "Robin", lambda s: None)
    for h in holds:
        h.__exit__(None, None, None)
    assert holds and (imp.models_dir() / v["id"] / "rvc.onnx").is_file()
