"""tools/buildtools/prune_build.py: what's cut from the PyInstaller output, on a fake tree
with a fake import table (no pefile, no real DLLs)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tools" / "buildtools"))
import prune_build as pb  # noqa: E402

# who imports whom, by file name (lower-case), standing in for the PE import table
IMPORTS = {
    "qtwidgets.pyd": ["qt6widgets.dll", "qt6core.dll"],
    "qtwebenginecore.pyd": ["qt6webenginecore.dll"],
    "qtquick.pyd": ["qt6quick.dll"],
    "qt6webenginecore.dll": ["qt6quick.dll", "qt6core.dll"],
    "qt6quick.dll": ["qt6qml.dll"],
    "qt6widgets.dll": ["qt6gui.dll", "qt6core.dll"],
    "qtwebengineprocess.exe": ["qt6webenginecore.dll"],
    "ffmpegmediaplugin.dll": ["avcodec-61.dll"],
    "avcodec-61.dll": ["avutil-59.dll"],
    "qpdf.dll": ["qt6pdf.dll"],
}


def fake_imports(path: Path) -> list[str]:
    return IMPORTS.get(path.name.lower(), [])


def make_tree(tmp_path: Path) -> Path:
    qt = tmp_path / "OnionBoard" / "_internal" / "PySide6"
    files = [
        "QtCore.pyd", "QtWidgets.pyd", "QtWebEngineCore.pyd", "QtQuick.pyd", "QtOpenGL.pyd",
        "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6WebEngineCore.dll", "Qt6Pdf.dll",
        "Qt6Quick.dll", "Qt6Qml.dll",
        "Qt6Charts.dll", "Qt63DRender.dll", "avcodec-61.dll", "avutil-59.dll", "swscale-8.dll",
        "opengl32sw.dll", "MSVCP140.dll", "QtWebEngineProcess.exe",
        "plugins/multimedia/ffmpegmediaplugin.dll",
        "plugins/platforms/qwindows.dll", "plugins/platforms/qoffscreen.dll",
        "plugins/platforms/qminimal.dll",
        "plugins/qmltooling/qmldbg_debugger.dll", "plugins/imageformats/qjpeg.dll",
        "plugins/imageformats/qpdf.dll", "plugins/tls/qschannelbackend.dll",
        "plugins/tls/qopensslbackend.dll",
        "qml/QtQuick/qmldir",
        "resources/qtwebengine_resources.pak", "resources/qtwebengine_resources.debug.pak",
        "resources/qtwebengine_devtools_resources.pak", "resources/icudtl.dat",
        "translations/qt_de.qm", "translations/qtwebengine_locales/en-US.pak",
        "translations/qtwebengine_locales/de.pak",
    ]
    for f in files:
        p = qt / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    (tmp_path / "OnionBoard" / "_internal" / "shiboken6").mkdir()
    return tmp_path / "OnionBoard"


def test_plan_keeps_what_is_reachable_and_drops_the_rest(tmp_path):
    app = make_tree(tmp_path)
    drop, problems = pb.plan(app, imports_of=fake_imports)
    assert problems == []
    names = {p.name for p in drop}
    # cut: unused Python modules, unreachable Qt DLLs, QML, the whole web engine (the
    # Radio tab's 3D globe used it up to 1.9.7), unused picture formats and TLS, extras
    assert {"QtQuick.pyd", "QtOpenGL.pyd", "QtWebEngineCore.pyd", "Qt6Charts.dll",
            "Qt63DRender.dll", "Qt6WebEngineCore.dll", "Qt6Quick.dll", "Qt6Qml.dll",
            "Qt6Pdf.dll", "QtWebEngineProcess.exe", "resources", "qtwebengine_locales",
            "swscale-8.dll", "opengl32sw.dll", "qml", "qmltooling", "qminimal.dll",
            "qpdf.dll", "qopensslbackend.dll", "qt_de.qm"} <= names
    # kept: everything the app imports, and what those import
    for keep in ("QtCore.pyd", "QtWidgets.pyd", "Qt6Widgets.dll", "Qt6Gui.dll",
                 "Qt6Core.dll", "avcodec-61.dll", "avutil-59.dll", "qwindows.dll",
                 "qoffscreen.dll", "ffmpegmediaplugin.dll", "qjpeg.dll",
                 "qschannelbackend.dll", "MSVCP140.dll"):
        assert keep not in names, keep


def test_only_the_portaudio_build_the_app_loads_stays(tmp_path):
    """sounddevice picks its PortAudio by the Python it runs in: the plain x64 build
    must stay; the 32-bit, ARM64 and macOS ones go, and so do the ASIO ones (only
    loaded with SD_ENABLE_ASIO, which the app never sets)."""
    import platform
    import sysconfig
    app = make_tree(tmp_path)
    pa = app / pb.PORTAUDIO
    pa.mkdir(parents=True)
    every = ("libportaudio64bit.dll", "libportaudio64bit-asio.dll", *pb.DROP_PORTAUDIO)
    for n in every:
        (pa / n).write_bytes(b"x")
    drop, _problems = pb.plan(app, imports_of=fake_imports)
    assert {p.name for p in drop if p.parent == pa} == set(pb.DROP_PORTAUDIO)
    # what sounddevice loads in this Python, by its own rule
    plat = sysconfig.get_platform()
    suffix = "arm64" if "arm64" in plat or "aarch64" in plat else platform.architecture()[0]
    assert f"libportaudio{suffix}.dll" not in pb.DROP_PORTAUDIO
    assert "libportaudio64bit-asio.dll" in pb.DROP_PORTAUDIO


def test_plan_reports_a_kept_file_that_would_lose_an_import(tmp_path):
    app = make_tree(tmp_path)
    # a DLL slated for removal by name that a kept module still needs
    bad = dict(IMPORTS, **{"qtwidgets.pyd": ["qt6widgets.dll", "opengl32sw.dll"]})
    _drop, problems = pb.plan(app, imports_of=lambda p: bad.get(p.name.lower(), []))
    assert problems and "opengl32sw.dll" in problems[0]


def test_scipys_openblas_goes_only_when_nothing_of_scipy_links_to_it(tmp_path):
    app = make_tree(tmp_path)
    blas = app / "_internal" / "scipy.libs" / "libscipy_openblas-1.dll"
    fft = app / "_internal" / "scipy" / "fft" / "pyduccfft.pyd"
    for p in (blas, fft):
        p.parent.mkdir(parents=True)
        p.write_bytes(b"x")
    assert blas in pb.plan(app, imports_of=fake_imports)[0]
    links = dict(IMPORTS, **{"pyduccfft.pyd": ["libscipy_openblas-1.dll"]})
    assert blas not in pb.plan(app, imports_of=lambda p: links.get(p.name.lower(), []))[0]


def test_main_dry_run_deletes_nothing(tmp_path, monkeypatch, capsys):
    app = make_tree(tmp_path)
    monkeypatch.setattr(pb, "_imports_pefile", fake_imports)
    assert pb.main([str(app), "--dry-run"]) == 0
    assert (app / "_internal" / "PySide6" / "qml").exists()
    assert "would free" in capsys.readouterr().out
    assert pb.main([str(app)]) == 0
    assert not (app / "_internal" / "PySide6" / "qml").exists()
    assert (app / "_internal" / "PySide6" / "Qt6Widgets.dll").exists()


def test_every_qt_module_the_app_imports_is_kept():
    """A PySide6 module imported anywhere in the app but missing from KEEP_MODULES
    is deleted from the build, and the frozen app can't start (the video window's
    QtMultimediaWidgets once failed the build's self-test this way)."""
    import re
    used = set()
    for f in [*(ROOT / "engine").rglob("*.py"), *(ROOT / "soundboard").rglob("*.py")]:
        used |= set(re.findall(r"PySide6\.(Qt\w+)", f.read_text(encoding="utf-8")))
    assert used - pb.KEEP_MODULES == set()


