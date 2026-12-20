"""Import a model: telling what was dropped, converting it with the voice-import add-on
(a stand-in converter here: the real one needs torch), the AI voices helper finding
imported voices, keeping and deleting them, and the AI voices card's section."""
import json
import sys
import textwrap
from pathlib import Path

import pytest

from soundboard.addons import modules
from soundboard.speech.ai import aivoiceimport as imp
from soundboard.speech.ai.aivoice import AiVoiceController
from engine.dsp.voicefx import VoiceChain
from tests.conftest import process_events

ROOT = Path(__file__).resolve().parent.parent.parent
ADDON = ROOT / "addons" / "ai-voices"
CONVERTER = ROOT / "addons" / "voice-import"


def checkpoint(folder: Path, name="robin_00010000", toml_name="Robin", pitch=57.25) -> Path:
    """What beatrice-trainer leaves: the checkpoint and its paraphernalia folder."""
    folder.mkdir(parents=True, exist_ok=True)
    ck = folder / f"checkpoint_{name}.pt.gz"
    ck.write_bytes(b"\x1f\x8b" + bytes(imp.MIN_BYTES))
    para = folder / f"paraphernalia_{name}"
    para.mkdir(exist_ok=True)
    (para / "phone_extractor.bin").write_bytes(b"x")
    (para / f"beatrice_paraphernalia_{name}.toml").write_text(textwrap.dedent(f'''\
        [model]
        name = "{name}"
        [voice.0]
        name = "{toml_name}"
        average_pitch = {pitch}
        '''), encoding="utf-8")
    return ck


# ---------------------------------------------------------------- what was dropped
def test_a_checkpoint_finds_its_names_file_and_offers_its_voices_name(tmp_path):
    ck = checkpoint(tmp_path / "run")
    found = imp.inspect(ck)
    assert found.checkpoint == ck and found.name == "Robin"
    assert found.info is not None and found.info.name.endswith(".toml")


def test_the_trainers_voice_folder_leads_to_the_checkpoint_beside_it(tmp_path):
    ck = checkpoint(tmp_path / "run")
    para = tmp_path / "run" / "paraphernalia_robin_00010000"
    for dropped in (para, para / "beatrice_paraphernalia_robin_00010000.toml",
                    para / "phone_extractor.bin", tmp_path / "run"):
        assert imp.inspect(dropped).checkpoint == ck, dropped


def test_a_checkpoint_without_names_is_named_after_its_file(tmp_path):
    ck = tmp_path / "checkpoint_gravel_voice_00002000.pt.gz"
    ck.write_bytes(b"\x1f\x8b" + bytes(imp.MIN_BYTES))
    found = imp.inspect(ck)
    assert found.info is None and found.name == "Gravel voice"


@pytest.mark.parametrize("name, head, big, why", [
    ("voice.pth", b"PK", False, "size"),
    ("voice.pth", b"<html>", True, "unknown"),
    ("added_IVF256_Flat_nprobe_1_voice_v2.index", b"x", True, "index"),
    ("song.mp3", b"x", False, "unknown"),
    ("checkpoint_tiny.pt.gz", bytes([0x1F, 0x8B]), False, "size"),
    ("checkpoint_fake.pt.gz", b"not gzip", True, "unknown"),
    ("waveform_generator.bin", b"x", False, "vst"),
], ids=lambda v: v if isinstance(v, str) else None)
def test_what_cant_be_imported_says_why(tmp_path, name, head, big, why):
    f = tmp_path / name
    f.write_bytes(head + (bytes(imp.MIN_BYTES) if big else b"x" * 10))
    with pytest.raises(imp.Refused) as e:
        imp.inspect(f)
    assert e.value.why == why


def test_a_voice_folder_without_its_checkpoint_is_refused(tmp_path):
    ck = checkpoint(tmp_path / "run")
    ck.unlink()
    with pytest.raises(imp.Refused) as e:
        imp.inspect(tmp_path / "run" / "paraphernalia_robin_00010000")
    assert e.value.why == "missing"


