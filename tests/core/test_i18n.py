"""Translations: lookup with English fallback, placeholders, plural forms, picking the
language, the pseudo-language and the extract script."""
import json

import pytest

from soundboard import i18n
from soundboard.i18n import _, ngettext


@pytest.fixture
def langs(tmp_path, monkeypatch):
    d = tmp_path / "lang"
    d.mkdir()
    (d / "de.json").write_text(json.dumps({
        "_meta": {"name": "Deutsch"},
        "Add sounds": "Sounds hinzufügen",
        "Added “{name}”": "„{name}“ hinzugefügt",
        "{n} sound": ["{n} Sound", "{n} Sounds"],
        "Untranslated": "",
    }, ensure_ascii=False), encoding="utf-8")
    (d / "ru.json").write_text(json.dumps({
        "_meta": {"name": "Русский"},
        "{n} sound": ["{n} звук", "{n} звука", "{n} звуков"],
    }, ensure_ascii=False), encoding="utf-8")
    (d / "pt-BR.json").write_text(json.dumps({"_meta": {"name": "Português (Brasil)"}}),
                                  encoding="utf-8")
    monkeypatch.setattr(i18n, "LANG_DIR", d)
    yield d
    i18n.set_language(i18n.ENGLISH)


def test_english_is_the_text_as_written():
    assert i18n.current() == "en"
    assert _("Add sounds") == "Add sounds"
    assert _("Added “{name}”", name="Boom") == "Added “Boom”"
    assert ngettext("{n} sound", "{n} sounds", 1) == "1 sound"
    assert ngettext("{n} sound", "{n} sounds", 3) == "3 sounds"


def test_a_catalog_translates_and_falls_back_to_english(langs):
    assert i18n.set_language("de") == "de"
    assert _("Add sounds") == "Sounds hinzufügen"
    assert _("Added “{name}”", name="Boom") == "„Boom“ hinzugefügt"
    assert _("Untranslated") == "Untranslated"       # empty: English
    assert _("Never seen") == "Never seen"
    assert ngettext("{n} sound", "{n} sounds", 1) == "1 Sound"
    assert ngettext("{n} sound", "{n} sounds", 5) == "5 Sounds"


def test_russian_plural_forms(langs):
    i18n.set_language("ru")
    got = {n: ngettext("{n} sound", "{n} sounds", n) for n in (1, 2, 5, 11, 21, 22, 112)}
    assert got == {1: "1 звук", 2: "2 звука", 5: "5 звуков", 11: "11 звуков",
                   21: "21 звук", 22: "22 звука", 112: "112 звуков"}


def test_a_broken_placeholder_in_a_translation_shows_it_unfilled(langs):
    (langs / "de.json").write_text(json.dumps({"Hi {name}": "Hallo {nme}"}), encoding="utf-8")
    i18n.set_language("de")
    assert _("Hi {name}", name="x") == "Hallo {nme}"


def test_unknown_or_unreadable_language_is_english(langs):
    (langs / "fr.json").write_text("{not json", encoding="utf-8")
    assert i18n.set_language("fr") == "en"
    assert i18n.set_language("zz") == "en"
    assert _("Add sounds") == "Add sounds"


def test_available_lists_each_catalog_by_its_own_name(langs):
    (langs / "xx.json").write_text("{}", encoding="utf-8")   # never offered
    assert i18n.available() == [("en", "English"), ("de", "Deutsch"),
                                ("pt-BR", "Português (Brasil)"), ("ru", "Русский")]


def test_own_names_come_from_the_head_of_each_shipped_catalog(monkeypatch):
    """The language list reads a few KB of each catalog, not all ~300 KB of 32 of them
    (that was 86 ms of opening Settings > Appearance), even with keys above _meta."""
    def whole(path):
        raise AssertionError(f"read all of {path.name} for its name")
    monkeypatch.setattr(i18n, "_read", whole)
    got = dict(i18n.available())
    assert len(got) > 10 and got["de"] == "Deutsch"
    assert all(name and name != code for code, name in got.items())


def test_own_name_found_below_other_keys_and_in_a_minified_file(langs):
    (langs / "de.json").write_text(
        '{\n  "Themes": "Themen",\n  "_meta": {\n    "name": "Deutsch"\n  }\n}', encoding="utf-8")
    (langs / "ru.json").write_text('{"_meta":{"name":"Русский"},"a":"b"}', encoding="utf-8")
    assert dict(i18n.available())["de"] == "Deutsch"
    assert dict(i18n.available())["ru"] == "Русский"


