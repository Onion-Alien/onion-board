"""The app in other languages: `_("English text")` gives the text in the language
picked (Settings → Appearance → Language), or the English as written when there's
no translation for it.

Catalogs are JSON files, one per language, in `assets/lang/<code>.json` (shipped as
`lang/` beside the app): English text → translation. A text with a number in it
(`ngettext`) maps to a list of forms, in the order the language's plural rule
(PLURALS) numbers them. `_meta` holds the language's own name. See
docs/TRANSLATING.md; `tools/checks/i18n_extract.py` lists what's missing or unused.

`{name}` placeholders are filled from keyword arguments after the lookup, so a
translation can move them around: `_("Added “{name}”", name=m.name)`.

The pseudo-language `xx` turns every wrapped text into `[Šéttîñĝš~~~]`: about 40 %
longer (German and Russian run long) with accents, so text that isn't wrapped yet
stands out in a screenshot and labels too narrow for a translation get cut off
visibly. Tests and the screenshot sweeps use it; it isn't offered in the app.

Never wrap: log messages, settings keys, the control API's JSON, file names.
"""
from __future__ import annotations

import json
import locale
import logging
import re
import struct
import sys
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from soundboard.core.assets import asset_root

log = logging.getLogger(__name__)

# _MEIPASS: set by PyInstaller in the frozen app
LANG_DIR = asset_root() / "lang"
ENGLISH = "en"
PSEUDO = "xx"
WINDOWS = ""     # Config.language: follow Windows' display language
# The board doesn't switch to Windows' language by itself yet (that's for 2.0): until a
# language is picked (Settings → Appearance → Language, saved as config.json's
# `language`) it stays in English. ONIONBOARD_LANG overrides both.
FOLLOW_WINDOWS = False

# plural rules: n -> index into a catalog entry's list of forms (FORMS: how many)
def _one_other(n):
    return 0 if n == 1 else 1


def _slavic(n):            # ru, uk: one (1, 21, 31…), few (2-4, 22-24…), many (the rest)
    return 0 if n % 10 == 1 and n % 100 != 11 \
        else 1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2


PLURALS = {
    "en": _one_other, "de": _one_other, "es": _one_other, "it": _one_other,
    "nl": _one_other, "tr": _one_other, "es-419": _one_other, "pt-PT": _one_other,
    "el": _one_other, "sv": _one_other, "da": _one_other, "nb": _one_other,
    "fi": _one_other, "bg": _one_other, "hu": _one_other,
    "pt-BR": lambda n: 0 if n in (0, 1) else 1,
    "fr": lambda n: 0 if n in (0, 1) else 1,
    "hi": lambda n: 0 if n in (0, 1) else 1,
    "ru": _slavic, "uk": _slavic,
    # one (1), few (2-4, 22-24…, not 12-14), many (the rest)
    "pl": lambda n: 0 if n == 1
    else 1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2,
    # one (1), few (2-4), other
    "cs": lambda n: 0 if n == 1 else 1 if 2 <= n <= 4 else 2,
    # one (1), few (0, 2-19, 101-119…), other (20-100, 120…)
    "ro": lambda n: 0 if n == 1 else 1 if n == 0 or 1 <= n % 100 <= 19 else 2,
    # one (1, 2, 3, and anything not ending in 4, 6 or 9), other
    "fil": lambda n: 0 if n in (1, 2, 3) or n % 10 not in (4, 6, 9) else 1,
    # one form for every number
    "zh-CN": lambda n: 0, "zh-TW": lambda n: 0, "ja": lambda n: 0, "ko": lambda n: 0,
    "id": lambda n: 0, "vi": lambda n: 0, "th": lambda n: 0, "ms": lambda n: 0,
    # zero, one, two, few (3-10, 103-110…), many (11-99, 111-199…), other
    "ar": lambda n: 0 if n == 0 else 1 if n == 1 else 2 if n == 2
    else 3 if 3 <= n % 100 <= 10 else 4 if 11 <= n % 100 <= 99 else 5,
}
FORMS = {"ru": 3, "uk": 3, "pl": 3, "cs": 3, "ro": 3, "ar": 6,
         **dict.fromkeys(("zh-CN", "zh-TW", "ja", "ko", "id", "vi", "th", "ms"), 1)}