# ---------------------------------------------------------------- keeping them
def test_a_saved_voice_never_points_outside_the_models_folder(app_dir):
    imp.path().write_text(json.dumps({"voices": [
        {"id": "imp-ok1", "name": "Fine", "model": "imp-m1", "speaker": 0, "pitch_hz": 200},
        {"id": "imp-bad", "name": "Escape", "model": "..\\..\\Windows", "speaker": 0},
        {"id": "../x", "name": "Bad id", "model": "imp-m2"},
        "not a voice"]}), encoding="utf-8")
    assert [v["id"] for v in imp.Store().voices] == ["imp-ok1"]


def test_delete_sets_the_model_aside_and_undo_brings_it_back(app_dir):
    (imp.models_dir() / "imp-m1").mkdir(parents=True)
    s = imp.Store()
    s.add([imp.clean({"id": "imp-v1", "name": "Robin", "model": "imp-m1"})])
    gone = s.remove("imp-v1")
    assert s.voices == [] and not (imp.models_dir() / "imp-m1").exists()
    assert imp.Store().voices == []
    assert s.restore(gone)
    assert [v["id"] for v in imp.Store().voices] == ["imp-v1"]
    assert (imp.models_dir() / "imp-m1").is_dir()
    # deleted and the app closed: the next start clears it for good
    s.remove("imp-v1")
    imp.prune()
    assert not any(imp.models_dir().iterdir())


def test_the_helper_is_told_where_imported_voices_are(app_dir):
    from soundboard.speech.ai import aivoice
    env = aivoice.helper_env({})
    assert env["ONIONBOARD_IMPORTED_AI_VOICES"] == str(imp.path())
    assert env["ONIONBOARD_AI_MODELS"] == str(imp.models_dir())


def test_only_an_ai_voices_add_on_that_runs_them_lists_them(tmp_path):
    def info(v):
        return modules.ModuleInfo(id="ai-voices", name="", version=v, description="",
                                  kind="service", path=tmp_path)
    assert not imp.version_ok(info("0.5.0")) and not imp.version_ok(info("?"))
    assert imp.version_ok(info("0.6.0")) and imp.version_ok(info("1.0"))
    assert json.loads((ADDON / "module.json").read_text(encoding="utf-8"))["version"] == "0.6.0"


# ---------------------------------------------------------------- the helper's side
@pytest.fixture
def helper(monkeypatch, tmp_path):
    sys.path.insert(0, str(ADDON))
    try:
        import helper
        yield helper
    finally:
        sys.path.remove(str(ADDON))
        for m in ("converter", "helper", "protocol"):
            sys.modules.pop(m, None)


def test_the_helper_runs_an_imported_voice_on_its_own_model(helper, tmp_path, monkeypatch):
    models = tmp_path / "models"
    f = tmp_path / "imports.json"
    f.write_text(json.dumps({"voices": [
        {"id": "imp-v1", "name": "Robin", "model": "imp-m1", "speaker": 2, "pitch_hz": 223},
        {"id": "imp-v2", "name": "Sneaky", "model": "../escape", "speaker": 0}]}),
        encoding="utf-8")
    monkeypatch.setenv("ONIONBOARD_IMPORTED_AI_VOICES", str(f))
    monkeypatch.setenv("ONIONBOARD_AI_MODELS", str(models))
    voices = helper.load_voices()
    mine = helper.pick(voices, "imp-v1")
    assert mine["mix"] == [[2, 1.0]] and mine["pitch_hz"] == 223
    assert helper.folder_for(mine) == models / "imp-m1"
    assert not any(v["id"] == "imp-v2" for v in voices["voices"])
    built = voices["voices"][0]
    assert helper.folder_for(built) == helper.model_dir()
    # its own model isn't there: switching to it is refused, not run on another
    conv = type("Conv", (), {"t": 2, "auto_pitch": True, "set_voice": lambda s, v: None})()
    with pytest.raises(ValueError):
        helper.switch_model(conv, mine, helper.model_dir())


def test_the_helpers_self_test_never_times_another_voice(helper, capsys):
    assert helper.main(["--self-test", "--voice", "imp-gone"]) == 1
    assert "no voice" in capsys.readouterr().out