def test_available_reads_each_catalog_once(langs, monkeypatch):
    first = i18n.available()
    opened = []
    real = i18n._own_name
    monkeypatch.setattr(i18n, "_own_name", lambda f: opened.append(f) or real(f))
    assert i18n.available() == first and opened == []
    (langs / "fr.json").write_text(json.dumps({"_meta": {"name": "Français"}}),
                                   encoding="utf-8")
    assert ("fr", "Français") in i18n.available() and [f.stem for f in opened] == ["fr"]


def test_resolve_follows_windows_and_matches_regions(langs, monkeypatch):
    monkeypatch.setattr(i18n, "windows_language", lambda: "de-AT")
    assert i18n.resolve(i18n.WINDOWS) == "de"
    monkeypatch.setattr(i18n, "windows_language", lambda: "pt-PT")
    assert i18n.resolve("") == "pt-BR"
    monkeypatch.setattr(i18n, "windows_language", lambda: "ja-JP")
    assert i18n.resolve("") == "en"
    assert i18n.resolve("ru") == "ru" and i18n.resolve("en") == "en"
    assert i18n.resolve("xx") == "xx"


def test_pseudo_language_marks_and_lengthens_but_keeps_placeholders():
    i18n.set_language(i18n.PSEUDO)
    try:
        t = _("Settings")
        assert t.startswith("[") and t.endswith("~]") and len(t) >= len("Settings") * 1.3
        assert "Šéttîñĝš" in t and i18n.is_pseudo(t)
        t = _("Added “{name}” to <b>{cat}</b>", name="Boom", cat="Memes")
        assert "Boom" in t and "<b>Memes</b>" in t and i18n.is_pseudo(t)
        assert i18n.is_pseudo(ngettext("{n} sound", "{n} sounds", 2)) \
            and "2" in ngettext("{n} sound", "{n} sounds", 2)
        assert not i18n.is_pseudo("Settings")
    finally:
        i18n.set_language(i18n.ENGLISH)


def test_unwrapped_texts_finds_text_that_skipped_the_translator(qapp):
    from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget
    i18n.set_language(i18n.PSEUDO)
    try:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel(_("Wrapped")))
        lay.addWidget(QPushButton("Not wrapped"))
        lay.addWidget(QLabel("42 %"))   # no words: fine
        b = QPushButton(_("Ok"))
        b.setToolTip("Raw tip")
        lay.addWidget(b)
        found = i18n.unwrapped_texts(w)
        assert ("QPushButton", "Not wrapped") in found and ("QPushButton", "Raw tip") in found
        assert len(found) == 2
        w.deleteLater()
    finally:
        i18n.set_language(i18n.ENGLISH)


def test_extract_finds_texts_plurals_and_a_shadowed_translator(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "i18n_extract",
        Path(__file__).resolve().parent.parent.parent / "tools" / "checks" / "i18n_extract.py")
    ex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ex)
    src = tmp_path / "pkg"
    src.mkdir()
    (src / "a.py").write_text(
        "from soundboard.i18n import _, ngettext\n"
        "def f(n):\n"
        "    return _('Hello'), ngettext('{n} sound', '{n} sounds', n)\n"
        "def g():\n"
        "    path, _ = 1, 2\n"
        "    return _('Oops')\n"
        "def h(x):\n"
        "    return _(x)\n", encoding="utf-8")
    texts, plural, problems = ex.scan(src)
    assert set(texts) == {"Hello", "{n} sound", "Oops"} and plural["{n} sound"]
    assert any("g() assigns `_`" in p for p in problems)
    assert any("plain string" in p for p in problems)
    missing, unused = ex.compare(texts, {"_meta": {}, "Hello": "Hallo", "Gone": "Weg"})
    assert missing == ["Oops", "{n} sound"] and unused == ["Gone"]


def test_the_app_source_has_no_shadowed_translator():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "i18n_extract",
        Path(__file__).resolve().parent.parent.parent / "tools" / "checks" / "i18n_extract.py")
    ex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ex)
    _texts, _plural, problems = ex.scan()
    assert problems == []


