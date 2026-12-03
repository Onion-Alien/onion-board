"""Computer voices to download (speech/voicecatalog.py, ui/voice/computervoices.py) and
the licence filter that picks them (scripts/buildtools/make_piper_voices.py)."""
import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

from soundboard.addons import modules
from soundboard.core import updates
from soundboard.speech import customvoices, voicecatalog as vc
from tests.conftest import process_events

ROOT = Path(__file__).resolve().parents[1]


def _builder():
    spec = importlib.util.spec_from_file_location(
        "make_piper_voices", ROOT / "scripts" / "buildtools" / "make_piper_voices.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("card, kept", [
    ("* License: CC0", "CC0"),
    ("* License: CC BY 4.0\nlicense: mit", "CC BY"),
    ("* License: Attribution-ShareAlike 4.0 International", "CC BY-SA"),
    ("* License: public domain", "CC0"),
    ("* License: CC BY-NC-SA 4.0", ""),
    ("* License: See URL", ""),
    ("* License: Unknown", ""),
    ("* License: AGPLv3", ""),
    ("* License: All rights reserved", ""),
    ("no licence line at all", ""),
    # its own data is free, but it was fine-tuned from a research-only voice
    ("* License: CC0\n\nFinetuned from U.S. English lessac voice (medium quality).", ""),
    ("* License: CC BY 4.0\n\nFinetuned from U.S. English Ryan voice (low quality).", ""),
    ("* License: CC0\n\nFinetuned from the rdh base model (medium quality; CC0).", "CC0"),
])
def test_only_voices_we_can_pass_on_are_kept(card, kept):
    assert _builder().judge(card)[0] == kept


def test_asset_names_are_plain_ascii():
    assert _builder().asset("pt_PT-tugão-medium") == "pt_PT-tugao-medium"


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()


def _entry(key="en_GB-alba-medium", data=b"zip", sample=b"mp3", **over):
    e = {"key": key, "asset": key, "name": "Alba", "language": "en-GB",
         "language_name": "English", "country": "Great Britain", "quality": "medium",
         "speakers": 1, "licence": "CC BY",
         "zip": {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()},
         "sample": {"size": len(sample), "sha256": hashlib.sha256(sample).hexdigest()}}
    e.update(over)
    return e


def test_the_list_leaves_out_anything_malformed():
    good = _entry()
    voices = vc.parse({"voices": [
        good, _entry(key="../evil"), _entry(asset="a/b"), {"key": "x"},
        {**_entry(key="y"), "zip": {"size": 1, "sha256": "not-a-sha"}}, "junk"]})
    assert [v.key for v in voices] == ["en_GB-alba-medium"]
    assert voices[0].id == "piper:voice/en_GB-alba-medium"


def _serve(monkeypatch, files: dict[str, bytes]):
    """updates.fetch answers from `files` by name, checking the SHA-256 as it does."""
    seen = []

    def fetch(url, sha, dest, trusted, *a, **k):
        assert url.startswith(vc.OWN) and trusted == (vc.OWN,)
        data = files[url.rsplit("/", 1)[1]]
        if hashlib.sha256(data).hexdigest() != sha:
            raise updates.UpdateError("checksum")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        seen.append(url)
        return dest
    monkeypatch.setattr(updates, "fetch", fetch)
    return seen


def test_download_takes_only_the_voice_files_out(app_dir, monkeypatch):
    data = _zip({"voice.onnx": b"model", "voice.onnx.json": b"{}",
                 "MODEL_CARD.txt": b"CC BY", "../../evil.txt": b"no", "extra.dll": b"no"})
    (v,) = vc.parse({"voices": [_entry(data=data)]})
    _serve(monkeypatch, {f"{v.asset}.zip": data})
    path = vc.download(v)
    d = vc.voice_dir(v.key)
    assert path == d / "voice.onnx" and path.read_bytes() == b"model"
    assert sorted(p.name for p in d.iterdir()) == sorted([*vc.FILES, vc.ABOUT])
    assert not (app_dir / "evil.txt").exists() and not list(app_dir.rglob("*.zip"))
    got = vc.installed()
    assert list(got) == [v.id] and got[v.id][0] == path and got[v.id][1] == "en-GB"
    vc.remove(v.key)
    assert vc.installed() == {} and not d.exists()


def test_a_download_that_isnt_a_voice_is_refused(app_dir, monkeypatch):
    data = _zip({"readme.txt": b"hi"})
    (v,) = vc.parse({"voices": [_entry(data=data)]})
    _serve(monkeypatch, {f"{v.asset}.zip": data})
    with pytest.raises(updates.UpdateError):
        vc.download(v)
    assert vc.installed() == {} and not list(app_dir.rglob("*.zip"))


def test_a_changed_file_is_never_kept(app_dir, monkeypatch):
    (v,) = vc.parse({"voices": [_entry(data=b"what the list says")]})
    _serve(monkeypatch, {f"{v.asset}.zip": b"something else"})
    with pytest.raises(updates.UpdateError):
        vc.download(v)
    assert vc.installed() == {}


def test_the_list_is_checked_against_github(app_dir, monkeypatch):
    catalog = json.dumps({"voices": [_entry()]}).encode()
    release = {"id": 7, "assets": [{
        "name": "catalog.json", "browser_download_url": vc.OWN + "catalog.json",
        "digest": "sha256:" + hashlib.sha256(catalog).hexdigest(), "size": len(catalog)}]}
    monkeypatch.setattr(updates, "_get", lambda url, *a, **k: release)
    _serve(monkeypatch, {"catalog.json": catalog})
    assert [v.key for v in vc.fetch_catalog()] == ["en_GB-alba-medium"]
    assert [v.key for v in vc.offline_catalog()] == ["en_GB-alba-medium"]   # kept