def test_import_model_reads_names_and_pitch_from_the_trainers_file(tmp_path):
    sys.path.insert(0, str(ADDON / "tools"))
    try:
        import import_model
        ck = checkpoint(tmp_path / "run")
        info = import_model.info_for(ck)
        assert info is not None
        assert import_model.speakers(1, info, "Fallback") == [
            {"index": 0, "name": "Robin", "pitch_hz": 223.2}]
        assert import_model.speakers(2, None, "Mine") == [
            {"index": 0, "name": "Mine 1", "pitch_hz": 0.0},
            {"index": 1, "name": "Mine 2", "pitch_hz": 0.0}]
        assert import_model.why(MemoryError()) == "memory"
        assert import_model.why(RuntimeError("Error(s) in loading state_dict for X")) == "version"
    finally:
        sys.path.remove(str(ADDON / "tools"))
        sys.modules.pop("import_model", None)


def test_the_converter_add_on_is_pinned_and_ships_with_the_app():
    mj = json.loads((CONVERTER / "module.json").read_text(encoding="utf-8"))
    assert mj["id"] == imp.ADDON_ID and mj["kind"] == "service"
    reqs = [ln for ln in (CONVERTER / "requirements.txt").read_text().splitlines()
            if ln and not ln.startswith("#")]
    assert all("==" in r or r.startswith("--extra-index-url https://") for r in reqs), reqs
    src = (CONVERTER / "convert.py").read_text(encoding="utf-8")
    assert "huggingface.co/fierce-cats/beatrice-trainer/resolve/" in src


# ---------------------------------------------------------------- converting
FAKE_CONVERT = r'''
import json, sys
from pathlib import Path
a = sys.argv[1:]
out = Path(a[a.index("--out") + 1])
mode = Path(__file__).with_name("mode.txt").read_text()
print(json.dumps({"step": "load"}), flush=True)
print("some torch warning", flush=True)
if mode.startswith("error:"):
    print(json.dumps({"error": mode[6:], "text": "nope"}), flush=True)
    sys.exit(1)
if mode == "hang":
    import time; time.sleep(60)
out.mkdir(parents=True)
for f in ("stream.onnx", "stream4.onnx", "speaker.onnx", "voices.npz"):
    (out / f).write_bytes(b"x")
n = 2 if mode == "two" else 1
meta = {"speakers": [{"index": i, "name": ["Robin", "Wren"][i], "pitch_hz": 220.0}
                     for i in range(n)]}
print(json.dumps({"step": "stream"}), flush=True)
print(json.dumps({"done": meta}), flush=True)
'''
FAKE_HELPER = r'''
import sys
print("real-time factor 0.173" if "--self-test" in sys.argv else "?", flush=True)
'''


def _fakes(tmp_path, mode="ok"):
    conv_dir, ai_dir = tmp_path / "voice-import", tmp_path / "ai-voices"
    for d, code in ((conv_dir, FAKE_CONVERT), (ai_dir, FAKE_HELPER)):
        d.mkdir(parents=True, exist_ok=True)
        (d / "main.py").write_text(code, encoding="utf-8")
    (conv_dir / "mode.txt").write_text(mode, encoding="utf-8")
    conv = modules.ModuleInfo(id=imp.ADDON_ID, name="", version="1.0.0", description="",
                              kind="service", path=conv_dir,
                              command=[sys.executable, str(conv_dir / "main.py")])
    ai = modules.ModuleInfo(id="ai-voices", name="", version="0.6.0", description="",
                            kind="service", path=ai_dir,
                            command=[sys.executable, str(ai_dir / "main.py")])
    return conv, ai


def test_an_import_converts_checks_it_runs_and_keeps_it(app_dir, tmp_path):
    conv, ai = _fakes(tmp_path)
    steps = []
    voices = imp.run_import(conv, ai, imp.inspect(checkpoint(tmp_path / "run")), "Robin",
                            steps.append)
    assert steps == ["load", "stream", "test"]
    (v,) = voices
    assert v["name"] == "Robin" and v["rtf"] == 0.173 and v["pitch_hz"] == 220.0
    assert (imp.models_dir() / v["model"] / "stream.onnx").is_file()
    assert [x["id"] for x in imp.Store().panel_voices()] == [v["id"]]
    assert not list(imp.models_dir().glob("*.part")) and not list(imp.models_dir().glob("*.json"))


def test_a_model_with_two_speakers_makes_two_voices(app_dir, tmp_path):
    conv, ai = _fakes(tmp_path, "two")
    voices = imp.run_import(conv, ai, imp.inspect(checkpoint(tmp_path / "run")), "Duo")
    assert [v["name"] for v in voices] == ["Robin", "Wren"]
    assert len({v["model"] for v in voices}) == 1 and [v["speaker"] for v in voices] == [0, 1]