def test_startup_reads_the_setting_or_the_env(langs, tmp_path, monkeypatch):
    monkeypatch.delenv("ONIONBOARD_LANG", raising=False)
    monkeypatch.setattr(i18n, "windows_language", lambda: "en-NZ")
    assert i18n.startup(tmp_path) == "en"                       # no settings yet
    (tmp_path / "config.json").write_text(json.dumps({"language": "de"}), encoding="utf-8")
    assert i18n.startup(tmp_path) == "de" and _("Add sounds") == "Sounds hinzufügen"
    (tmp_path / "config.json").write_text(json.dumps({"language": 5}), encoding="utf-8")
    assert i18n.startup(tmp_path) == "en"
    monkeypatch.setenv("ONIONBOARD_LANG", "xx")
    assert i18n.startup(tmp_path) == "xx"


def test_startup_logs_a_damaged_config_without_a_traceback(langs, tmp_path, monkeypatch,
                                                            caplog):
    # the settings load reports, sets aside and recovers a damaged config.json: the
    # language read before it mustn't add a traceback to the log for the same file
    monkeypatch.delenv("ONIONBOARD_LANG", raising=False)
    monkeypatch.setattr(i18n, "windows_language", lambda: "en-NZ")
    (tmp_path / "config.json").write_text('{"language": "de", "sounds": [', encoding="utf-8")
    with caplog.at_level("DEBUG", logger=i18n.log.name):
        assert i18n.startup(tmp_path) == "en"
    assert not [r for r in caplog.records if r.exc_info or r.levelno >= 30]
    # a byte-order mark (another editor's save) is still read
    (tmp_path / "config.json").write_text(json.dumps({"language": "de"}), encoding="utf-8-sig")
    assert i18n.startup(tmp_path) == "de"


def test_startup_stays_english_on_another_windows_until_the_picker(langs, tmp_path,
                                                                   monkeypatch):
    monkeypatch.delenv("ONIONBOARD_LANG", raising=False)
    monkeypatch.setattr(i18n, "windows_language", lambda: "de-DE")
    assert i18n.startup(tmp_path) == "en"
    monkeypatch.setattr(i18n, "FOLLOW_WINDOWS", True)
    assert i18n.startup(tmp_path) == "de"


def test_any_placeholder_name_works():
    assert _("{text} and {singular}", text="a", singular="b") == "a and b"
    assert ngettext("{n} {text}", "{n} {text}s", 2, text="cat", plural="x") == "2 cats"


def _import_time_translations(path) -> list[int]:
    """Lines of `path` where _() / ngettext() runs when the module is imported: calls
    outside any function or lambda body (module level, class bodies, default argument
    values and decorators all run at import)."""
    import ast
    found: list[int] = []

    def visit(node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in ("_", "ngettext"):
            found.append(node.lineno)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in node.decorator_list + node.args.defaults + node.args.kw_defaults:
                if n is not None:
                    visit(n)
            return   # the body runs later
        if isinstance(node, ast.Lambda):
            for n in node.args.defaults + node.args.kw_defaults:
                if n is not None:
                    visit(n)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(path.read_text(encoding="utf-8")))
    return found


