"""Computer voices to download (speech/voices/voicecatalog.py,
features/voice/speech/computervoices.py) and the licence filter that picks them
(tools/buildtools/make_piper_voices.py)."""
import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

from soundboard.addons import modules
from soundboard.core.upkeep import updates
from soundboard.speech.voices import customvoices, voicecatalog as vc
from tests.conftest import process_events

ROOT = Path(__file__).resolve().parents[2]


def _builder():
    spec = importlib.util.spec_from_file_location(
        "make_piper_voices", ROOT / "tools" / "buildtools" / "make_piper_voices.py")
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
        own = vc.KOKORO_OWN if url.startswith(vc.KOKORO_OWN) else vc.OWN
        assert url.startswith(own) and trusted == (own,)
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
    from soundboard.speech.ai.aivoice import AiVoiceController
    from soundboard.features.voice.speech import computervoices as cv
    from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
    from engine.dsp.voicefx import VoiceChain
    monkeypatch.setattr(cv, "can_read", lambda m, engine="piper": addon and m is not None)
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


def test_retry_never_grows_the_voice_list_to_fit_both_states(qapp, app_dir, monkeypatch):
    from soundboard.features.voice.speech.computervoices import CatalogWindow
    from soundboard.ui.kit.layout import fit
    from PySide6.QtCore import QRect
    monkeypatch.setattr(fit, "room", lambda w: QRect(0, 0, 1200, 1000))
    p = _panel(qapp, app_dir, monkeypatch, addon=False)
    w = CatalogWindow(p.computer)
    try:
        w.fill()
        w.show_loading(False, "Try again")
        w.show()
        for _ in range(6):
            qapp.processEvents()
        w.resize(w.width(), fit.needed_height(w, w.width()))
        height = w.height()
        w.show_loading(True)
        for _ in range(6):
            qapp.processEvents()
        assert w.loading.isVisible() and w.b_retry.isHidden()
        assert w.height() <= height
    finally:
        w.close()
        p.close()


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
    from soundboard.features.voice.speech.computervoices import language_label
    assert language_label(code, regions) == want


# ---------------------------------------------------------------- Kokoro
MODEL = _zip({"kokoro.onnx": b"onnx", "vocab.json": b"{}", "LICENSE.txt": b"Apache",
              "../evil.txt": b"no"})
VOICE = b"\0" * (256 * 4 * 2)


def _kokoro(key="kokoro-af_heart", data=VOICE, model=MODEL, **over):
    over.setdefault("espeak", "en-us")
    e = _entry(key=key, data=data, language="en-US", name="Heart", licence="Apache 2.0",
               **over)
    e["file"] = e.pop("zip")
    return {"model": {"size": len(model), "sha256": hashlib.sha256(model).hexdigest()},
            "voices": [e]}


def test_kokoro_list_needs_its_model_and_a_sound_voice():
    (v,) = vc.parse(_kokoro(), "kokoro")
    assert v.engine == "kokoro" and v.espeak == "en-us" and v.own == vc.KOKORO_OWN
    assert v.model_size == len(MODEL) and v.id == "piper:voice/kokoro-af_heart"
    assert vc.parse({**_kokoro(), "model": {"size": 1, "sha256": "x"}}, "kokoro") == []
    assert vc.parse(_kokoro(espeak="en us; rm"), "kokoro") == []
    assert vc.parse(_kokoro(key="af_heart"), "kokoro") == []     # not a Kokoro key
    assert vc.parse({"voices": [_entry(key="kokoro-x")]}) == []   # a Piper one can't be


def test_first_kokoro_voice_brings_the_model_and_the_last_takes_it(app_dir, monkeypatch):
    (a,) = vc.parse(_kokoro(), "kokoro")
    (b,) = vc.parse(_kokoro(key="kokoro-bf_emma"), "kokoro")
    seen = _serve(monkeypatch, {vc.KOKORO_MODEL: MODEL, f"{a.asset}.bin": VOICE,
                                f"{b.asset}.bin": VOICE})
    assert vc.download_size(a) == len(VOICE) + len(MODEL)
    done = []
    path = vc.download(a, lambda d, t: done.append((d, t)))
    assert path == vc.voice_dir(a.key) / "voice.bin" and vc.model_ready()
    assert sorted(p.name for p in vc.model_dir().iterdir()) == sorted(vc.MODEL_FILES)
    assert not (app_dir / "computer-voices" / "evil.txt").exists()
    assert json.loads((path.parent / vc.ABOUT).read_text(encoding="utf-8"))["espeak"] == "en-us"
    assert vc.download_size(b) == len(VOICE)
    vc.download(b)
    assert [u.rsplit("/", 1)[1] for u in seen] == [vc.KOKORO_MODEL, f"{a.asset}.bin",
                                                   f"{b.asset}.bin"]   # the model once
    got = vc.installed()
    assert set(got) == {a.id, b.id} and got[a.id][0] == path and got[a.id][1] == "en-US"
    vc.remove(a.key)
    assert vc.model_ready() and vc.is_downloaded(b.key)
    vc.remove(b.key)
    assert not vc.model_dir().exists() and vc.installed() == {}