@pytest.mark.parametrize("mode, why", [("error:unsafe", "unsafe"), ("error:version", "version")])
def test_a_failed_import_says_why_and_leaves_nothing_behind(app_dir, tmp_path, mode, why):
    conv, ai = _fakes(tmp_path, mode)
    with pytest.raises(imp.Failed) as e:
        imp.run_import(conv, ai, imp.inspect(checkpoint(tmp_path / "run")), "Robin")
    assert e.value.why == why
    assert imp.Store().voices == [] and not any(imp.models_dir().iterdir())


def test_stop_ends_an_import_at_once(app_dir, tmp_path):
    conv, ai = _fakes(tmp_path, "hang")
    with pytest.raises(imp.Failed) as e:
        imp.run_import(conv, ai, imp.inspect(checkpoint(tmp_path / "run")), "Robin",
                       lambda s: None, lambda: True)
    assert e.value.why == "stopped" and not any(imp.models_dir().iterdir())


def test_an_old_ai_voices_add_on_is_never_given_one(app_dir, tmp_path):
    conv, ai = _fakes(tmp_path)
    ai.version = "0.5.0"
    with pytest.raises(imp.Failed) as e:
        imp.run_import(conv, ai, imp.inspect(checkpoint(tmp_path / "run")), "Robin")
    assert e.value.why == "setup"


# ---------------------------------------------------------------- the card's section
def _panel(tmp_path, version="0.6.0"):
    from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
    folder = tmp_path / "mods" / "ai-voices"
    folder.mkdir(parents=True)
    mj = json.loads((ADDON / "module.json").read_text(encoding="utf-8"))
    mj["version"] = version
    (folder / "module.json").write_text(json.dumps(mj), encoding="utf-8")
    (folder / "voices.json").write_bytes((ADDON / "voices.json").read_bytes())
    (folder / "model").mkdir()
    for f in ("stream.onnx", "speaker.onnx", "voices.npz"):
        (folder / "model" / f).write_bytes(b"x")
    (folder / ".venv" / "Scripts").mkdir(parents=True)
    (folder / ".venv" / "Scripts" / "python.exe").write_bytes(b"x")
    vi = tmp_path / "mods" / "voice-import"
    vi.mkdir()
    (vi / "module.json").write_bytes((CONVERTER / "module.json").read_bytes())
    return AiVoicePanel(AiVoiceController(VoiceChain(), lambda e: None), {},
                        modules.discover([tmp_path / "mods"]))


def test_imported_voices_get_cards_in_their_own_section(qapp, app_dir, tmp_path):
    (imp.models_dir() / "imp-m1").mkdir(parents=True)
    imp.Store().add([imp.clean({"id": "imp-v1", "name": "Robin", "model": "imp-m1",
                                "pitch_hz": 223})])
    p = _panel(tmp_path)
    try:
        s = p.sec_import
        tile = p._tile["imp-v1"]
        assert s.grid.indexOf(tile) >= 0 and p._tile_grid.indexOf(tile) < 0
        assert not s.add_tile.isHidden()
        assert p._group_count("") == len(p.voices) - 1   # not counted among Onion voices
        p.pick("imp-v1")
        assert p.s["voice"] == "imp-v1"
        s.delete("imp-v1")
        assert "imp-v1" not in p._tile and s.undo_bar.active()
        s.undo_bar.undo()
        assert "imp-v1" in p._tile
    finally:
        p.shutdown()
        p.deleteLater()


def test_imported_cards_never_hold_the_panel_wide(qapp, app_dir, tmp_path):
    """In a narrow window the imported cards take the Onion voices' columns and stay
    inside it (their fixed widths once held the panel at four a row, wider than it)."""
    from PySide6.QtWidgets import QVBoxLayout, QWidget
    for i in range(3):
        (imp.models_dir() / f"imp-m{i}").mkdir(parents=True)
        imp.Store().add([imp.clean({"id": f"imp-v{i}", "name": f"Voice {i}",
                                    "model": f"imp-m{i}", "pitch_hz": 200})])
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    p = _panel(tmp_path)
    lay.addWidget(p)
    try:
        host.resize(460, 900)
        host.show()
        for _i in range(3):
            qapp.processEvents()
            host.resize(460, host.sizeHint().height())
        s = p.sec_import
        assert host.width() == 460 and s._cols == p._tile_cols == 1
        for c in s._cards:
            assert c.mapTo(host, c.rect().topRight()).x() < host.width()
    finally:
        p.shutdown()
        host.close()
        host.deleteLater()


