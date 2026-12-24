"""Voice from a clip: your clips (speech/ai/clipvoices.py), saying a sound in one through
the add-on's helper (a fake helper stands in: no model, no onnxruntime), the add-on's
download checks (addons/clip-voices/helper.py) and its section on the AI voices card
(features/voice/ai/clipvoicesection.py). No network."""
import hashlib
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from conftest import process_events
from soundboard.addons import clipaddon, modules
from soundboard.speech.ai import clipvoices, soundvoice

ROOT = Path(__file__).resolve().parent.parent.parent
ADDON = ROOT / "addons" / "clip-voices"
SR = 48000


def _wav(path: Path, seconds: float, rate: int = 24000, f: float = 180.0) -> Path:
    t = np.arange(int(seconds * rate)) / rate
    x = (0.4 * np.sin(2 * np.pi * f * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.tobytes())
    return path


# a helper.py that says a sound by copying it (the real one runs the voice model)
FAKE_HELPER = r'''
import sys, time, wave
a = sys.argv
if "--convert" in a:
    src, out = a[a.index("--convert") + 1], a[a.index("--out") + 1]
    if "slow" in open(a[a.index("--voice") + 1], "rb").read()[-8:].decode("latin-1"):
        time.sleep(30)
    print("status loading", flush=True)
    print("status running gpu", flush=True)
    with wave.open(src) as w:
        rate, data = w.getframerate(), w.readframes(w.getnframes())
    print("progress 0.500", flush=True)
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(data)
    print("progress 1.000", flush=True)
    print("done", flush=True)
'''


@pytest.fixture
def fake_addon(tmp_path):
    """An installed clip-voices add-on whose helper only copies the sound."""
    d = tmp_path / "modules" / "clip-voices"
    d.mkdir(parents=True)
    man = json.loads((ADDON / "module.json").read_text("utf-8"))
    man["command"] = [sys.executable, "{dir}/helper.py"]
    (d / "module.json").write_text(json.dumps(man), "utf-8")
    (d / "helper.py").write_text(FAKE_HELPER, "utf-8")
    (d / "model").mkdir()
    for f in clipvoices.MODEL_FILES:
        (d / "model" / f).write_bytes(b"x")
    return d


def test_a_clip_is_kept_only_with_the_permission_tick(app_dir, tmp_path):
    clip = _wav(tmp_path / "me.wav", 6.0)
    with pytest.raises(ValueError):
        clipvoices.add(str(clip), "Me", False)
    assert clipvoices.clips() == [] and not (app_dir / "clip-voices" / "clips.json").exists()
    c = clipvoices.add(str(clip), "  Me   talking ", True)
    assert c["name"] == "Me talking" and c["owned"] is True and 5.5 < c["seconds"] <= 6.0
    assert [v["id"] for v in clipvoices.voices()] == ["clip:" + c["id"]]
    kept = clipvoices.clip_path("clip:" + c["id"])
    assert kept is not None and kept.parent == app_dir / "clip-voices"
    with wave.open(str(kept)) as w:      # kept as a small mono WAV, on this PC
        assert w.getnchannels() == 1 and w.getframerate() == clipvoices.CLIP_RATE


def test_a_short_clip_says_why(app_dir, tmp_path):
    with pytest.raises(ValueError, match="too short"):
        clipvoices.add(str(_wav(tmp_path / "s.wav", 1.0)), "Short", True)
    assert clipvoices.clips() == []


def test_a_long_clip_is_cut_to_thirty_seconds(app_dir, tmp_path):
    c = clipvoices.add(str(_wav(tmp_path / "l.wav", 40.0)), "Long", True)
    with wave.open(str(clipvoices.clip_path("clip:" + c["id"]))) as w:
        assert w.getnframes() / w.getframerate() <= clipvoices.MAX_KEEP_S + 0.01


def test_remove_then_undo_brings_the_clip_back(app_dir, tmp_path):
    c = clipvoices.add(str(_wav(tmp_path / "me.wav", 5.0)), "Me", True)
    data = clipvoices.clip_bytes(c["id"])
    clipvoices.remove(c["id"])
    assert clipvoices.clips() == [] and clipvoices.clip_path("clip:" + c["id"]) is None
    clipvoices.restore(c, data)
    assert [x["id"] for x in clipvoices.clips()] == [c["id"]]


def test_a_list_entry_without_the_tick_or_its_file_is_ignored(app_dir, tmp_path):
    c = clipvoices.add(str(_wav(tmp_path / "me.wav", 5.0)), "Me", True)
    d = app_dir / "clip-voices"
    data = json.loads((d / "clips.json").read_text("utf-8"))
    data["clips"] += [dict(c, id="aaaaaaaaaaaa", owned=False),     # no tick
                      dict(c, id="bbbbbbbbbbbb"),                  # no file
                      dict(c, id="../../evil")]                    # not an id
    (d / "aaaaaaaaaaaa.wav").write_bytes(b"x")
    (d / "clips.json").write_text(json.dumps(data), "utf-8")
    assert [x["id"] for x in clipvoices.clips()] == [c["id"]]
    assert clipvoices.clip_path("clip:../../evil") is None


def test_a_sound_is_said_in_the_clip_voice_through_the_helper(app_dir, tmp_path, fake_addon,
                                                             monkeypatch):
    c = clipvoices.add(str(_wav(tmp_path / "me.wav", 5.0)), "Me", True)
    mod = clipvoices.module([fake_addon.parent])
    assert mod is not None
    monkeypatch.setattr(clipvoices, "module", lambda dirs=None: mod)
    x = (0.3 * np.sin(np.arange(SR) / SR * 2 * np.pi * 220)).astype(np.float32)
    seen = []
    y = soundvoice.render(x, SR, "clip:" + c["id"], progress=seen.append)
    assert y.dtype == np.float32 and len(y) == len(x)
    assert np.abs(y - x).max() < 1e-3            # the fake helper hands it straight back
    assert seen and seen == sorted(seen) and seen[-1] == pytest.approx(1.0)


def test_a_missing_clip_or_add_on_is_unavailable_not_a_crash(app_dir, tmp_path, monkeypatch):
    x = np.zeros(SR, np.float32)
    with pytest.raises(soundvoice.Unavailable, match="gone"):
        soundvoice.render(x, SR, "clip:000000000000")
    c = clipvoices.add(str(_wav(tmp_path / "me.wav", 5.0)), "Me", True)
    monkeypatch.setattr(clipvoices, "module", lambda dirs=None: None)
    with pytest.raises(soundvoice.Unavailable, match="isn't installed"):
        soundvoice.render(x, SR, "clip:" + c["id"])
    with pytest.raises(soundvoice.Unavailable, match="longer"):
        soundvoice.render(np.zeros(int(SR * (clipvoices.MAX_S + 1)), np.float32), SR,
                          "clip:" + c["id"])


def test_cancel_stops_the_helper(app_dir, tmp_path, fake_addon, monkeypatch):
    import time
    clip = _wav(tmp_path / "me.wav", 5.0)
    with open(clip, "ab") as f:
        f.write(b"slow")        # the fake helper waits 30 s for this one
    c = clipvoices.add(str(clip), "Me", True)
    (app_dir / "clip-voices" / f"{c['id']}.wav").write_bytes(clip.read_bytes())
    mod = clipvoices.module([fake_addon.parent])
    t0 = time.monotonic()
    with pytest.raises(clipvoices.Unavailable, match="stopped"):
        clipvoices.render(np.zeros(SR, np.float32), SR, "clip:" + c["id"], mod=mod,
                          cancel=lambda: time.monotonic() - t0 > 0.5)
    assert time.monotonic() - t0 < 10


# ---------------------------------------------------------------- the add-on's helper
def _helper_copy(tmp_path) -> Path:
    d = tmp_path / "addon"
    d.mkdir()
    for f in ("helper.py", "seedvc_onnx.py", "features.py"):
        (d / f).write_bytes((ADDON / f).read_bytes())
    return d


def _pack(d: Path, chunks: dict[str, bytes], files: dict[str, bytes], base: str):
    pack = {"name": "t", "base_url": base,
            "files": [{"path": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
                      for n, b in files.items()],
            "chunks": [{"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
                       for n, b in chunks.items()]}
    pack["total_size"] = sum(len(b) for b in chunks.values())
    (d / "pack.json").write_text(json.dumps(pack), "utf-8")


def _run_helper(d: Path, *args):
    return subprocess.run([sys.executable, "helper.py", *args], cwd=d, capture_output=True,
                          text=True, timeout=60)


def test_the_helper_only_downloads_from_github(tmp_path):
    d = _helper_copy(tmp_path)
    _pack(d, {"a.part001": b"abc"}, {"a.onnx": b"abc"}, "https://example.com/")
    r = _run_helper(d, "--download")
    assert r.returncode == 1 and "can't use" in r.stdout
    (d / "pack.json").unlink()
    r = _run_helper(d, "--download")
    assert r.returncode == 1 and "doesn't say where" in r.stdout


def test_the_helper_joins_and_checks_the_chunks(tmp_path, monkeypatch):
    """Chunks already fetched (a cut-off download) are joined, every file checked; a
    damaged one is refused and its chunks thrown away so the next try starts clean."""
    d = _helper_copy(tmp_path)
    files = {"one.onnx": b"1" * 70, "config.json": b"{}" * 20}
    blob = b"".join(files.values())
    chunks = {"t.part001": blob[:50], "t.part002": blob[50:]}
    _pack(d, chunks, files, "https://github.com/x/y/releases/download/t/")
    (d / ".download").mkdir()
    for n, b in chunks.items():
        (d / ".download" / n).write_bytes(b)
    sys.path.insert(0, str(d))
    try:
        import importlib
        helper = importlib.import_module("helper")
        importlib.reload(helper)
        assert helper.download(lambda s: None) == 0
        assert (d / "model" / "one.onnx").read_bytes() == files["one.onnx"]
        assert helper.model_ready() and not (d / ".download").exists()
        # damaged: a file's bytes don't match pack.json
        import shutil
        shutil.rmtree(d / "model")
        (d / ".download").mkdir()
        bad = dict(chunks, **{"t.part002": b"X" * len(chunks["t.part002"])})
        for n, b in bad.items():
            (d / ".download" / n).write_bytes(b)
        monkeypatch.setattr(helper, "_fetch", lambda *a, **k: None)   # (no network)
        assert helper.download(lambda s: None) == 1
        assert not (d / "model").exists() and not (d / ".download").exists()
    finally:
        sys.path.remove(str(d))
        sys.modules.pop("helper", None)


def test_the_helper_says_the_model_is_missing(tmp_path):
    d = _helper_copy(tmp_path)
    r = _run_helper(d, "--convert", "a.wav", "--voice", "b.wav", "--out", "c.wav")
    assert r.returncode == 2 and "isn't downloaded" in r.stdout


def test_the_add_on_ships_its_pack_and_licences():
    man = json.loads((ADDON / "module.json").read_text("utf-8"))
    assert man["id"] == clipaddon.MODULE_ID and man["kind"] == clipaddon.KIND
    assert any("--download" in s for s in man["install"])
    pack = json.loads((ADDON / "pack.json").read_text("utf-8"))
    assert pack["base_url"] == f"{clipaddon.DOWNLOADS}{clipaddon.TAG}/"
    assert all(len(c["sha256"]) == 64 for c in pack["chunks"] + pack["files"])
    assert sum(f["size"] for f in pack["files"]) == pack["total_size"]
    for f in ("LICENSE-Apache-2.0.txt", "LICENSE-BigVGAN.txt", "README.md"):
        assert (ADDON / f).is_file()
    for line in (ADDON / "requirements.txt").read_text("utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            assert "==" in line   # pinned


def test_a_local_zip_stands_in_for_github(tmp_path, monkeypatch):
    import zipfile
    z = tmp_path / "ClipVoices-module.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(ADDON / "module.json", "clip-voices/module.json")
    monkeypatch.setenv(clipaddon.LOCAL_ENV, str(z))
    offer = clipaddon.latest()
    assert offer is not None and offer.local == z and offer.version == "0.1.0"


# ---------------------------------------------------------------- the card's section
def _section(fake_addon=None):
    from soundboard.features.voice.ai.clipvoicesection import ClipVoiceSection
    s = ClipVoiceSection()
    if fake_addon is not None:
        s.set_modules(modules.discover([fake_addon.parent]))
    return s


def test_section_offers_the_download_until_it_is_set_up(qapp, app_dir):
    s = _section()
    try:
        assert not s.missing.isHidden() and s.ready.isHidden()
        assert not s._remove_btn.isVisible()     # (the ⋯ menu's Remove)
        assert "820 MB" in s.lbl_missing.text()
    finally:
        s.deleteLater()


def test_section_lists_your_clips_and_how_fast_it_runs(qapp, app_dir, tmp_path, fake_addon):
    (fake_addon / "selftest.json").write_text(json.dumps(
        {"gpu": True, "sound_rtf": 0.7, "live_rtf": 2.4, "live": False}), "utf-8")
    s = _section(fake_addon)
    try:
        assert s.missing.isHidden() and not s.ready.isHidden()
        assert "7 s" in s.lbl_speed.text() and "sounds only" in s.lbl_speed.text().lower()
        assert not s.lbl_empty.isHidden() and s.rows == []
        clipvoices.add(str(_wav(tmp_path / "me.wav", 5.0)), "Me", True)
        s._fill()
        assert [r.name.text() for r in s.rows] == ["Me"] and s.lbl_empty.isHidden()
        s.rows[0].b_remove.click()
        assert s.rows == [] and clipvoices.clips() == []
    finally:
        s.deleteLater()


def test_remove_shows_only_while_there_is_something_to_delete(qapp, app_dir, fake_addon):
    """A copy that came with the app keeps its own files: once what its install added is
    gone, Remove goes too (it stayed, and said "removed" again with nothing to delete)."""
    from soundboard.addons import clipaddon
    s = _section(fake_addon)
    try:
        assert s._remove_btn.isVisible() and not s.more.isHidden()
        clipaddon.remove(s.module)
        s.refresh()
        assert not s._remove_btn.isVisible() and s.more.isHidden()
    finally:
        s.deleteLater()


def test_adding_a_clip_from_the_section(qapp, app_dir, tmp_path, fake_addon):
    s = _section(fake_addon)
    try:
        s._adding(str(_wav(tmp_path / "me.wav", 5.0)), "Buddy")
        assert process_events(qapp, lambda: bool(s.rows))
        assert s.rows[0].name.text() == "Buddy"
    finally:
        s.deleteLater()


def test_add_clip_dialog_needs_a_file_and_the_tick(qapp):
    from soundboard.features.voice.ai.clipvoicesection import AddClipDialog
    d = AddClipDialog()
    try:
        assert not d.yes_btn.isEnabled()
        d.set_file("C:/clips/Buddy talking.wav")
        assert d.name == "Buddy talking" and not d.yes_btn.isEnabled()
        d.chk_owned.setChecked(True)
        assert d.yes_btn.isEnabled()
    finally:
        d.deleteLater()


def test_picker_shows_clip_voices_once_the_add_on_is_set_up(app_dir, tmp_path, fake_addon,
                                                            monkeypatch):
    from soundboard.features.sounds.editor.voicepicker import Catalog
    from soundboard.features.voice.ai.clipvoicesection import add_to_catalog
    c = clipvoices.add(str(_wav(tmp_path / "me.wav", 5.0)), "Me", True)
    cat = Catalog(ai=[{"id": "pixie", "name": "Pixie"}], ai_ready=False)
    monkeypatch.setattr(clipvoices, "module", lambda dirs=None: None)
    add_to_catalog(cat)
    assert not cat.ai_ready
    monkeypatch.setattr(clipvoices, "module",
                        lambda dirs=None: modules.find(clipaddon.MODULE_ID, [fake_addon.parent]))
    add_to_catalog(cat)
    assert cat.ai_ready and [v["id"] for v in cat.ai] == ["clip:" + c["id"]]


def test_a_long_name_is_cut_at_a_word():
    long = "Grandpa telling the long fishing story again at the lake house"
    n = clipvoices._name(long)
    assert len(n) <= clipvoices.NAME_MAX and n.endswith("…")
    assert long.startswith(n[:-1]) and long[len(n) - 1] == " "
    assert clipvoices._name("  two\n words ") == "two words"


def test_undo_puts_the_clip_back_in_its_place(app_dir, tmp_path):
    for i, n in enumerate(("one", "two", "three")):
        clipvoices.add(str(_wav(tmp_path / "c.wav", 5)), n, True)
        lst = clipvoices._read_list()
        lst[-1]["added"] = 1000 + i
        clipvoices._write_list(lst)
    two = clipvoices.clips()[1]
    data = clipvoices.clip_bytes(two["id"])
    clipvoices.remove(two["id"])
    clipvoices.restore(two, data)
    assert [c["name"] for c in clipvoices.clips()] == ["one", "two", "three"]