def forms(code: str) -> int:
    """How many plural forms a catalog entry has in language `code`."""
    return FORMS.get(code, 2)


RTL = {"ar"}               # written right to left: the layout is mirrored
# the font for each script, by language: Windows finds one by itself, but on a Japanese
# PC it would draw Chinese with Japanese shapes (and the other way round)
FONTS = {"zh-CN": "Microsoft YaHei UI", "zh-TW": "Microsoft JhengHei UI",
         "ja": "Yu Gothic UI", "ko": "Malgun Gothic", "th": "Leelawadee UI",
         "hi": "Nirmala UI"}

_lang = ENGLISH
_catalog: dict[str, str | list[str]] = {}
_here = threading.local()   # .english: this thread's _() / ngettext() stay English (english())


# ------------------------------------------------------------------ looking up
def _(text: str, /, **kw) -> str:
    """`text` in the current language, its `{placeholders}` filled from `kw`."""
    if getattr(_here, "english", False):
        out = text
    elif _lang == PSEUDO:
        out = pseudo(text)
    else:
        t = _catalog.get(text)
        out = t if isinstance(t, str) and t else text
    return _fill(out, kw) if kw else out


def ngettext(singular: str, plural: str, n: int, /, **kw) -> str:
    """The form for `n` ("1 sound" / "{n} sounds"); `{n}` is filled in too."""
    kw.setdefault("n", n)
    if getattr(_here, "english", False):
        return _fill(singular if n == 1 else plural, kw)
    if _lang == PSEUDO:
        return _fill(pseudo(singular if n == 1 else plural), kw)
    forms = _catalog.get(singular)
    if isinstance(forms, list) and forms and all(isinstance(f, str) and f for f in forms):
        rule = PLURALS.get(_lang, PLURALS[ENGLISH])
        out = forms[min(rule(n), len(forms) - 1)]
    else:
        out = singular if n == 1 else plural
    return _fill(out, kw)


def _fill(text: str, kw: dict) -> str:
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError):   # a translation with a broken placeholder
        log.warning("bad placeholder in translation %r", text)
        return text


@contextmanager
def english():
    """Inside it, _() and ngettext() give the English on this thread only: for text
    that must stay untranslated (the control API's JSON) made by code the UI uses
    too."""
    was = getattr(_here, "english", False)
    _here.english = True
    try:
        yield
    finally:
        _here.english = was


class Said(str):
    """A text in the current language that remembers its English (`.english`)."""
    english = ""


def keep_english(make) -> Said:
    """`make()` (a lambda around `_()`) in the current language, its English kept as
    `.english` for the control API: `keep_english(lambda: _("{n} is on", n=n))`."""
    out = Said(make())
    with english():
        out.english = make()
    return out


# ------------------------------------------------------------------ languages
def current() -> str:
    return _lang


_shipped_files: list[Path] | None = None   # the app's own lang folder, listed once


def _files() -> list[Path]:
    """The catalogs in LANG_DIR. The shipped folder never changes while the app runs and
    listing it held the window 10-30 s on PCs with a busy virus scanner or a slow
    drive: it's listed once per run (a failed listing is tried again next time)."""
    global _shipped_files
    shipped = LANG_DIR == _SHIPPED_DIR
    if shipped and _shipped_files is not None:
        return list(_shipped_files)
    try:
        files = [f for f in sorted(LANG_DIR.glob("*.json")) if f.stem not in (ENGLISH, PSEUDO)]
    except OSError:
        return []
    if shipped:
        _shipped_files = files
    return list(files)


def codes() -> list[str]:
    """The code of every catalog shipped, English first (no catalog is read)."""
    return [ENGLISH, *(f.stem for f in _files())]


_META_NAME = re.compile(r'"_meta"\s*:\s*\{\s*"name"\s*:\s*("(?:[^"\\]|\\.)*")')
META_HEAD = 4096   # _meta sits near the top, not always first (new keys can land above it)