def test_a_downloaded_voice_reads_through_the_reader(app_dir, monkeypatch):
    d = vc.voice_dir("en_GB-alba-medium")
    d.mkdir(parents=True)
    for f in vc.FILES:
        (d / f).write_bytes(b"x")
    monkeypatch.setattr(customvoices.SapiTTS, "warm_up", lambda self: [])
    vs = customvoices.VoiceSet()
    read = []
    monkeypatch.setattr(vs.reader, "synth", lambda text, model, rate=0: read.append(model) or (
        __import__("numpy").zeros(1, "float32"), 22050))
    voices = vs.warm_up()
    vid = "piper:voice/en_GB-alba-medium"
    assert vid in voices and vs.voice_langs[vid] == "en-GB"
    assert vid not in vs.languages            # not a language's own voice card
    vs.synth("hello", vid)
    assert read == [d / "voice.onnx"]
    assert customvoices.label(vid).startswith("en_GB-alba-medium")   # no about.json: its key


# ---------------------------------------------------------------- the card and window
def _panel(qapp, app_dir, monkeypatch, addon: bool):
    from soundboard.speech.aivoice import AiVoiceController
    from soundboard.ui.voice import computervoices as cv
    from soundboard.ui.voice.aivoicepanel import AiVoicePanel
    from soundboard.voicefx import VoiceChain
    monkeypatch.setattr(cv, "can_read", lambda m: addon and m is not None)
    voices = vc.parse({"voices": [_entry(), _entry(key="de_DE-thorsten-medium",
                                                   language="de-DE", name="Thorsten")]})
    monkeypatch.setattr(vc, "fetch_catalog", lambda cancelled=None: voices)
    mods = [modules.ModuleInfo("ai-voices", "AI voices", "1", "", "service", app_dir)] \
        if addon else []

    class Engine:
        played = []

        def play(self, *a, **k):
            self.played.append(a)
    return AiVoicePanel(AiVoiceController(VoiceChain(), lambda e: None), {}, mods, Engine())


def test_without_the_add_on_the_list_shows_but_download_waits(qapp, app_dir, monkeypatch):
    p = _panel(qapp, app_dir, monkeypatch, addon=False)
    try:
        c = p.computer
        assert c.get_tile in p._computer_cards()
        c.open_list()
        w = c.window_
        assert process_events(qapp, lambda: len(w.rows) == 2)
        assert w.needs.isVisibleTo(w) and w.b_addon.text() == "Get AI voices"
        row = w.rows["de_DE-thorsten-medium"]
        assert not row.b_get.isEnabled() and row.b_get.toolTip()
        assert row.b_hear.accessibleName()     # an icon button says what it is
        w.close()
        # a voice downloaded before: its card opens the list (which says why), never dead
        d = vc.voice_dir("en_GB-alba-medium")
        d.mkdir(parents=True)
        for f in vc.FILES:
            (d / f).write_bytes(b"x")
        c.refresh()
        picked = []
        c.picked.connect(lambda *a: picked.append(a))
        tile = c.tiles["piper:voice/en_GB-alba-medium"]
        assert tile.isEnabled()
        tile.click()
        assert w.isVisible() and not picked and not tile.isChecked()
        w.close()
    finally:
        p.close()


def test_download_gives_a_card_that_picks_the_voice(qapp, app_dir, monkeypatch):
    from tests.uicheck import assert_breathing_room
    p = _panel(qapp, app_dir, monkeypatch, addon=True)
    c = p.computer

    def fake_download(v, progress=None, cancelled=None):
        progress(50, 100)
        d = vc.voice_dir(v.key)
        d.mkdir(parents=True)
        for f in vc.FILES:
            (d / f).write_bytes(b"x")
        (d / vc.ABOUT).write_text(json.dumps({"name": v.name, "language": v.language}))
    monkeypatch.setattr(vc, "download", fake_download)
    picked, changed = [], []
    c.picked.connect(lambda i, on: picked.append((i, on)))
    c.voices_changed.connect(lambda: changed.append(1))
    try:
        p.resize(700, 600)
        c.open_list()
        w = c.window_
        assert process_events(qapp, lambda: len(w.rows) == 2)
        assert not w.needs.isVisibleTo(w)
        assert_breathing_room(w)
        w.search.setText("thors")
        assert [k for k, r in w.rows.items() if r.isVisibleTo(w)] == ["de_DE-thorsten-medium"]
        w.rows["de_DE-thorsten-medium"].b_get.click()
        assert process_events(qapp, lambda: changed)
        vid = "piper:voice/de_DE-thorsten-medium"
        assert list(c.tiles) == [vid] and c.tiles[vid] in p._computer_cards()
        assert c.tiles[vid].title == "Thorsten"
        assert w.rows["de_DE-thorsten-medium"].b_remove.isVisibleTo(w)
        w.langs.setCurrentIndex(w.langs.findData("downloaded"))
        w.search.setText("")
        assert [k for k, r in w.rows.items() if r.isVisibleTo(w)] == ["de_DE-thorsten-medium"]
        c.tiles[vid].click()
        assert picked == [(vid, True)]
        c.set_current(vid)
        c.remove("de_DE-thorsten-medium")    # the voice on: Windows' reads again
        assert picked[-1] == (vid, False) and c.tiles == {}
        w.close()
    finally:
        p.close()


@pytest.mark.parametrize("code, regions, want", [
    ("de-DE", False, "Deutsch"), ("en", False, "English"), ("en-GB", True, "British English"),
    ("nl-NL", True, "Nederlands (Nederland)"), ("pt-BR", True, "Português (Brasil)")])
def test_languages_are_named_in_their_own_words(qapp, code, regions, want):
    from soundboard.ui.voice.computervoices import language_label
    assert language_label(code, regions) == want