def test_a_kokoro_voice_that_isnt_one_is_refused(app_dir, monkeypatch):
    (v,) = vc.parse(_kokoro(data=b"odd size"), "kokoro")
    _serve(monkeypatch, {vc.KOKORO_MODEL: MODEL, f"{v.asset}.bin": b"odd size"})
    with pytest.raises(updates.UpdateError):
        vc.download(v)
    assert not vc.is_downloaded(v.key) and vc.installed() == {}


def test_both_lists_come_and_kokoro_missing_keeps_piper(app_dir, monkeypatch):
    piper_cat = json.dumps({"voices": [_entry()]}).encode()
    kokoro_cat = json.dumps(_kokoro()).encode()

    def release(own, data):
        return {"id": 1, "assets": [{
            "name": "catalog.json", "browser_download_url": own + "catalog.json",
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}]}
    answers = {vc.API: release(vc.OWN, piper_cat),
               vc.KOKORO_API: release(vc.KOKORO_OWN, kokoro_cat)}
    monkeypatch.setattr(updates, "_get", lambda url, *a, **k: answers[url])

    def fetch(url, sha, dest, *a, **k):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(kokoro_cat if url.startswith(vc.KOKORO_OWN) else piper_cat)
        return dest
    monkeypatch.setattr(updates, "fetch", fetch)
    assert [v.key for v in vc.fetch_catalog()] == ["en_GB-alba-medium", "kokoro-af_heart"]

    def no_kokoro(url, *a, **k):
        if url == vc.KOKORO_API:
            raise OSError("offline")
        return answers[url]
    monkeypatch.setattr(updates, "_get", no_kokoro)
    # the Kokoro list as last fetched still shows
    assert [v.key for v in vc.fetch_catalog()] == ["en_GB-alba-medium", "kokoro-af_heart"]
    assert [v.engine for v in vc.offline_catalog()] == ["piper", "kokoro"]


def _reader():
    spec = importlib.util.spec_from_file_location(
        "ai_reader_k", ROOT / "addons" / "ai-voices" / "reader.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_kokoro_sounds_are_kokoros_and_come_in_short_runs():
    r = _reader()
    # espeak's two-letter sounds as Kokoro's one-letter ones; a word's language flags gone
    assert r.kokoro_sounds([("h\u0259l\u02c8o\u028a", ".", True)], "en-us") == ["h\u0259l\u02c8O."]
    assert r.kokoro_sounds([("(en)ha\u026a(es)", "", True)], "es") == ["hI"]
    assert r.kokoro_sounds([("pe\u027eo", ",", False)], "es") == ["pe\u027eo,"]  # r kept
    many = [("a" * 150, ",", False)] * 6
    runs = r.kokoro_sounds(many, "it")
    assert len(runs) > 1 and all(len(x) <= r.KOKORO_MAX for x in runs)
    assert "".join(runs).count("a") == 900
    long = r.kokoro_sounds([(" ".join(["abc"] * 300), ".", True)], "it")
    assert all(len(x) <= r.KOKORO_MAX for x in long) and sum(x.count("abc") for x in long) == 300


def test_the_reader_takes_a_bin_for_a_kokoro_voice(tmp_path, monkeypatch):
    r = _reader()
    said = []
    reader = r.Reader.__new__(r.Reader)
    reader._kokoro = None
    with monkeypatch.context() as m:
        m.setattr(r.Reader, "say_kokoro",
                  lambda self, text, voice, out, speed: said.append((text, voice.name)))
        reader.say("hi", str(tmp_path / "voice.bin"), str(tmp_path / "o.wav"))
    assert said == [("hi", "voice.bin")]
    # the real one: no model beside it, a clear error
    (tmp_path / "v").mkdir()
    (tmp_path / "v" / "voice.bin").write_bytes(VOICE)
    with pytest.raises(FileNotFoundError, match="Kokoro model"):
        reader.say("hi", str(tmp_path / "v" / "voice.bin"), str(tmp_path / "o.wav"))


def test_an_add_on_from_before_kokoro_says_to_update(qapp, app_dir, monkeypatch):
    from soundboard.features.voice.speech import computervoices as cv
    p = _panel(qapp, app_dir, monkeypatch, addon=True)
    monkeypatch.setattr(cv, "can_read", lambda m, engine="piper": engine == "piper")
    (k,) = vc.parse(_kokoro(), "kokoro")
    try:
        c = p.computer
        monkeypatch.setattr(vc, "fetch_catalog", lambda cancelled=None: [*vc.parse(
            {"voices": [_entry()]}), k])
        c.open_list()
        w = c.window_
        assert process_events(qapp, lambda: len(w.rows) == 2)
        assert w.rows["en_GB-alba-medium"].b_get.isEnabled()
        row = w.rows[k.key]
        assert not row.b_get.isEnabled() and "newest" in row.b_get.toolTip()
        assert "Kokoro" in row.about.text() and "Kokoro" in w.needs_words.text()
        assert w.needs.isVisibleTo(w) and w.b_addon.text() == "Update AI voices"
        w.search.setText("kokoro")
        assert [x for x, r in w.rows.items() if r.isVisibleTo(w)] == [k.key]
        # its button really starts the update (the ⋯ menu's Update is a QAction)
        started = []
        monkeypatch.setattr(p, "_install", lambda update=False: started.append(update))
        w.b_addon.click()
        assert started == [True] and w.b_addon.isHidden()
        w.close()
    finally:
        p.close()