def _own_name(f: Path) -> str:
    """Catalog `f`'s `_meta.name`, from its first lines when it's near the top (a whole
    catalog is ~300 KB: reading all of them took 0.1 s), else from the whole file."""
    try:
        with f.open(encoding="utf-8") as fh:
            m = _META_NAME.search(fh.read(META_HEAD))
        if m:
            return json.loads(m.group(1)) or f.stem
    except (OSError, ValueError):
        pass
    meta = _read(f).get("_meta", {})
    return meta.get("name", f.stem) if isinstance(meta, dict) else f.stem


_SHIPPED_DIR = LANG_DIR
# The shipped catalogs' `_meta.name` (a test compares them): opening 32 files to fill the
# language list held the window for 6-20 s on slow disks with a busy virus scanner.
_SHIPPED = {
    "ar": "العربية", "bg": "Български", "cs": "Čeština", "da": "Dansk", "de": "Deutsch",
    "el": "Ελληνικά", "es-419": "Español (Latinoamérica)", "es": "Español (España)",
    "fi": "Suomi", "fil": "Filipino", "fr": "Français", "hi": "हिन्दी", "hu": "Magyar",
    "id": "Bahasa Indonesia", "it": "Italiano", "ja": "日本語", "ko": "한국어",
    "ms": "Bahasa Melayu", "nb": "Norsk", "nl": "Nederlands", "pl": "Polski",
    "pt-BR": "Português (Brasil)", "pt-PT": "Português (Portugal)", "ro": "Română",
    "ru": "Русский", "sv": "Svenska", "th": "ไทย", "tr": "Türkçe", "uk": "Українська",
    "vi": "Tiếng Việt", "zh-CN": "简体中文", "zh-TW": "繁體中文",
}
_names: dict[Path, str] = {}   # any other catalog -> its own name: read once per run


def available() -> list[tuple[str, str]]:
    """(code, the language's own name) for every catalog shipped, English first.
    The shipped ones' names are known (_SHIPPED); any other is read, once."""
    out = [(ENGLISH, "English")]
    shipped = _SHIPPED if LANG_DIR == _SHIPPED_DIR else {}
    for f in _files():
        name = shipped.get(f.stem) or _names.get(f)
        if not name:
            name = _names[f] = _own_name(f)
        out.append((f.stem, name))
    return out


def windows_language() -> str:
    """Windows' display language as a catalog code ("de", "pt-BR"), best effort."""
    name = ""
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, 85):
                name = buf.value
        except Exception:  # noqa: BLE001
            name = ""
    if not name:
        name = (locale.getlocale()[0] or "")
    return name.replace("_", "-")


def resolve(setting: str) -> str:
    """The catalog to use for Config.language (`WINDOWS`: Windows' own, if shipped)."""
    codes_ = codes()
    want = setting if setting and setting != WINDOWS else windows_language()
    if want == PSEUDO:
        return PSEUDO
    if want in codes_:
        return want
    chinese = _chinese(want)
    if chinese:
        return chinese if chinese in codes_ else ENGLISH
    regional = _regional(want)
    if regional in codes_:
        return regional
    base = want.split("-")[0].lower()
    for c in codes_:                       # "de-AT" -> "de", "pt-PT" -> "pt-BR"
        if c.split("-")[0].lower() == base:
            return c
    return ENGLISH


def _chinese(name: str) -> str | None:
    """Windows names Chinese by region or script: Hong Kong, Macau and Traditional
    script read zh-TW, the rest zh-CN (a plain "zh" match would send Hong Kong to
    Simplified). None for other languages."""
    parts = [p.lower() for p in name.split("-")]
    if parts[0] != "zh":
        return None
    if "hant" in parts or {"hk", "mo", "tw"} & set(parts[1:]):
        return "zh-TW"
    return "zh-CN"