@pytest.mark.windows   # imports the app in a child process
def test_modules_imported_before_the_language_is_picked_translate_on_use():
    """app.main imports some modules before i18n.startup(): text they translate at
    import time would stay English for good. Finds them (app.py's own imports and
    main's above the startup call, then everything those pull in) and checks none
    calls _() / ngettext() at import time."""
    import ast
    import os
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent.parent
    tree = ast.parse((root / "soundboard" / "core" / "app.py").read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    startup = next(n.lineno for n in ast.walk(main) if isinstance(n, ast.Call)
                   and isinstance(n.func, ast.Attribute) and n.func.attr == "startup")
    early = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    early += [n for n in ast.walk(main) if isinstance(n, (ast.Import, ast.ImportFrom))
              and n.lineno < startup]
    wanted = {"soundboard.core.app"}
    for n in early:
        if isinstance(n, ast.Import):
            wanted.update(a.name for a in n.names)
        elif n.module and n.module.split(".")[0] in ("engine", "soundboard"):
            wanted.add(n.module)
            wanted.update(f"{n.module}.{a.name}" for a in n.names)   # maybe submodules
    code = ("import importlib, sys\n"
            f"for m in {sorted(wanted)!r}:\n"
            "    try:\n"
            "        importlib.import_module(m)\n"
            "    except ImportError:\n"
            "        pass   # a name imported from a module, not a submodule\n"
            "print(' '.join(sorted(n for n, m in sys.modules.items()\n"
            "    if n.split('.')[0] in ('engine', 'soundboard')\n"
            "    and getattr(m, '__file__', None))))\n")
    env = dict(os.environ, PYTHONPATH=str(root), QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=root, env=env, timeout=120)
    assert out.returncode == 0, out.stderr
    mods = out.stdout.split()
    # it found them
    assert "soundboard.core.app" in mods and "soundboard.core.diagnostics.errors" in mods
    bad = {}
    for name in mods:
        path = root / Path(*name.split("."))
        path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
        if path.is_file() and (lines := _import_time_translations(path)):
            bad[name] = lines
    assert not bad, f"_() / ngettext() at import time, before i18n.startup(): {bad}"


def test_import_time_finder_sees_module_level_class_and_default_calls(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("from soundboard.i18n import _\n"
                 "A = _('a')\n"
                 "class C:\n"
                 "    b = _('b')\n"
                 "    def m(self, x=_('c')):\n"
                 "        return _('fine')\n"
                 "def f():\n"
                 "    return _('fine')\n"
                 "g = lambda: _('fine')\n", encoding="utf-8")
    assert _import_time_translations(f) == [2, 4, 5]


def test_plural_rules_pick_the_right_form():
    pl, ar, ja = i18n.PLURALS["pl"], i18n.PLURALS["ar"], i18n.PLURALS["ja"]
    assert [pl(n) for n in (1, 2, 5, 12, 22, 25)] == [0, 1, 2, 2, 1, 2]
    assert [ar(n) for n in (0, 1, 2, 3, 11, 100)] == [0, 1, 2, 3, 4, 5]
    assert {ja(n) for n in (0, 1, 2, 5, 100)} == {0}
    # every rule stays inside its language's number of forms
    assert set(i18n.FORMS) <= set(i18n.PLURALS)
    for code, rule in i18n.PLURALS.items():
        assert {rule(n) for n in range(250)} == set(range(i18n.forms(code))), code


def test_chinese_follows_the_region_not_just_the_language(langs, monkeypatch):
    for code in ("zh-CN", "zh-TW"):
        (langs / f"{code}.json").write_text(json.dumps({"_meta": {"name": code}}),
                                            encoding="utf-8")
    for name in ("zh-TW", "zh-HK", "zh-MO", "zh-Hant", "zh-Hant-HK", "zh-Hant-TW"):
        assert i18n.resolve(name) == "zh-TW", name
    for name in ("zh-CN", "zh-SG", "zh", "zh-Hans", "zh-Hans-SG"):
        assert i18n.resolve(name) == "zh-CN", name
    monkeypatch.setattr(i18n, "windows_language", lambda: "zh-HK")
    assert i18n.resolve(i18n.WINDOWS) == "zh-TW"
    (langs / "zh-TW.json").unlink()      # no Traditional catalog: English, not Simplified
    assert i18n.resolve("zh-HK") == "en"
    assert i18n.resolve("de-AT") == "de"


def test_arabic_is_right_to_left(langs):
    assert i18n.is_rtl("ar") and not i18n.is_rtl("de") and not i18n.is_rtl()
    (langs / "ar.json").write_text(json.dumps({"_meta": {"name": "العربية"}},
                                              ensure_ascii=False), encoding="utf-8")
    i18n.set_language("ar")
    assert i18n.is_rtl()


def extract_script():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "i18n_extract",
        Path(__file__).resolve().parent.parent.parent / "tools" / "checks" / "i18n_extract.py")
    ex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ex)
    return ex


def test_every_shipped_catalog_keeps_the_placeholders():
    """Each language in assets/lang: every translation it has keeps the English's
    {placeholders} and markup and has the right number of plural forms. A text not
    translated yet (newly wrapped: `i18n_extract.py --update` adds it empty) shows the
    English, so wrapping more text never waits on 19 translations. The same languages
    as Onion Watch, so the Triggers tab reads like the rest of the board."""
    import re
    ex = extract_script()
    texts, plural, _problems = ex.scan()
    cats = ex.catalogs()
    assert set(cats) == {"de", "es", "fr", "pt-BR", "ru", "zh-CN", "zh-TW", "ja", "ko",
                         "hi", "id", "vi", "th", "tr", "it", "pl", "uk", "nl", "ar",
                         "es-419", "pt-PT", "fil", "ms", "cs", "hu", "ro", "el", "bg",
                         "sv", "da", "nb", "fi"}
    ph = re.compile(r"\{[^{}]*\}|<[^<>]*>|&[a-z]+;")
    for code, (_path, cat) in cats.items():
        assert isinstance(cat["_meta"].get("name"), str), code
        for key, value in cat.items():
            if key.startswith("_") or key not in texts or not value:
                continue
            assert isinstance(value, list) == plural[key], (code, key)
            for v in value if isinstance(value, list) else [value]:
                if v:
                    assert set(ph.findall(v)) == set(ph.findall(key)), (code, key, v)
            if plural[key] and all(value):
                assert len(value) == i18n.forms(code), (code, key)


