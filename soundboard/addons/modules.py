"""Optional add-on modules, dropped into a `modules` folder as their own subfolders.

    <module folder>/
        module.json      {"id", "name", "version", "description", "kind", ...}
        ...

The kinds:

  "effects"  An `entry` Python file loaded into the app. Its `register(api)` adds
             voice effects with `api.register_effect(EffectSubclass)`. It may only
             import what the app itself ships (numpy, soxr, scipy.fft, the stdlib…),
             because the packaged app has no pip.

  "service"  A separate program the app launches and talks to over a loopback
             socket (see `soundboard.speech.realtime.service`). This is for heavy add-ons
             such as live speech recognition: their dependencies stay in their own
             environment, and if they crash or stall the audio never notices.
             `command` is the argv; "{python}" means the module's own
             .venv\\Scripts\\python.exe (made by its install script) and "{dir}" its
             folder.

  "translation"  A language the live computer voice can speak in. Nothing to run:
             `download` names a translation model ({"url", "sha256", "bytes"}) that
             is fetched only when the user asks for it (see
             `soundboard.speech.realtime.translation`), and the live-voice helper loads it.
             `language` is its code (de, es…), `language_name` its name.
             English ("en") lists no `download`: speech recognition translates
             into English by itself, so it only has its voice.

  "triggers" The Triggers tab (Onion Watch, soundboard.addons.watchaddon). A Python
             package (`package`, a folder inside the module's) loaded into the app
             from the module's folder, and `entry`, a module in it whose
             `create(host)` makes the tab (or `create(host, parent)`, made on the
             page it goes on; see soundboard.features.triggers.triggershost for the
             host). `api_version` is the version of that host interface it was
             written for: TRIGGERS_API is what this app can host, and anything else
             is refused with a message. `imports` lists what it needs from outside
             the standard library, checked before it's loaded. Like "effects", it
             may only import what the app ships.

  "remote"   Another way to control the board, such as the phone remote. Packaged
             like "triggers" (`package`, `entry`, `api_version`, `imports`), but
             `create(host)` gets soundboard.features.settings.remotehost.RemoteHost (version
             REMOTE_API) and returns an object with `card(parent)` (its card on
             Settings → Remote) and `stop()`. Loaded at start-up.

Modules are searched for in %APPDATA%\\OnionBoard\\modules (where users drop
downloads) and in the `modules` folder next to the app (or the repo root when
running from source).
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath

from engine.dsp import voicefx
from soundboard.sounds import library
from soundboard.online.network import net
from soundboard.core.diagnostics import errors
from soundboard.win import systools, winpath
from soundboard.i18n import _, ngettext

log = logging.getLogger(__name__)

KINDS = ("effects", "service", "translation", "triggers", "remote")
INSTALL_STEP_TIMEOUT_S = 30 * 60     # one install step (pip) before it's given up on
STEP_TRIES = 3                       # a step that failed for a reason that can pass (RETRY_WHY)
STEP_RETRY_WAIT_S = (5, 20)          # before its 2nd and 3rd try
# In a service's folder while its install steps run: still there on the next start means
# the app was closed or crashed mid-install, so its .venv is half made (not installed)
INSTALLING = ".installing"
FEATURE = "addons"                   # net's switch for what an install step fetches
TRIGGERS_API = (1, 1)   # the oldest and newest "triggers" api_version this app can host
REMOTE_API = (1, 1)     # ...and "remote" api_version
PACKAGE_KINDS = {"triggers": TRIGGERS_API, "remote": REMOTE_API}   # loaded as packages
MAX_ZIP_FILES = 2000                  # a module zip with more is refused
MAX_ZIP_UNPACKED = 200 << 20          # ...or that would unpack to more than this
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ModuleError(Exception):
    """A module that can't be installed or loaded: the message is for the user."""


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def shipped_dir() -> Path:
    """The add-ons that ship with the app: `modules` beside the exe in a build (build.ps1 copies
    them there), the repository's `addons` folder in a source checkout."""
    return app_root() / ("modules" if getattr(sys, "frozen", False) else "addons")


def search_dirs() -> list[Path]:
    return [library.APP_DIR / "modules", shipped_dir()]