def _regional(name: str) -> str | None:
    """The catalog for a region a plain base-language match would get wrong: Spain's
    Spanish (es) or Latin America's (es-419, every other es-XX); Brazil's Portuguese
    (pt-BR, also a plain "pt") or Portugal's (pt-PT, the other pt-XX); Norwegian
    (nb, nn, no) is nb. None: no rule."""
    parts = [p.lower() for p in name.split("-")]
    lang, region = parts[0], parts[-1] if len(parts) > 1 else ""
    if lang == "es" and region:
        return "es" if region == "es" else "es-419"
    if lang == "pt":
        return "pt-BR" if region in ("", "br") else "pt-PT"
    if lang in ("nb", "nn", "no"):
        return "nb"
    return None


def is_rtl(code: str | None = None) -> bool:
    """Language `code` (default: the current one) is written right to left."""
    return (_lang if code is None else code) in RTL


def use_fonts(families) -> None:
    """After the QApplication is made: the theme fonts `families` (Segoe UI, Consolas…)
    fall back to the current language's own font for letters they haven't got."""
    own = FONTS.get(_lang)
    if not own:
        return
    from PySide6.QtGui import QFont
    for fam in families:
        if fam and own not in QFont.substitutes(fam):
            QFont.insertSubstitution(fam, own)


def set_language(code: str) -> str:
    """Switch to catalog `code` (unknown or unreadable: English). Returns the code used.
    Text already on screen stays as it was: the app asks for a restart."""
    global _lang, _catalog
    if code in (ENGLISH, PSEUDO, "", None):
        _lang, _catalog = code or ENGLISH, {}
        return _lang
    data = _read(LANG_DIR / f"{code}.json")
    if not data:
        _lang, _catalog = ENGLISH, {}
        return ENGLISH
    _lang = code
    _catalog = {k: v for k, v in data.items() if not k.startswith("_")}
    if code in RTL:
        _catalog = {k: v if k in SAVED_NAMES else
                    [_names_apart(_reads_rtl(f)) for f in v] if isinstance(v, list)
                    else _names_apart(_reads_rtl(v))
                    for k, v in _catalog.items()}
    return code


# texts that fill in the name of a new sound, preset or voice: it's saved, so no mark in it
SAVED_NAMES = {"{name} (copy)", "{label} (copy)", "{name} copy", "{name} (modified)",
               "{name} (modified {n})", "{name} (splices)", "{name} (splice {n})",
               "{name} (clip voice)", "{voice}, changed", "My {voice}"}
RLM = "\u200f"             # an invisible letter that reads right to left
_BLOCK = re.compile(r"(\n|</?(?:p|ul|ol|li|div|h\d|table|tr|td)\b[^>]*>)")
_FIRST = re.compile(r"<[^<>]*>|&\w+;|(\{|[^\W\d_])")   # past markup: a letter or {name}


def _reads_rtl(text: str) -> str:
    """Qt reads a line the way its first letter goes, so an Arabic sentence starting with
    "Onion Watch" or somebody's {name} read left to right, its full stop at the wrong end.
    An RLM before that letter keeps the line right to left; the name itself still reads its
    own way. Lines with no Arabic in them stay as they are."""
    if not isinstance(text, str):
        return text
    lines = _BLOCK.split(text)
    for i, line in enumerate(lines):
        at = next((m.start() for m in _FIRST.finditer(line) if m.group(1)), -1)
        if at >= 0 and unicodedata.bidirectional(line[at]) not in ("R", "AL") \
                and any(unicodedata.bidirectional(c) in ("R", "AL") for c in line[at:]):
            lines[i] = line[:at] + RLM + line[at:]
    return "".join(lines)


# the placeholders filled in with a name: somebody's own (a sound, a voice, a folder), a
# device's or a program's. Not numbers, file patterns, addresses or errors: some of those
# are read by code
NAMES = frozenset((
    "app", "backup", "cat", "categories", "category", "channel", "dev", "device", "devices",
    "exe", "file", "file_name", "folder", "group", "headset", "label", "link", "lost", "mic",
    "monitor", "name", "names", "new", "other", "path", "program", "programs", "progs", "q",
    "query", "shown", "sound", "sounds_dir", "title", "user", "vm", "voice", "voices"))
FSI, PDI = "\u2068", "\u2069"   # invisible: what's between them is read its own way
_NAME = re.compile(rf"(<[^<>]*>)|\{{(?:{'|'.join(sorted(NAMES))})\}}")   # (or a whole tag)