def test_the_app_never_imports_a_module_the_build_leaves_out():
    """build.ps1 leaves parts of scipy out of the built app (`--exclude-module`): an
    app module importing one works from source and fails with ModuleNotFoundError in
    the built app (Pong's sounds did, with scipy.signal). engine.dsp.dsp has the filters."""
    import ast
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent.parent
    excluded = set(re.findall(r"--exclude-module\s+(\S+)",
                              (root / "tools" / "build.ps1").read_text(encoding="utf-8")))
    assert "scipy.signal" in excluded
    bad = []
    for path in [*(root / "engine").rglob("*.py"), *(root / "soundboard").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            for name in names:
                if any(name == x or name.startswith(x + ".") for x in excluded):
                    bad.append(f"{path.relative_to(root)}:{node.lineno} {name}")
    assert not bad, bad


SCIPY_AS_BUILT = r"""
import runpy, sys
import numpy as np
left_out = tuple(sys.argv[1].split(","))

class LeftOut:   # what the built app does with a module build.ps1 excludes
    def find_spec(self, name, path=None, target=None):
        if any(name == x or name.startswith(x + ".") for x in left_out):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)

sys.meta_path.insert(0, LeftOut())
runpy.run_path(sys.argv[2])   # the runtime hook
import scipy.fft
import scipy.ndimage as nd
a = np.random.default_rng(0).standard_normal((60, 90)).astype(np.float32)
spectrum = scipy.fft.rfft2(a, (64, 96))
assert spectrum.dtype == np.complex64
np.testing.assert_allclose(spectrum, np.fft.rfft2(a, (64, 96)), atol=1e-3)
np.testing.assert_allclose(scipy.fft.irfft2(spectrum, (64, 96))[:60, :90], a, atol=1e-5)
assert scipy.fft.next_fast_len(997, real=True) == 1000
flat = np.full((20, 20), 3.0)
np.testing.assert_allclose(nd.gaussian_filter(flat, 2.0, mode="nearest"), 3.0)
np.testing.assert_allclose(nd.zoom(flat, 0.5, order=1, grid_mode=True, mode="nearest"), 3.0)
assert nd.binary_erosion(flat > 0).sum() == 18 * 18
np.testing.assert_allclose(nd.rotate(a, 90), np.rot90(a), atol=1e-5)   # cosdg and sindg
used = [m for m in sys.modules if m.startswith(("scipy.linalg", "scipy.special."))]
assert not used, used
"""


def test_the_scipy_parts_that_ship_work_without_the_ones_left_out():
    """The built app has no scipy.special or scipy.linalg (11 MB of the installer), which
    scipy.fft and scipy.ndimage import: rthook_scipy.py stands in. A scipy update that
    needs more of them fails here, not in someone's Triggers tab."""
    import os
    import re
    import subprocess
    build = (ROOT / "tools" / "build.ps1").read_text(encoding="utf-8")
    left_out = [m for m in re.findall(r"--exclude-module\s+(\S+)", build) if m.startswith("scipy.")]
    assert {"scipy.special", "scipy.linalg"} <= set(left_out)
    hook = re.search(r"--runtime-hook\s+(\S+)", build).group(1).replace("\\", os.sep)
    done = subprocess.run([sys.executable, "-c", SCIPY_AS_BUILT, ",".join(left_out),
                           str(ROOT / hook)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