def test_no_text_the_app_shows_has_a_long_dash():
    """CLAUDE.md "Text the app shows": no long dashes (a colon or a comma instead). A
    range like "A–Z" keeps its short one."""
    texts, _plural, _problems = extract_script().scan()
    assert [t for t in texts if "—" in t] == []


@pytest.fixture
def qt_buttons(qapp, monkeypatch):
    """Puts Qt's standard buttons in a language, as at start-up, and takes them out after."""
    monkeypatch.setattr(i18n, "_translator", None)

    def take_out():
        if i18n._translator is not None:
            qapp.removeTranslator(i18n._translator)
            i18n._translator = None

    def put_in(code):
        take_out()
        i18n.set_language(code)
        return i18n.translate_qt_buttons(qapp)

    yield put_in
    take_out()
    i18n.set_language(i18n.ENGLISH)


@pytest.mark.parametrize("code", ["de", "ar", "ja", "ru"])
def test_qt_standard_buttons_in_real_languages(qt_buttons, code):
    from PySide6.QtWidgets import QDialogButtonBox as Box
    assert qt_buttons(code)
    names = {"OK": Box.Ok, "Cancel": Box.Cancel, "Close": Box.Close, "Yes": Box.Yes,
             "No": Box.No, "Save": Box.Save, "Open": Box.Open, "Apply": Box.Apply}
    box = Box()
    shown = {word: box.addButton(which).text() for word, which in names.items()}
    assert shown == {word: i18n._(word) for word in names}
    assert shown["Cancel"] != "Cancel"


def test_dropping_connections_never_waits_for_the_translator(qt_buttons, qapp):
    """Qt's network thread translates its error texts. With a translator written in Python
    it waited there for Python's lock, held by the UI thread, which was waiting for that
    thread in clearConnectionCache(): the window froze for 5 s per manager."""
    import socket
    import threading
    import time

    from PySide6.QtCore import QUrl
    from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest
    assert qt_buttons("de")
    srv = socket.create_server(("127.0.0.1", 0), backlog=256)

    def refuse():
        while True:
            try:
                conn, _addr = srv.accept()
            except OSError:
                return   # the test is over
            try:
                with conn:
                    conn.recv(4096)
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass

    threading.Thread(target=refuse, daemon=True).start()
    nam = QNetworkAccessManager()
    nam.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.HttpProxy, "127.0.0.1",
                               srv.getsockname()[1]))
    try:
        for turn in range(12):
            replies = [nam.get(QNetworkRequest(QUrl(f"https://h{i}.example.com/")))
                       for i in range(20)]
            end = time.perf_counter() + 0.002 * turn   # the refusals land at another moment
            while time.perf_counter() < end:
                qapp.processEvents()
            start = time.perf_counter()
            nam.clearConnectionCache()
            took = time.perf_counter() - start
            for reply in replies:
                reply.abort()
                reply.deleteLater()
            assert took < 4, f"stuck for {took:.1f} s on turn {turn}"
    finally:
        srv.close()
        nam.deleteLater()


def test_qt_standard_buttons_follow_the_language(qt_buttons, langs):
    from PySide6.QtWidgets import QDialogButtonBox
    assert qt_buttons(i18n.PSEUDO)
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    assert all(i18n.is_pseudo(b.text()) for b in box.buttons())
    # nothing else Qt translates is touched: a PNG still loads from memory
    # (an empty answer from the translator made every one fail)
    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QImage
    img = QImage(20, 10, QImage.Format_RGB32)
    img.fill(0xff3366)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QBuffer.WriteOnly)
    assert img.save(buf, "PNG")
    assert QImage.fromData(bytes(data)).size() == img.size()
    assert not qt_buttons(i18n.ENGLISH)   # English: Qt's own words
    box = QDialogButtonBox(QDialogButtonBox.Cancel)
    assert box.buttons()[0].text() == "Cancel"