def _names_apart(text: str) -> str:
    """A name filled into a right-to-left sentence is still read its own way: "Boo (loud)!"
    was "!Boo (loud)". (ui/kit/plaintext.isolated's marks, around the placeholder. None
    inside a tag: a colour or a link there is read by code.)"""
    if not isinstance(text, str):
        return text
    return _NAME.sub(lambda m: m[0] if m[1] else f"{FSI}{m[0]}{PDI}", text)


def unmarked(text: str) -> str:
    """`text` without the marks around names, for text that leaves the screen (copied, the
    log, a report). In a left-to-right language there are none: `text` itself."""
    return text.replace(FSI, "").replace(PDI, "") if is_rtl() else text


def in_language(code: str, make):
    """What `make()` returns with language `code` on for the call (the Language picker
    and the offer bar speak the language they offer before the app has switched)."""
    global _lang, _catalog
    old = _lang, _catalog
    set_language(code)
    try:
        return make()
    finally:
        _lang, _catalog = old


def offer() -> str | None:
    """Windows' display language, if a catalog for it is shipped and it isn't the one
    showing (Settings > Appearance lists it first)."""
    code = resolve(windows_language())
    return code if code not in (ENGLISH, PSEUDO, _lang) else None


def name_of(code: str) -> str:
    """Language `code`'s own name ("Deutsch"), or the code."""
    if code == ENGLISH:
        return "English"
    f = LANG_DIR / f"{code}.json"
    return _own_name(f) if f.is_file() else code


def startup(app_dir: Path) -> str:
    """The language for this run, from config.json's `language` (read here, before the
    rest of the settings, so module-level text is made in it), or ONIONBOARD_LANG (for
    checking a translation or the pseudo-language `xx` from source)."""
    import os
    want = os.environ.get("ONIONBOARD_LANG")
    if want is None:
        want = _setting(app_dir / "config.json")
        want = want if isinstance(want, str) else WINDOWS
    if want == WINDOWS and not FOLLOW_WINDOWS:
        want = ENGLISH
    code = set_language(resolve(want))
    log.info("language: %s (setting %r)", code, want)
    return code


def _setting(config: Path) -> object:
    """config.json's `language` (WINDOWS when there's none). A damaged config.json is the
    settings load's to report, set aside and recover (library.Config.load): one quiet
    line here, not a second traceback in the log for a case the app handles."""
    if not config.is_file():
        return WINDOWS
    try:
        raw = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        log.info("language: config.json is unreadable (%s); the settings load recovers it",
                 type(e).__name__)
        return WINDOWS
    return raw.get("language", WINDOWS) if isinstance(raw, dict) else WINDOWS


def _qt_buttons() -> dict[str, str]:
    """Qt's own words on standard buttons (OK, Cancel… in message boxes and dialogs), in
    the current language."""
    return {"OK": _("OK"), "Cancel": _("Cancel"), "Close": _("Close"), "Yes": _("Yes"),
            "No": _("No"), "Save": _("Save"), "Open": _("Open"), "Apply": _("Apply")}


def _qm(context: str, words: dict[str, str]) -> bytes:
    """`words` (Qt's text -> ours) as a Qt translation file (.qm): the magic number, then
    a table of (hash of the source text, where its message is) and the messages."""
    def part(tag: int, data: bytes) -> bytes:
        return struct.pack(">BI", tag, len(data)) + data

    def elf_hash(text: bytes) -> int:
        h = 0
        for c in text:
            h = (h << 4) + c
            g = h & 0xF0000000
            h = (h ^ (g >> 24)) & ~g & 0xFFFFFFFF
        return h or 1

    messages, hashes = b"", []
    for source, text in words.items():
        key = source.encode()
        hashes.append((elf_hash(key), len(messages)))
        # 3 the translation, 6 the source text, 7 the context, 1 the end
        messages += (part(3, text.encode("utf-16-be")) + part(6, key)
                     + part(7, context.encode()) + b"\x01")
    table = b"".join(struct.pack(">II", *h) for h in sorted(hashes))
    return (bytes.fromhex("3cb86418caef9c95cd211cbf60a1bddd")
            + part(0x42, table) + part(0x69, messages))