@dataclass
class ModuleInfo:
    id: str
    name: str
    version: str
    description: str
    kind: str
    path: Path
    entry: str = ""
    command: list[str] = field(default_factory=list)
    provides: list[str] = field(default_factory=list)
    install_steps: list[list[str]] = field(default_factory=list)
    language: str = ""
    language_name: str = ""
    download: dict = field(default_factory=dict)
    voice: dict = field(default_factory=dict)      # a translation's Piper voice
    credits: str = ""
    api_version: int = 0
    package: str = ""
    imports: list[str] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)   # folders its install made that an update keeps
    error: str = ""
    loaded: bool = False

    def resolved_command(self, extra: Sequence[str] = ()) -> list[str]:
        """argv for a service module, with {python} and {dir} filled in. Not on the
        window's thread, as cpp_runtime can take many seconds: command_line there, with
        runtime_step on a thread of its own."""
        cpp_runtime(self.path / ".venv")   # an install from before this came gets it here
        return self.command_line(extra)

    def command_line(self, extra: Sequence[str] = ()) -> list[str]:
        """resolved_command's argv only: nothing is looked through or copied."""
        return [self._fill(a) for a in self.command] + list(extra)

    def _fill(self, arg: str, base_python: str = "python") -> str:
        venv_py = self.path / ".venv" / "Scripts" / "python.exe"
        py = str(venv_py) if venv_py.exists() else "python"
        return (arg.replace("{base_python}", base_python).replace("{python}", py)
                .replace("{dir}", str(self.path)))

    @property
    def installed(self) -> bool:
        """For a service: are its dependencies set up (its own venv exists)? For a
        translation: has its model been downloaded?"""
        if self.kind == "translation":
            from soundboard.speech.realtime import translation
            return translation.is_downloaded(self)
        if self.kind != "service" or not any("{python}" in a for a in self.command):
            return True
        return ((self.path / ".venv" / "Scripts" / "python.exe").exists()
                and not (self.path / INSTALLING).exists() and not self.broken)

    @property
    def broken(self) -> bool:
        """A service set up once whose environment can't start any more: the Python it
        was made from is gone (uninstalled, or upgraded into another folder). Its
        install, run again, repairs it (soundboard.online.tools.pyget)."""
        venv = self.path / ".venv"
        if self.kind != "service" or not (venv / "Scripts" / "python.exe").exists():
            return False
        try:
            cfg = (venv / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False   # can't tell: only a Python seen to be gone counts
        for line in cfg.splitlines():
            key, _eq, value = line.partition("=")
            if key.strip().lower() == "home":
                return not (Path(value.strip()) / "python.exe").is_file()
        return False


CPP_RUNTIME = ("MSVCP140.dll", "MSVCP140_1.dll", "MSVCP140_2.dll", "VCRUNTIME140.dll",
               "VCRUNTIME140_1.dll", "MSVCP140_ATOMIC_WAIT.dll", "VCRUNTIME140_THREADS.dll")
# in the .venv: given once, not looked at again (a new name when the list above grows, so
# add-ons set up before get the new file too)
CPP_RUNTIME_DONE = "cpp-runtime-2.done"
_runtime_lock = threading.Lock()   # one at a time: a second start waits for the first's copies


def _runtime_files() -> list[Path]:
    """The app's own copy of each CPP_RUNTIME file: PySide6 ships all but the last two, which
    the build puts beside shiboken6 (tools/buildtools/vc_runtime.py). Windows' copy when
    the app has none (run from source)."""
    import PySide6
    qt = Path(PySide6.__file__).parent
    dirs = (qt, qt.parent / "shiboken6",
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")
    found = (next((d / n for d in dirs if (d / n).is_file()), None) for n in CPP_RUNTIME)
    return [f for f in found if f is not None]


def _runtime_due(venv: Path) -> bool:
    return (venv / "Lib" / "site-packages").is_dir() and not (venv / CPP_RUNTIME_DONE).exists()


def runtime_step(venv: Path) -> Callable[[], object] | None:
    """What's left to do before `venv`'s add-on starts: cpp_runtime, to call off the
    window's thread, or None (nearly always). It looks through the whole environment, so
    the first click on an AI voice after an update that changed CPP_RUNTIME_DONE's name
    froze the window for 15 s."""
    return (lambda: cpp_runtime(venv)) if _runtime_due(venv) else None


def cpp_runtime(venv: Path) -> int:
    """Give an add-on's environment Microsoft's C++ runtime: a copy of the app's own
    (_runtime_files) next to every package in it that has compiled code. A new PC
    hasn't got it until something installs it, and then onnxruntime (AI voices),
    ctranslate2 and sentencepiece (live voice) failed with "DLL load failed": the AI
    voices said "aren't fully installed" and live voice's install stopped at its
    download step; PyTorch (importing a voice model, the voice trainer) needs
    the last two of CPP_RUNTIME as well. A package that brings its own copy keeps it.
    Returns how many files were copied; cheap once done (the marker), and never raises.
    Slow when it isn't: never on the window's thread (runtime_step)."""
    with _runtime_lock:
        return _cpp_runtime(venv)


def _cpp_runtime(venv: Path) -> int:
    try:
        site = venv / "Lib" / "site-packages"
        if not _runtime_due(venv):
            return 0
        have = _runtime_files()
        if not have:
            return 0
        folders = {f.parent for pat in ("*.pyd", "*.dll") for f in site.rglob(pat)
                   if not f.parent.name.endswith(".libs")}
        n = 0
        for folder in folders:
            for f in have:
                if not (folder / f.name).exists():
                    # whole or not at all: the app can quit half-way through a copy,
                    # and the next start would take half a file for the package's own
                    part = folder / (f.name + ".part")
                    shutil.copy2(f, part)
                    os.replace(part, folder / f.name)
                    n += 1
        (venv / CPP_RUNTIME_DONE).write_text(f"{len(folders)} folders\n", encoding="utf-8")
        if n:
            log.info("C++ runtime: %d file(s) into %d folder(s) of %s", n, len(folders), venv)
        return n
    except Exception:  # noqa: BLE001 (a missing copy shows up as the add-on's own error)
        log.exception("C++ runtime for %s", venv)
        return 0


def _strings(v, what: str) -> list[str]:
    """A manifest list of strings (a lone string would otherwise run as one argument
    per character)."""
    if not (isinstance(v, list) and all(isinstance(a, str) for a in v)):
        raise ValueError(f"{what} must be a list of strings")
    return list(v)


@lru_cache(maxsize=128)
def _manifest(path: Path, modified: int, size: int):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _read(folder: Path) -> ModuleInfo | None:
    mf = folder / "module.json"
    try:
        stat = mf.stat()
    except FileNotFoundError:
        return None
    try:
        # utf-8-sig: Notepad and PowerShell save JSON with a byte-order mark
        d = _manifest(mf, stat.st_mtime_ns, stat.st_size)
        if not isinstance(d, dict):
            raise ValueError("not a JSON object")
        install = d.get("install", [])
        if not isinstance(install, list):
            raise ValueError("install must be a list of commands")
        info = ModuleInfo(id=str(d["id"]), name=str(d.get("name", d["id"])),
                          version=str(d.get("version", "0")),
                          description=str(d.get("description", "")),
                          kind=str(d.get("kind", "")), path=folder,
                          entry=str(d.get("entry", "")),
                          command=_strings(d.get("command", []), "command"),
                          provides=[str(a) for a in d.get("provides", [])],
                          install_steps=[_strings(step, "each install step")
                                         for step in install],
                          language=str(d.get("language", "")),
                          language_name=str(d.get("language_name", "")),
                          download=dict(d.get("download") or {}),
                          voice=dict(d.get("voice") or {}),
                          credits=str(d.get("credits", "")),
                          package=str(d.get("package", "")),
                          imports=_strings(d.get("imports", []), "imports"),
                          keep=[k for k in _strings(d.get("keep", []), "keep")
                                if KEEP_NAME.fullmatch(k)])
        api = d.get("api_version", 0)
        info.api_version = api if isinstance(api, int) and not isinstance(api, bool) else 0
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("bad module.json in %s: %s", folder, e)
        return ModuleInfo(id=folder.name, name=folder.name, version="?", description="",
                          kind="?", path=folder,
                          error=_("bad module.json: {error}", error=errors.plain(e)))
    if info.kind not in KINDS:
        info.error = f"unknown kind {info.kind!r}"
    elif info.kind == "effects" and not (folder / info.entry).is_file():
        info.error = f"entry file {info.entry!r} not found"
    elif info.kind == "service" and not info.command:
        info.error = "no command"
    elif info.kind == "translation" and not (
            re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", info.language)
            and ((info.language == "en" and not info.download) or (
                str(info.download.get("url", "")).startswith("https://")
                and re.fullmatch(r"[0-9a-f]{64}", str(info.download.get("sha256", "")))))):
        info.error = "needs a language code and an https download with its sha256"
    elif info.kind == "translation" and info.voice and not all(
            str(info.voice.get(u, "")).startswith("https://")
            and re.fullmatch(r"[0-9a-f]{64}", str(info.voice.get(h, "")))
            for u, h in (("url", "sha256"), ("config_url", "config_sha256"))):
        info.error = "its voice needs https downloads with their sha256"
    elif info.kind in PACKAGE_KINDS:
        info.error = _package_error(info)
    return info


def _package_error(info: ModuleInfo) -> str:
    """Why a "triggers" / "remote" module can't be loaded ("" if it can be tried)."""
    pkg, entry = info.package, info.entry
    if not (_NAME.fullmatch(pkg) and (info.path / pkg / "__init__.py").is_file()):
        return _("package {name} not found", name=repr(pkg))
    if not (entry == pkg or entry.startswith(pkg + ".")) or not all(
            _NAME.fullmatch(p) for p in entry.split(".")):
        return f"entry {entry!r} isn't a module of {pkg!r}"
    low, high = PACKAGE_KINDS[info.kind]
    if info.api_version > high:
        return _("it needs a newer Onion Board: update Onion Board first")
    if info.api_version < low:
        return _("it's too old for this Onion Board: get its update")
    return ""


def dirs_stamp(dirs: list[Path] | None = None) -> tuple:
    """When each add-on folder last changed (an add-on put in or taken out changes
    it): what discover() found still holds while this is the same."""
    out = []
    for base in dirs if dirs is not None else search_dirs():
        try:
            out.append((str(base), base.stat().st_mtime_ns))
        except OSError:
            out.append((str(base), None))
    return tuple(out)


@lru_cache(maxsize=16)
def _module_folders(base: Path, modified: int) -> tuple[Path, ...]:
    return tuple(sorted(p for p in base.iterdir() if p.is_dir()))


def discover(dirs: list[Path] | None = None) -> list[ModuleInfo]:
    """Every module found; the first folder wins when two have the same id."""
    found: dict[str, ModuleInfo] = {}
    for folder, modified in dirs_stamp(dirs):
        base = Path(folder)
        try:
            subs = _module_folders(base, modified) if modified is not None else ()
        except OSError as e:
            log.warning("can't list the add-ons in %s: %s", base, e)
            continue
        for sub in subs:
            # a folder Windows won't let us read (locked by an antivirus, no permission, a
            # link it refuses to follow: WinError 448) is one broken add-on, never a crash
            # at start-up
            try:
                info = _read(sub)
            except OSError as e:
                log.warning("can't read the add-on in %s: %s", sub, e)
                info = ModuleInfo(id=sub.name, name=sub.name, version="?", description="",
                                  kind="?", path=sub,
                                  error=_("can't read its folder: {error}",
                                          error=errors.plain(e)))
            if info is not None and info.id not in found:
                found[info.id] = info
    return list(found.values())


def find(module_id: str, dirs: list[Path] | None = None) -> ModuleInfo | None:
    """The module with this id as discover() finds it, or None."""
    return next((m for m in discover(dirs) if m.id == module_id), None)


def env_zip(var: str) -> Path | None:
    """The zip the environment variable `var` names (a build to try before it's
    released), or None."""
    v = os.environ.get(var, "").strip().strip('"')
    return Path(v) if v else None


def zip_version(path: Path, module_id: str) -> str:
    """The version in a module zip's <module_id>/module.json, or "?"."""
    try:
        with zipfile.ZipFile(path) as z:
            d = json.loads(z.read(f"{module_id}/module.json").decode("utf-8-sig"))
        return str(d.get("version", "?"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, AttributeError):
        return "?"


class ModuleAPI:
    """What an effects module's `register(api)` is handed."""

    Effect = voicefx.Effect
    Param = voicefx.Param

    def __init__(self, info: ModuleInfo):
        self.info = info
        self.effects: list[str] = []

    def register_effect(self, cls):
        voicefx.register(cls)
        self.effects.append(cls.type)


_LOADED: dict[Path, list[str]] = {}    # module folder -> effect types (loaded once per run)


def load_effects(infos: list[ModuleInfo]) -> None:
    """Import every effects module and let it register. Failures are recorded on the
    module (and shown in the UI), never raised: a bad add-on can't stop the app.
    A module already loaded this run isn't imported again (restart to update one)."""
    for info in infos:
        if info.kind != "effects" or info.error or info.loaded:
            continue
        if info.path in _LOADED:
            info.provides, info.loaded = _LOADED[info.path], True
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                f"soundboard_module_{info.id.replace('-', '_')}", info.path / info.entry)
            assert spec is not None and spec.loader is not None   # a .py path
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            api = ModuleAPI(info)
            mod.register(api)
            info.provides = api.effects
            info.loaded = True
            _LOADED[info.path] = api.effects
            log.info("loaded module %s %s: %s", info.id, info.version, ", ".join(api.effects))
            _count_loaded(info.id)
        except Exception as e:  # noqa: BLE001
            info.error = _("failed to load: {error}", error=errors.plain(e))
            log.exception("module %s failed to load", info.id)


def _importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _count_loaded(module_id: str):
    """For the usage count: an add-on is in the app (a problem's `ctx` says which)."""
    try:
        from soundboard.core.reports import usage
        usage.addon_loaded(module_id)
    except Exception:  # noqa: BLE001 - only a count
        log.debug("couldn't note the add-on for the usage count", exc_info=True)


def _forget(package: str):
    for name in [n for n in sys.modules if n == package or n.startswith(package + ".")]:
        del sys.modules[name]


def _dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def unload(package: str, after=None) -> None:
    """Forget a removed add-on's package (as _forget) and let go of its code: see let_go.
    `after`: a widget of the add-on still being deleted (deleteLater), to wait for."""
    gone = [m for n, m in sys.modules.items() if n == package or n.startswith(package + ".")]
    _forget(package)
    let_go(gone, after)


def let_go(mods, after=None) -> None:
    """Empty these forgotten modules' globals once nothing of theirs runs any more: when
    `after` (a QObject) is destroyed, else at the event loop's next turn. Forgetting a
    package isn't enough to free it: an add-on's module-level Qt object (an event filter
    kept in a global) holds its class, and PySide hides that link from Python's garbage
    collector, so the class's methods kept every module of the add-on alive through their
    globals: tens of MB more each time it was removed and got again in one run. Emptied,
    the globals let go of that object and the cycle is gone. A module loaded again
    meanwhile (the same object back in sys.modules) is left alone."""
    mods = [m for m in mods if m is not None]
    if not mods:
        return

    def clear(*_args):
        for m in mods:
            name = getattr(m, "__name__", None)
            if name is not None and sys.modules.get(name) is m:
                continue
            d = vars(m)
            own = [v for v in d.values() if isinstance(v, type) and v.__module__ == name]
            for k in [k for k in d if not _dunder(k)]:
                del d[k]
            for cls in own:   # (PySide keeps some Qt classes: they keep no code then)
                for k in [k for k in vars(cls) if not _dunder(k)]:
                    try:
                        delattr(cls, k)
                    except (AttributeError, TypeError):
                        pass
        mods.clear()

    from PySide6.QtCore import QCoreApplication, QTimer
    if after is not None:
        try:
            after.destroyed.connect(clear)
            return
        except RuntimeError:   # already gone
            pass
    if QCoreApplication.instance() is None:
        clear()
    else:
        QTimer.singleShot(0, clear)


def _load_all(package: str, pkg_dir: Path):
    """Import every file of a loaded add-on now, not when a button first needs one.
    The running copy then never reads its folder again, so an update installed
    while the app runs (it's used after a restart) can't hand the old code a new
    file, or none: a missing one crashed *Recently deleted*. A file that fails is
    logged and left to fail where it's used, as it would have. A `__main__.py` is
    skipped: it's the add-on's own `python -m` start, and importing it runs the
    add-on as an app of its own (a second QApplication)."""
    for path in sorted(pkg_dir.rglob("*.py")):
        rel = path.relative_to(pkg_dir).with_suffix("")
        parts = [p for p in rel.parts if p != "__init__"]
        if any(not p.isidentifier() for p in parts) or "__main__" in parts:
            continue
        name = ".".join([package, *parts])
        if name in sys.modules:
            continue
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - one bad file can't stop the add-on loading
            log.warning("module file %s didn't load", name, exc_info=True)


def precompile(infos: list[ModuleInfo], wait: Callable[[], bool] = lambda: False) -> int:
    """Write the compiled copy (__pycache__) of each loaded-into-the-app add-on's files
    that hasn't one yet, or an old one. The packaged app never writes them by itself
    (PyInstaller turns that off), so the first open of the Triggers tab compiled all
    of Onion Watch on the UI thread, every run: ~0.6 s holding Python's lock, and a
    sound playing skipped. With them it loads in ~0.4 s and nothing skips. Runs off
    the UI thread; a file is only compiled while `wait()` is False (nothing plays),
    as compiling one still holds the lock for a few tens of ms. Returns how many."""
    import py_compile
    done = 0
    for info in infos:
        if info.kind not in PACKAGE_KINDS or not info.package:
            continue
        for src in sorted((info.path / info.package).rglob("*.py")):
            try:
                pyc = Path(importlib.util.cache_from_source(str(src)))
                if pyc.exists() and pyc.stat().st_mtime >= src.stat().st_mtime:
                    continue
                for _try in range(600):   # up to ~10 min of sounds playing, then anyway
                    if not wait():
                        break
                    time.sleep(1)
                py_compile.compile(str(src), cfile=str(pyc), doraise=True)
                done += 1
            except Exception:  # noqa: BLE001 - it loads from source as before
                log.debug("couldn't precompile %s", src, exc_info=True)
    if done:
        log.info("precompiled %d add-on files", done)
    return done


def load_package(info: ModuleInfo):
    """Load a "triggers" or "remote" module's package from its folder and return its
    `entry` module (which has create(host)). Loaded once per run: a copy already loaded
    from the same folder, at the same version, is reused; a different one needs a
    restart (Python can't swap a package it's running). Raises ModuleError."""
    if info.kind not in PACKAGE_KINDS:
        raise ModuleError(_("{name} isn't an add-on that loads into the app", name=info.name))
    if info.error:
        raise ModuleError(info.error)
    missing = [m for m in info.imports if not _importable(m)]
    if missing:
        raise ModuleError(_("it needs {modules}, which this Onion Board doesn't have: "
                            "update {name} or Onion Board",
                            modules=", ".join(missing), name=info.name))
    pkg_dir = info.path / info.package
    have = sys.modules.get(info.package)
    if have is not None:
        where = Path(getattr(have, "__file__", "") or ".").resolve().parent
        if where != pkg_dir.resolve() or getattr(have, "__version__", None) != info.version:
            raise ModuleError(_("restart Onion Board to use {name} {version}",
                                name=info.name, version=info.version))
    else:
        spec = importlib.util.spec_from_file_location(
            info.package, pkg_dir / "__init__.py", submodule_search_locations=[str(pkg_dir)])
        assert spec is not None and spec.loader is not None   # a .py path
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[info.package] = pkg
        try:
            spec.loader.exec_module(pkg)
        except Exception as e:  # noqa: BLE001 - a bad add-on can't stop the app
            _forget(info.package)
            log.exception("module %s failed to load", info.id)
            raise ModuleError(_("failed to load: {error}", error=errors.plain(e))) from e
    try:
        entry = importlib.import_module(info.entry)
    except Exception as e:  # noqa: BLE001
        _forget(info.package)
        log.exception("module %s failed to load", info.id)
        raise ModuleError(_("failed to load: {error}", error=errors.plain(e))) from e
    if not callable(getattr(entry, "create", None)):
        raise ModuleError(f"{info.entry} has no create()")
    _load_all(info.package, pkg_dir)
    _count_loaded(info.id)
    info.loaded = True
    log.info("loaded module %s %s from %s", info.id, info.version, info.path)
    return entry


def _check_zip(z: zipfile.ZipFile, module_id: str) -> None:
    """Refuse a zip that would write anywhere but one `module_id` folder, holds
    links, or is far too big once unpacked."""
    items = z.infolist()
    if not items or len(items) > MAX_ZIP_FILES:
        raise ModuleError(_("it isn't an add-on (empty, or far too many files)"))
    total = 0
    for i in items:
        n = i.filename
        parts = PurePosixPath(n).parts
        if (not parts or parts[0] != module_id or n.startswith("/") or "\\" in n or ":" in n
                or ".." in parts):
            raise ModuleError(_("it holds a file outside its own folder ({file})", file=n))
        if stat.S_ISLNK(i.external_attr >> 16):
            raise ModuleError(_("it holds a link ({file})", file=n))
        total += i.file_size
    if total > MAX_ZIP_UNPACKED:
        raise ModuleError(_("it would unpack to far more than an add-on"))


def install_zip(path: Path, module_id: str, kind: str,
                base: Path | None = None) -> ModuleInfo:
    """Install a module from a zip holding one `<module_id>/` folder (module.json
    in it) into `base` (%APPDATA%\\OnionBoard\\modules): unpacked beside it first,
    checked, then swapped for any copy already there, so a failed install leaves the
    old one working. Returns the installed module. Raises ModuleError."""
    from soundboard.core.upkeep import updates
    base = base if base is not None else library.APP_DIR / "modules"
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as e:
        raise ModuleError(_("it isn't a zip file that can be opened ({error})",
                            error=errors.plain(e))) from e
    staging = base.parent / f"modules-new-{uuid.uuid4().hex[:8]}"
    try:
        with z:
            _check_zip(z, module_id)
            try:
                d = json.loads(z.read(f"{module_id}/module.json").decode("utf-8-sig"))
            except KeyError as e:
                raise ModuleError(_("it has no module.json")) from e
            except ValueError as e:
                raise ModuleError(_("its module.json can't be read ({error})",
                                    error=errors.plain(e))) from e
            if not isinstance(d, dict) or d.get("id") != module_id or d.get("kind") != kind:
                raise ModuleError(_("it isn't the {module} add-on", module=module_id))
            staging.mkdir(parents=True)
            z.extractall(staging)
        info = _read(staging / module_id)
        if info is None or info.error:
            raise ModuleError(info.error if info is not None else _("it has no module.json"))
        base.mkdir(parents=True, exist_ok=True)
        dest, old = base / module_id, staging / f"{module_id}.old"
        carried: list[str] = []
        if dest.exists():
            updates.when_free(os.rename, dest, old)
            carried = _carry_env(old, staging / module_id)
        try:
            updates.when_free(os.rename, staging / module_id, dest)
        except OSError:
            if old.exists() and not dest.exists():
                for name in carried:           # its environment goes back with it
                    os.rename(staging / module_id / name, old / name)
                updates.when_free(os.rename, old, dest)   # put the working copy back
            raise
    except OSError as e:
        if module_id in updates.OWN_ADDONS.values():   # (never a name someone made up)
            updates.report_failure(module_id, "", "swap", updates.failure_reason(e))
        raise ModuleError(_("it couldn't be installed ({error})", error=errors.plain(e))) from e
    finally:
        _rmtree(staging)
    _module_folders.cache_clear()
    _manifest.cache_clear()
    info = _read(dest)
    if info is None:   # read fine in staging a moment ago
        raise ModuleError(_("it has no module.json"))
    log.info("installed module %s %s into %s", module_id, info.version, dest)
    precompile([info])   # (on the download's thread) it's loaded straight after
    return info


# a "keep" entry: one plain folder name inside the add-on, never a path or a dot name
KEEP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def _carry_env(old: Path, new: Path) -> list[str]:
    """An update keeps what the old copy's install made: its finished .venv and its own
    Python (pyget's .python) move into the new copy, which then lands at the same path,
    so both still work there. Its install then only brings the packages up to date, and
    a step that fails (offline, a proxy, an antivirus refusing a new file) leaves the
    add-on working instead of half made: the whole environment used to be made again
    on every update, and thrown away when that failed. A half-made .venv (its install
    cut short) isn't kept; one that can't be moved (a file in it in use) is left, and
    the new copy's install makes its own. The folders the new copy's module.json lists
    under "keep" (what its install downloaded, such as the voice trainer's 445 MB
    beatrice-trainer) come along too: its install then checks they're still the ones it
    wants. Returns the names it moved."""
    from soundboard.online.tools import pyget
    keep, moved = [pyget.FOLDER], []
    if (old / ".venv" / "Scripts" / "python.exe").exists() and not (old / INSTALLING).exists():
        keep.append(".venv")
        new_info = _read(new)
        if new_info is not None and not new_info.error:
            keep += new_info.keep
    for name in keep:
        src, to = old / name, new / name
        if not src.is_dir() or to.exists():   # (a zip never brings either)
            continue
        try:
            os.rename(src, to)
            moved.append(name)
            log.info("module %s: kept its %s", new.name, name)
        except OSError as e:
            log.info("module %s: couldn't keep its %s (%s); it's made again", new.name,
                     name, e)
    return moved


def uninstall(module_id: str, base: Path | None = None) -> None:
    """Remove a module installed into `base` (%APPDATA%\\OnionBoard\\modules): moved
    aside in one step, so it's either there or gone, then deleted. Nothing there is
    fine. Raises ModuleError."""
    base = base if base is not None else library.APP_DIR / "modules"
    dest = base / module_id
    if dest.exists():
        gone = base.parent / f"modules-old-{uuid.uuid4().hex[:8]}"
        try:
            os.rename(dest, gone)
        except OSError as e:
            raise ModuleError(_("it couldn't be removed ({error})",
                                error=errors.plain(e))) from e
        _rmtree(gone)
        log.info("removed module %s from %s", module_id, dest)
    _remove_old_copies(module_id, base)
    _module_folders.cache_clear()
    _manifest.cache_clear()


def _remove_old_copies(module_id: str, base: Path) -> None:
    """An update's old copies of `module_id` left in `base`: found by discover() once
    the add-on itself was gone, one quietly became the live add-on after Remove."""
    try:
        subs = [d for d in base.iterdir() if d.is_dir()]
    except OSError:
        return
    for d in subs:
        m = _OLD_COPY.fullmatch(d.name)
        if m is None or m["id"] != module_id or d.is_symlink():
            continue
        try:
            info = _read(d)
        except OSError:
            continue
        if info is not None and info.id == module_id:
            _rmtree(d)
            log.info("removed the old copy %s of module %s", d.name, module_id)


def install_fetched(path: Path, module_id: str, kind: str, base: Path | None,
                    downloads: Path) -> ModuleInfo:
    """install_zip, then delete the zip if it was downloaded into `downloads` (a
    local one stays). Raises ModuleError."""
    try:
        return install_zip(path, module_id, kind, base)
    except ModuleError as e:
        log.warning("add-on %s: install from %s failed: %s", module_id, path.name, e)
        raise
    finally:
        if path.parent == downloads:
            path.unlink(missing_ok=True)


def is_base_copy(info: ModuleInfo, module_id: str, base: Path | None = None) -> bool:
    """Whether `info` is the copy installed into `base` (default search_dirs()[0]),
    not one shipped with the app."""
    base = base if base is not None else search_dirs()[0]
    try:
        return info.path.resolve() == (base / module_id).resolve()
    except OSError:
        return False


def can_remove(info: ModuleInfo, module_id: str, made: Sequence[str] = (),
               base: Path | None = None) -> bool:
    """Whether Remove has anything to delete: the copy installed into `base`, or, for one
    that came with the app (its own files stay), something its install made: its .venv or
    a folder of `made`."""
    if is_base_copy(info, module_id, base):
        return info.path.exists()
    return any((info.path / name).exists() for name in (".venv", *made))


def remove_env(info: ModuleInfo, made: Sequence[str] = ()) -> None:
    """Delete what a service's install made in its folder (its .venv and the folders of
    `made`), keeping the add-on itself: each moved aside in one step, so it's either set
    up or not, then deleted. Nothing there is fine. Raises ModuleError (a file in it
    still in use)."""
    for name in (".venv", *made):
        folder = info.path / name
        if not folder.exists():
            continue
        gone = info.path / f"{name}-old-{uuid.uuid4().hex[:8]}"
        try:
            os.rename(folder, gone)
        except OSError as e:
            raise ModuleError(_("it couldn't be removed ({error})",
                                error=errors.plain(e))) from e
        _rmtree(gone)
        log.info("removed %s of module %s", "the environment" if name == ".venv" else name,
                 info.id)


# Add-on copies left in %APPDATA%\OnionBoard (and its modules\): install_zip's and
# uninstall's own temp folders when deleting them failed (a file still open), and old
# or half-swapped copies of an add-on beside the real one ("onion-watch-old3",
# "onion-pocket-old-20261005111322", "onion-watch-staged-069"). Only names like these,
# and only folders holding that add-on's module.json, are ever touched.
_TEMP_COPY = re.compile(r"modules-(?:new|old)-[0-9a-f]{8}")
_OLD_COPY = re.compile(r"(?P<id>[a-z0-9][a-z0-9-]*?)-(?:old|staged)(?:-?\d+)?")
LEFTOVER_MIN_AGE_S = 3600   # newer ones may be an install going on right now


def prune_leftovers(app_dir: Path | None = None, loaded=None,
                    now: float | None = None) -> int:
    """Delete leftover add-on copies (see _TEMP_COPY / _OLD_COPY) from `app_dir`
    (%APPDATA%\\OnionBoard) and its modules\\, keeping the newest old copy of each
    add-on (outside modules\\ if there is one). Never a folder an add-on is found in
    (`discover`) or one holding a file in `loaded` (default: every module imported in
    this process), nor one touched in the last hour. Returns how many went. Run off the
    UI thread."""
    app_dir = app_dir if app_dir is not None else library.APP_DIR
    now = time.time() if now is None else now
    if loaded is None:
        loaded = [f for m in list(sys.modules.values())
                  if isinstance(f := getattr(m, "__file__", None), str)]
    in_use = {info.path.resolve() for info in discover([app_dir / "modules",
                                                        shipped_dir()])}
    loaded = [Path(f).resolve() for f in loaded]

    def protected(d: Path) -> bool:
        r = d.resolve()
        return (r in in_use or any(r in p.parents for p in in_use)
                or any(r in f.parents for f in loaded))

    temps, copies = [], {}
    for base in (app_dir, app_dir / "modules"):
        try:
            subs = [p for p in base.iterdir() if p.is_dir()]
        except OSError:
            continue
        for d in subs:
            try:
                if (d.is_symlink() or getattr(d, "is_junction", lambda: False)()
                        or now - d.stat().st_mtime < LEFTOVER_MIN_AGE_S or protected(d)):
                    continue
                if base == app_dir and _TEMP_COPY.fullmatch(d.name):
                    temps.append(d)
                elif (m := _OLD_COPY.fullmatch(d.name)):
                    info = _read(d)
                    if info is not None and info.id == m["id"]:
                        # one outside modules\ is kept first: no start-up ever scans it
                        copies.setdefault(info.id, []).append(
                            (base == app_dir, d.stat().st_mtime, d))
            except OSError:
                continue
    doomed = list(temps)
    for found in copies.values():
        found.sort()
        doomed += [d for *_, d in found[:-1]]   # the newest one stays, for going back
    gone = 0
    for d in doomed:
        _rmtree(d)
        if d.exists():
            log.info("couldn't remove the old add-on copy %s yet", d.name)
        else:
            gone += 1
    if gone:
        log.info("removed %d old add-on cop%s", gone, "y" if gone == 1 else "ies")
    return gone


def _rmtree(path: Path) -> None:
    """Delete a folder of an add-on, as far as it goes: some packages' files sit past
    Windows' 260 letters (see _long_paths)."""
    shutil.rmtree(winpath.long(path), ignore_errors=True)


def _job_for(p: subprocess.Popen):
    """A job object holding `p` and whatever it starts (Windows), or None."""
    if os.name != "nt":
        return None
    from soundboard.online.network.tor import JobObject
    job = None
    try:
        job = JobObject()
        job.assign(p)
        return job
    except Exception as e:  # noqa: BLE001 - falls back to killing by process tree
        log.warning("install step: no job object (%s); killing by process tree", e)
        if job is not None:
            job.close()
        return None


def _kill_tree(p: subprocess.Popen, job) -> None:
    """Kill an install step and everything it started (by its job, or its process
    tree by PID), so nothing is left holding its output pipe open."""
    if job is not None:
        job.close()             # kill-on-close: the step and all its children
    elif os.name == "nt" and p.poll() is None:
        try:
            subprocess.run([systools.tool("taskkill"), "/T", "/F", "/PID", str(p.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        p.kill()
    except OSError:
        pass


def install(info: ModuleInfo, on_line: Callable[[str], object],
            on_note: Callable[[str], object] | None = None) -> bool:
    """Run the module's "install" steps (see _install), counting how it went for the
    daily usage count (usage.py: the add-on's name from a fixed list and, when it
    failed, why from usage.ADDON_FAILS; nothing else). A first install that failed
    before its packages were all in takes its half-made environment away again, so the
    add-on isn't taken for installed (no Install button, the installer skipping it)."""
    from soundboard.core.reports import usage
    repair = info.broken
    fresh = not info.installed      # (a repair too: its old environment goes first)
    tag = usage.addon_tag(info.id)
    mark = info.path / INSTALLING
    if mark.exists():   # the app closed mid-install last time: start that one again clean
        log.info("module %s: its last install didn't finish; making it again", info.id)
        _rmtree(info.path / ".venv")
    try:
        mark.touch()
    except OSError as e:
        log.warning("module %s: can't mark its install as running: %s", info.id, e)
    try:
        why = _install(info, on_line, on_note, updating=not fresh)
    except Exception as e:
        usage.used(f"addon-failed-{tag}")
        usage.used(f"addon-failed-{tag}-other")
        usage.failed("addon-other", tag, *usage.error_detail(e))   # its type and place
        raise
    finally:   # it ended (either way) with the app still running: no longer half made
        mark.unlink(missing_ok=True)
    if why:
        usage.used(f"addon-failed-{tag}")
        usage.used(f"addon-failed-{tag}-{why}")
        # only the model download failing: its packages are in, and it gets the
        # model itself when it starts
        if fresh and not why.startswith("download") and (info.path / ".venv").exists():
            log.info("module %s: removing its half-made environment", info.id)
            _rmtree(info.path / ".venv")
            if (info.path / ".venv" / "Scripts" / "python.exe").exists():
                # in use (an antivirus): not taken for installed, and the next try clears it
                log.warning("module %s: part of its environment couldn't be removed", info.id)
                try:
                    mark.touch()
                except OSError as e:
                    log.warning("module %s: can't mark its install as unfinished: %s", info.id, e)
        return False
    usage.used(f"addon-installed-{tag}")
    if repair:
        usage.used("addon-repaired")
    return True


def _step_word(step: Sequence[str]) -> str:
    """Which install step this is, as a fixed word for the count: "venv", "pip", the
    model "download", else "step"."""
    for i, a in enumerate(step):
        if a == "-m" and i + 1 < len(step) and step[i + 1] in ("venv", "pip"):
            return step[i + 1]
    return "download" if "--download" in step else "step"


# why a failed install step failed, read from the end of what it printed (_output_why):
# the first of these whose pattern matches, else "other". Counted as these words only
# (usage.failed "addon-step"; an "other" as its error class or exit code, _other_why),
# never the output itself.
OUTPUT_WHY = (
    ("cert", r"CERTIFICATE_VERIFY_FAILED"),
    ("ssl", r"SSLError|SSL: "),
    ("proxy", r"ProxyError|Cannot connect to proxy|Tunnel connection failed|502 Bad Gateway"),
    ("network", r"ConnectionError|ConnectTimeout|ReadTimeout|Max retries exceeded|"
                r"Could not fetch URL|getaddrinfo failed|Temporary failure in name resolution|"
                r"No connection could be made|Read timed out|IncompleteRead|"
                r"Connection (?:reset|aborted|broken)|trying to locate the file on the Hub"),
    ("no-match", r"No matching distribution|Could not find a version that satisfies|"
                 r"ResolutionImpossible|requires a different Python"),
    ("hash", r"DO NOT MATCH THE HASHES|hash mismatch"),
    ("disk", r"No space left on device|\[Errno 28\]|WinError 112\b|not enough space"),
    ("long-path", r"WinError 206\b|filename or extension is too long|Long Path"),
    ("in-use", r"WinError 32\b|being used by another process"),
    ("denied", r"WinError 5\b|Access is denied|PermissionError|\[Errno 13\]|Unable to copy"),
    ("build", r"Failed building wheel|Failed to build|subprocess-exited-with-error|"
              r"Microsoft Visual C\+\+|metadata-generation-failed"),
    ("memory", r"MemoryError|out of memory|bad allocation|bad_alloc|WinError 1455\b|"
               r"paging file is too small"),
    # venv made the folder but couldn't put pip in it ("...ensurepip... returned
    # non-zero exit status 1")
    ("ensurepip", r"ensurepip"),
    ("python", r"No module named|DLL load failed|ImportError"),
)
# what the relay itself saw (net.relay_failure): said instead of what a step made of it
RELAY_WORDS = ("off", "home", "dns", "conn-timeout", "refused", "no-connect")
OUTPUT_WORDS = (*(w for w, _ in OUTPUT_WHY), *RELAY_WORDS, "file-gone", "silent", "other")
# worth another go: a connection problem may pass, a new .exe can be held by a virus scan
# for a while, and the temp folder is cleaned only now and then. Not a certificate, a site
# that's refused, or a full disk
RETRY_WHY = frozenset({"ssl", "proxy", "network", "hash", "in-use", "denied", "ensurepip",
                       "file-gone", "dns", "conn-timeout", "refused", "no-connect"})


def _output_why(lines: Sequence[str]) -> str:
    """Why a step failed, as one of OUTPUT_WORDS, from the last lines it printed:
    "silent" when it printed nothing."""
    text = "\n".join(lines)
    if not text.strip():
        return "silent"
    for word, pattern in OUTPUT_WHY:
        if re.search(pattern, text, re.IGNORECASE):
            return word
    return "other"


def _step_why(lines: Sequence[str], since: float) -> tuple[str, net.RelayFailure | None]:
    """Why a step that started at `since` (time.monotonic()) failed. A connection the relay
    couldn't make is known here for sure: pip only says "Cannot connect to proxy" (in
    Direct mode too) or "No matching distribution", the speech model "502 Bad Gateway"."""
    why = _output_why(lines)
    if why in ("proxy", "network", "no-match", "other"):
        failure = net.relay_failure(FEATURE, since)
        if failure is not None:
            return failure.kind, failure
    return why, None


# free MB an add-on's install takes at its fullest, with the Python it may get: measured,
# rounded up (pip's downloads, its cache and what it unpacks are all there at once)
SPACE_NEEDED = {"ai-voices": 400, "pocket-tts": 300, "live-voice": 700,
                "clip-voices": 2200, "voice-import": 1200, "voice-trainer": 7000}


def _why_words(why: str, failure: net.RelayFailure | None, module_id: str = "") -> str:
    """What a failed step's reason means, for the user (it goes into "Install failed:
    {error}. Press it again…", so no full stop), or "" with nothing useful to add."""
    if failure is not None:
        if failure.kind in ("off", "home", "proxy"):
            return failure.text.rstrip(".。")
        return _("couldn't connect to {host}: check your internet, or set a proxy in "
                 "Settings > Connection", host=failure.host)
    why = why.removeprefix("ensurepip-")   # (_pip_by_hand: the same reasons)
    if why in ("proxy", "network"):
        return _("the connection dropped: check your internet")
    if why in ("cert", "ssl"):
        return _("the secure connection failed: an antivirus, a firewall or your internet "
                 "provider may be in the way")
    if why in ("denied", "in-use"):
        return _("Windows refused a file: an antivirus may be blocking the add-on's folder")
    if why == "disk":
        if need := SPACE_NEEDED.get(module_id):
            return _("the disk is full: this add-on needs about {size} free to install",
                     size=_("{n} GB", n=need // 1000) if need % 1000 == 0 else
                     _("{n} MB", n=need))
        return _("The disk is full.").rstrip(".。")
    if why == "file-gone":
        return _("a file went missing during the install: an antivirus or a clean-up app "
                 "may have removed it")
    if why == "long-path":
        return _("the path to the add-on's folder is too long for Windows")
    return ""


# an error's class in what a step printed ("OSError: [Errno 22] ...", "...due to an
# OSError: [WinError 1920] ..."), and the Windows error or errno number with it
_ERROR_CLASS = re.compile(r"(?<![\w.])(?:[a-z_]\w*\.)*([A-Z]\w{0,40}?(?:Error|Exception))\b")
_ERROR_NUMBER = re.compile(r"\[(WinError|Errno) (\d{1,10})\]")


def _other_why(lines: Sequence[str], code: int | None) -> str:
    """A name for a failure _output_why called "other", from fixed parts only: the last
    error class it printed with its number (`OSError-errno-22`, `OSError-err-1920`), else
    how it ended (`exit-1`, `exit-3221225477` for a crash, `timed-out`). Never the text."""
    for line in reversed(lines):
        found = [c for c in _ERROR_CLASS.findall(line) if c != "WinError"]
        if found:
            name = found[-1]
            if m := _ERROR_NUMBER.search(line):
                name += f"-{'err' if m.group(1) == 'WinError' else 'errno'}-{m.group(2)}"
            return name
    return "timed-out" if code is None else f"exit-{code}"


LOW_DISK = 500_000_000   # less than this free is "-low-disk" in the count
# pip's words when a file it had just written wasn't there any more. A path too long can
# say the same, but pip adds a hint about that ("long-path"); a full disk never does
_GONE = re.compile(r"\[(?:Errno|WinError) 2\][^'\"]*(['\"])(?P<path>.+?)\1")


def _gone_why(lines: Sequence[str], module_dir: Path) -> str:
    """Which file was gone, for the count, in fixed words only: one in the temp folder
    (`file-gone-temp`), a program (`-program`, what an antivirus takes), another one of the
    add-on's (`-addon`) or somewhere else, and whether its drive was nearly full
    (`-low-disk`): people clean up then."""
    found = [m["path"] for line in lines if (m := _GONE.search(line))]
    path = found[-1].replace("\\\\", "\\").removeprefix("\\\\?\\") if found else ""

    def under(folder: str) -> bool:
        return os.path.normcase(path).startswith(os.path.normcase(folder) + os.sep)
    # (realpath, as pip does: %TEMP% can be spelled the short way, "LONGNA~1")
    kind = ("temp" if under(os.path.realpath(tempfile.gettempdir())) else
            "program" if path.lower().endswith(".exe") else
            "addon" if under(str(module_dir)) else "other")
    try:
        low = shutil.disk_usage(module_dir).free < LOW_DISK
    except OSError:
        low = False
    return f"file-gone-{kind}{'-low-disk' if low else ''}"


def _step_failed(info: ModuleInfo, argv: Sequence[str], word: str,
                 lines: Sequence[str], how: str, why: str, code: int | None = None):
    """Log a failed install step with the end of what it printed (the user's log is what
    a report carries), and count which step and why (_step_why; one it can't name says
    its error class or how it ended, _other_why). `code` is its exit code, None when it
    hung."""
    log.warning("install of %s %s at: %s (%s); it printed last:\n%s", info.id, how,
                argv, why, "\n".join(lines[-15:]) or "(nothing)")
    if why == "other":
        why = _other_why(lines, code)
    elif why == "file-gone":
        why = _gone_why(lines, info.path)
    from soundboard.core.reports import usage
    usage.failed("addon-step", usage.addon_tag(info.id), word, why)


def _long_paths(argv: list[str], venv: Path) -> list[str]:
    """A pip install step that can make files past Windows' 260 letters: PyTorch's licence
    files are 173 letters deep, so in the voice trainer's environment they didn't fit for
    anyone with a Windows name of 4 letters or more, and pip stopped with WinError 206.
    Same place, spelled so the limit doesn't count (winpath.long)."""
    if (os.name != "nt" or argv[1:4] != ["-m", "pip", "install"]
            or Path(argv[0]) != venv / "Scripts" / "python.exe"):
        return argv
    return [*argv, "--prefix", winpath.long(venv)]


def _pip_by_hand(venv: Path, cwd: Path, since: float) -> str:
    """venv says only that ensurepip "returned non-zero exit status 1", never what it
    printed. Run it again in the environment venv left: "" when pip went in this time,
    else why not (`ensurepip-denied`, `ensurepip-exit-1`)."""
    py = venv / "Scripts" / "python.exe"
    if not py.exists():
        return "ensurepip"
    try:
        code, last = _run_step([str(py), "-m", "ensurepip", "--upgrade", "--default-pip"],
                               cwd, lambda line: None)
    except OSError as e:
        log.warning("ensurepip in %s couldn't run: %s", venv, e)
        num = getattr(e, "winerror", None) or e.errno
        return f"ensurepip-err-{num}"
    if code == 0:
        return ""
    log.warning("ensurepip in %s failed (%s); it printed last:\n%s", venv, code,
                "\n".join(last[-15:]) or "(nothing)")
    why = _step_why(last, since)[0]
    return f"ensurepip-{_other_why(last, code) if why in ('other', 'ensurepip') else why}"


# add-ons of ours whose "download" step uses plain urllib, on a fixed GitHub or Hugging Face
# address (live-voice's library brings its own list of public roots)
_OWN_DOWNLOADS = ("ai-voices", "clip-voices", "voice-import", "voice-trainer")


def _run_step(argv: Sequence[str], cwd: Path, on_line: Callable[[str], object],
              public_roots: bool = False) -> tuple[int | None, list[str]]:
    """Run one install step, streaming its output to `on_line`: its exit code (None when
    it hung and was killed) and the end of what it printed. Raises OSError when it can't
    be started. `public_roots`: net.child_env's."""
    # pip & co. go online through the app's relay as "addons", so the
    # Connection setting holds and switching add-ons off stops them. Its Python writes
    # UTF-8, as it's read below: into a pipe it would use the PC's legacy code page and
    # die with UnicodeEncodeError on a path or name that page can't spell
    env = net.child_env(FEATURE, public_roots=public_roots)
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE,
                         env=env,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # a step that hangs (a stuck download, a prompt nobody sees) is killed, with
    # everything it started: a grandchild still holding the output pipe would
    # keep the read below waiting for ever
    job = _job_for(p)
    timed_out = threading.Event()

    def watchdog():
        timed_out.set()
        _kill_tree(p, job)

    last: deque[str] = deque(maxlen=40)   # the end of what it printed, for _step_failed
    timer = threading.Timer(INSTALL_STEP_TIMEOUT_S, watchdog)
    timer.daemon = True
    timer.start()
    try:
        assert p.stdout is not None   # stdout=PIPE
        for line in p.stdout:
            if line.strip():
                on_line(line.rstrip())
                last.append(line.rstrip())
        p.wait()
    finally:
        timer.cancel()
        if p.poll() is None:
            _kill_tree(p, job)
            p.wait()
        if job is not None:
            job.close()
    return None if timed_out.is_set() else p.returncode, list(last)


VENV_STEP = ["{base_python}", "-m", "venv", "{dir}/.venv"]   # how an add-on makes its own


def _keeps_venv(info: ModuleInfo) -> bool:
    """Can an update skip VENV_STEP and use the environment that's there? Making it again
    writes over a python.exe that may be running. Not when a later step needs the Python
    it was made from, or it doesn't work any more (then making it again repairs it)."""
    from soundboard.online.tools import pyget
    first, *rest = info.install_steps
    return (first == VENV_STEP and not any("{base_python}" in a for step in rest for a in step)
            and pyget.usable_venv(info.path / ".venv"))


def _install(info: ModuleInfo, on_line: Callable[[str], object],
             on_note: Callable[[str], object] | None = None, *, updating: bool = False) -> str:
    """Run the module's "install" steps (module.json), streaming their output to
    `on_line`; getting a Python for it first when the PC has no good one (pyget), whose
    progress goes to `on_note` (our own words, not a step's output) or else `on_line`.
    `updating` one that's set up keeps its environment when it can (_keeps_venv).
    Blocking: call from a worker thread. Returns "" on success, else why it didn't
    work, as one of usage.ADDON_FAILS."""
    if not info.install_steps:
        on_line(_("This add-on has no install steps."))
        return "step"
    if not net.allowed("addons"):
        on_line(net.off_message("addons"))
        return "off"
    from soundboard.online.network import netlog
    netlog.cause("addons", f"You installed or updated the {netlog.quoted(info.name)} "
                           "add-on")
    from soundboard.online.tools import pyget
    if info.broken:   # its Python is gone: a new environment, made from one that's there
        log.info("module %s: its environment's Python is gone; making it again", info.id)
        _rmtree(info.path / ".venv")
    steps = info.install_steps
    py = ""
    if updating and _keeps_venv(info):
        log.info("module %s: updating the environment it has", info.id)
        steps = steps[1:]   # (none of the rest uses `py`)
    else:
        try:
            py = pyget.for_module(info.path, on_note or on_line)
        except pyget.GetError as e:
            on_line(str(e))
            return "python"
    for step in steps:
        word = _step_word(step)
        for attempt in range(STEP_TRIES):
            argv = _long_paths([info._fill(a, py) for a in step], info.path / ".venv")
            on_line("> " + " ".join(argv[1:]))
            since = time.monotonic()
            try:
                code, last = _run_step(argv, info.path, on_line, public_roots=(
                    word == "download" and info.id in _OWN_DOWNLOADS))
            except OSError as e:
                on_line(_("couldn't run it: {error}", error=errors.plain(e)))
                return "run"
            if code is None:
                on_line(ngettext("stopped: it took over {n} minute. Check "
                                 "your internet connection and press it again.",
                                 "stopped: it took over {n} minutes. Check "
                                 "your internet connection and press it again.",
                                 INSTALL_STEP_TIMEOUT_S // 60))
                _step_failed(info, argv, word, last, "timed out", _step_why(last, since)[0])
                return "download-timeout" if word == "download" else "timeout"
            if code == 0:
                break
            why, failure = _step_why(last, since)
            if why == "other" and word == "pip" and any(_GONE.search(x) for x in last):
                why = "file-gone"
            if why in RETRY_WHY and attempt + 1 < STEP_TRIES:
                wait = STEP_RETRY_WAIT_S[min(attempt, len(STEP_RETRY_WAIT_S) - 1)]
                log.info("install of %s: %s failed (%s); trying again in %s s",
                         info.id, word, why, wait)
                on_line(_("trying again in {seconds} seconds…", seconds=wait))
                time.sleep(wait)
                continue
            if why == "ensurepip" and not (why := _pip_by_hand(info.path / ".venv",
                                                              info.path, since)):
                break
            if (why == "no-match" and word == "pip"
                    and pyget.get_instead(info.path, py, on_note or on_line)):
                _rmtree(info.path / ".venv")   # all of it again, with the Python it got
                return _install(info, on_line, on_note)
            on_line(_("failed (exit code {code})", code=code))
            _step_failed(info, argv, word, last, f"failed (exit code {code})", why, code)
            # the last line is what the toast shows
            if words := _why_words(why, failure, info.id):
                on_line(words)
            return word
        if word == "pip":   # before the next step imports what pip brought
            (info.path / ".venv" / CPP_RUNTIME_DONE).unlink(missing_ok=True)
            cpp_runtime(info.path / ".venv")
    log.info("installed module %s", info.id)
    return ""