def test_more_plural_rules_and_regions(langs, monkeypatch):
    cs, ro, fil = i18n.PLURALS["cs"], i18n.PLURALS["ro"], i18n.PLURALS["fil"]
    assert [cs(n) for n in (1, 2, 4, 5, 0)] == [0, 1, 1, 2, 2]
    assert [ro(n) for n in (1, 0, 2, 19, 20, 101, 120)] == [0, 1, 1, 1, 2, 1, 2]
    assert [fil(n) for n in (1, 2, 3, 4, 5, 6, 10, 14)] == [0, 0, 0, 1, 0, 1, 0, 1]
    for code in ("es-419", "pt-PT", "nb"):
        (langs / f"{code}.json").write_text(json.dumps({"_meta": {"name": code}}),
                                            encoding="utf-8")
    (langs / "es.json").write_text(json.dumps({"_meta": {"name": "es"}}), encoding="utf-8")
    assert i18n.resolve("es-ES") == "es" and i18n.resolve("es") == "es"
    for name in ("es-MX", "es-AR", "es-CO", "es-US", "es-419"):
        assert i18n.resolve(name) == "es-419", name
    assert i18n.resolve("pt-BR") == "pt-BR" and i18n.resolve("pt") == "pt-BR"
    assert i18n.resolve("pt-PT") == "pt-PT" and i18n.resolve("pt-AO") == "pt-PT"
    assert i18n.resolve("nn-NO") == "nb" and i18n.resolve("nb-NO") == "nb"
    (langs / "es-419.json").unlink()      # no Latin American catalog: Spain's, not English
    assert i18n.resolve("es-MX") == "es"


def test_in_language_speaks_another_language_for_one_call(langs):
    assert i18n.in_language("de", lambda: _("Add sounds")) == "Sounds hinzufügen"
    assert i18n.current() == "en" and _("Add sounds") == "Add sounds"   # back as it was
    i18n.set_language("ru")
    assert i18n.in_language("de", lambda: _("Add sounds")) == "Sounds hinzufügen"
    assert i18n.current() == "ru"


def test_offer_is_windows_language_when_shipped_and_not_showing(langs, monkeypatch):
    monkeypatch.setattr(i18n, "windows_language", lambda: "de-AT")
    assert i18n.offer() == "de" and i18n.name_of("de") == "Deutsch"
    i18n.set_language("de")
    assert i18n.offer() is None                          # already showing it
    i18n.set_language("en")
    monkeypatch.setattr(i18n, "windows_language", lambda: "en-NZ")
    assert i18n.offer() is None
    monkeypatch.setattr(i18n, "windows_language", lambda: "sw-KE")   # not shipped
    assert i18n.offer() is None


def test_the_picked_language_is_saved_where_startup_reads_it(langs, app_dir, monkeypatch):
    from soundboard.sounds.library import Config
    monkeypatch.delenv("ONIONBOARD_LANG", raising=False)
    Config(language="de").save()
    assert i18n.startup(app_dir) == "de"
    assert Config.load().language == "de"


def test_the_shipped_names_are_known_without_opening_a_file(monkeypatch):
    """Opening every catalog for the language list held the window for 6-20 s on a slow
    disk: their names are in the code, and match the catalogs."""
    files = i18n._files()
    assert {f.stem: i18n._own_name(f) for f in files} == i18n._SHIPPED
    monkeypatch.setattr(i18n, "_own_name", lambda f: 1 / 0)
    monkeypatch.setattr(i18n, "_names", {})
    assert len(i18n.available()) == len(files) + 1


def test_the_shipped_folder_is_listed_once_per_run(monkeypatch):
    """Listing the lang folder held the window 10-30 s on PCs with a busy virus scanner
    or a slow drive: the shipped catalogs never change while the app runs, so the
    language list, the picker and every language switch share one listing."""
    monkeypatch.setattr(i18n, "_shipped_files", None, raising=False)
    listed = []
    real = type(i18n.LANG_DIR).glob
    monkeypatch.setattr(type(i18n.LANG_DIR), "glob",
                        lambda self, pat: listed.append(self) or real(self, pat))
    first = i18n.codes()
    assert i18n.codes() == first and len(first) > 10
    assert dict(i18n.available())["de"] == "Deutsch"
    assert i18n.resolve("de-AT") == "de"
    assert listed.count(i18n.LANG_DIR) == 1


def test_a_failed_listing_is_tried_again(monkeypatch):
    monkeypatch.setattr(i18n, "_shipped_files", None, raising=False)
    real = type(i18n.LANG_DIR).glob
    fail = [True]

    def glob(self, pat):
        if fail[0]:
            raise OSError("busy")
        return real(self, pat)
    monkeypatch.setattr(type(i18n.LANG_DIR), "glob", glob)
    assert i18n.codes() == [i18n.ENGLISH]
    fail[0] = False
    assert "de" in i18n.codes()