_translator = None
_translator_data = b""


def translate_qt_buttons(app) -> bool:
    """Put Qt's standard buttons (OK, Cancel, Yes…) in the current language too: Qt's
    own translations aren't shipped. Skipped for English, and when something else
    already translates them (an Onion Watch tab that got there first, say). True once
    it's in place."""
    global _translator, _translator_data
    if _lang == ENGLISH or _translator is not None:
        return _translator is not None
    from PySide6.QtCore import QCoreApplication, QTranslator
    if QCoreApplication.translate("QPlatformTheme", "Cancel") != "Cancel":
        return False

    # Qt's own translator with a word table, never a Python subclass: Qt's network thread
    # asks for error texts too, and would wait there for Python's lock while the UI thread,
    # holding it, waits for that thread (QNetworkAccessManager.clearConnectionCache():
    # 5 s frozen for each manager)
    words = {}
    for source, text in _qt_buttons().items():
        words[source] = words["&" + source] = text   # "&Yes": Qt's own shortcut key
    _translator_data = _qm("QPlatformTheme", words)   # Qt reads from it, doesn't copy it
    _translator = QTranslator(app)
    if not _translator.load(_translator_data):
        log.warning("Qt didn't take the words for its standard buttons")
        _translator = None
        return False
    app.installTranslator(_translator)
    # out again before Python shuts down: Qt mustn't call into it while it does
    app.aboutToQuit.connect(lambda: app.removeTranslator(_translator))
    return True


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        log.warning("can't read language file %s", path, exc_info=True)
        return {}


# ------------------------------------------------------------------ the pseudo-language
_ACCENTS = str.maketrans("aceginorsuyACEGINORSUY", "áçéĝîñöŕšûýÁÇÉĜÎÑÖŔŠÛÝ")
_PLACEHOLDER = re.compile(r"\{[^{}]*\}|<[^<>]*>|&[a-z]+;")   # {name}, <b>, &amp;
OPEN, CLOSE = "[", "]"


def pseudo(text: str) -> str:
    """`[Šéttîñĝš~~~]`: accents on the letters (not on placeholders or markup), padded
    to about 140 % of the length, in brackets so a cut-off end shows."""
    if not text:
        return text
    parts, last = [], 0
    for m in _PLACEHOLDER.finditer(text):
        parts.append(text[last:m.start()].translate(_ACCENTS))
        parts.append(m.group(0))
        last = m.end()
    parts.append(text[last:].translate(_ACCENTS))
    pad = "~" * max(1, round(len(text) * 0.4))
    return f"{OPEN}{''.join(parts)}{pad}{CLOSE}"


def is_pseudo(text: str) -> bool:
    """`text` came through _() while the pseudo-language was on (or holds such text)."""
    return OPEN in text and "~" + CLOSE in text


def unwrapped_texts(root) -> list[tuple[str, str]]:
    """(widget class, text) of every visible label, button, box, tab and tooltip under
    the Qt widget `root` whose text didn't come through _(): with the pseudo-language
    on, that's the text still to wrap. Texts with no letters (numbers, symbols) don't
    count."""
    from PySide6.QtWidgets import (QAbstractButton, QGroupBox, QLabel, QLineEdit,
                                   QTabBar, QWidget)
    found = []

    def check(w, text):
        if text and re.search(r"[A-Za-z]{2}", text) and not is_pseudo(text):
            found.append((type(w).__name__, text))

    for w in [root, *root.findChildren(QWidget)]:
        if not w.isVisibleTo(root) and w is not root:
            continue
        if isinstance(w, (QLabel, QAbstractButton)):
            check(w, w.text())
        elif isinstance(w, QGroupBox):
            check(w, w.title())
        elif isinstance(w, QLineEdit):
            check(w, w.placeholderText())
        elif isinstance(w, QTabBar):
            for i in range(w.count()):
                check(w, w.tabText(i))
        check(w, w.toolTip())
    return found