def test_an_old_ai_voices_add_on_hides_them_and_offers_update(qapp, app_dir, tmp_path):
    (imp.models_dir() / "imp-m1").mkdir(parents=True)
    imp.Store().add([imp.clean({"id": "imp-v1", "name": "Robin", "model": "imp-m1"})])
    p = _panel(tmp_path, "0.5.0")
    try:
        s = p.sec_import
        assert "imp-v1" not in p._tile
        assert s.add_tile.isHidden() and not s.b_update.isHidden()
        assert not s.note.isHidden()
    finally:
        p.shutdown()
        p.deleteLater()


def test_a_file_that_cant_be_imported_says_so_under_the_cards(qapp, app_dir, tmp_path):
    p = _panel(tmp_path)
    try:
        f = tmp_path / "voice.index"
        f.write_bytes(b"x")
        p.sec_import.start(f)
        assert not p.sec_import.note.isHidden() and ".pth" in p.sec_import.note.text()
    finally:
        p.shutdown()
        p.deleteLater()


def test_import_cant_be_pressed_until_the_permission_is_ticked(qapp, tmp_path):
    from PySide6.QtWidgets import QWidget

    from soundboard.features.voice.ai.aivoiceimport import ImportDialog
    w = QWidget()
    d = ImportDialog(imp.inspect(checkpoint(tmp_path / "run")), True, w)
    try:
        assert not d.ok.isChecked() and not d.go.isEnabled()
        d.ok.setChecked(True)
        assert d.go.isEnabled()
        d.name.setText("   ")
        assert not d.go.isEnabled()
    finally:
        d.deleteLater()
        w.deleteLater()


def test_a_whole_import_from_the_card(qapp, app_dir, tmp_path, monkeypatch):
    """Drop, tick, convert (the stand-in converter), and its card is there."""
    from soundboard.features.voice.ai import aivoiceimport as ui
    p = _panel(tmp_path)
    conv, ai = _fakes(tmp_path / "f")
    s = p.sec_import
    s.converter = conv
    monkeypatch.setattr(s, "_ai", lambda: ai)
    monkeypatch.setattr(conv.__class__, "installed", property(lambda _s: True))
    opened = []
    monkeypatch.setattr(ui.ImportDialog, "open", lambda d: opened.append(d))
    try:
        (tmp_path / "f").mkdir(exist_ok=True)
        s.start(checkpoint(tmp_path / "run"))
        (d,) = opened
        d.ok.setChecked(True)
        d.done(1)
        assert process_events(qapp, lambda: not s.busy() and any(
            v.get("imported") for v in p.voices), timeout=30)
        assert s.fail.isHidden() and s.work.isHidden()
        vid = next(v["id"] for v in p.voices if v.get("imported"))
        assert s.grid.indexOf(p._tile[vid]) >= 0
    finally:
        p.shutdown()
        p.deleteLater()


def test_the_section_says_why_an_import_failed(qapp, app_dir, tmp_path):
    p = _panel(tmp_path)
    try:
        s = p.sec_import
        s._done(False, [], "version")
        assert not s.fail.isHidden() and s.b_retry.isHidden()
        s._done(False, [], "timeout")
        assert not s.b_retry.isHidden()
        s.fail.hide()
        s._done(False, [], "stopped")
        assert s.fail.isHidden()
    finally:
        p.shutdown()
        p.deleteLater()


def test_every_failure_has_its_own_words():
    from soundboard.features.voice.ai.aivoiceimport import failed_text, refused_text
    whys = ("install", "unsafe", "not-beatrice", "version", "memory", "setup", "wont-run",
            "timeout", "disk", "full", "not-rvc", "rvc-version", "rvc-disk",
            "rvc-wont-run")
    assert len({failed_text(w) for w in whys}) == len(whys)
    assert len({refused_text(w) for w in ("index", "vst", "missing", "size", "unknown")}) == 5
