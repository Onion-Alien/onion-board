"""Build the native playback engine (native/engine/obengine.cpp + miniaudio) into
build/engine/obengine.dll (libobengine.so on Linux), with the same g++ as the mic effect and
the same version resource as obdsp.dll. `--fuzz` also builds the fuzz DLL (any undefined
behaviour a fault) and native/engine/fuzzhost.cpp, which scripts/buildtools/fuzz_engine.py
runs.

miniaudio is compiled in its own unit without our warning flags (it's vendored, unchanged).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "directmic"))
from build_directmic import find_gxx, find_windres, version, write_rc  # noqa: E402

SRC = ROOT / "native" / "engine"
OUT = ROOT / "build" / "engine"
WIN = sys.platform == "win32"
NAME = "obengine.dll" if WIN else "libobengine.so"
FUZZ_NAME = "obengine_fuzz.dll" if WIN else "libobengine_fuzz.so"
FLAGS = ["-O2", "-fno-exceptions", "-fno-rtti", "-std=c++17"]
OURS = ["-Wall", "-Wextra"]
LINK = (["-static", "-static-libgcc", "-static-libstdc++", "-Wl,--no-insert-timestamp"]
        if WIN else ["-fPIC", "-static-libgcc", "-static-libstdc++"])
LIBS = ["-lole32"] if WIN else ["-ldl", "-lpthread", "-lm"]
FUZZ = ["-g", "-fsanitize=undefined,float-cast-overflow", "-fsanitize-trap=all",
        "-fno-omit-frame-pointer"]


def _objects(gxx: str, tag: str, extra: list[str]) -> list[str] | int:
    """Compile both units; returns the object files, or a failing exit code."""
    objs = []
    for src, flags in (("miniaudio_impl.cpp", ["-w"]), ("obengine.cpp", OURS + extra)):
        obj = OUT / f"{Path(src).stem}{tag}.o"
        pic = [] if WIN else ["-fPIC"]
        r = subprocess.run([gxx, *FLAGS, *pic, *flags, "-c", "-o", str(obj), str(SRC / src)],
                           cwd=SRC)
        if r.returncode:
            return r.returncode
        objs.append(str(obj))
    return objs


def build(fuzz: bool = False) -> int:
    gxx = find_gxx()
    if not gxx:
        print("g++ not found: install MinGW-w64 (winget install BrechtSanders.WinLibs.POSIX.UCRT)"
              " or set MINGW_GXX", file=sys.stderr)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    res = []
    if WIN:
        windres = find_windres(gxx)
        if not windres:
            print("windres not found next to g++ (a full MinGW-w64 install has it)",
                  file=sys.stderr)
            return 1
        write_rc(OUT / "obengine.rc", version(), "obengine", "Onion Board playback engine")
        r = subprocess.run([windres, "-O", "coff", "-o", str(OUT / "obengine_res.o"),
                            str(OUT / "obengine.rc")], cwd=SRC)
        if r.returncode:
            return r.returncode
        res = [str(OUT / "obengine_res.o")]
    objs = _objects(gxx, "", [])
    if isinstance(objs, int):
        return objs
    jobs = [[gxx, *FLAGS, *LINK, "-s", "-shared", "-o", str(OUT / NAME), *objs, *res, *LIBS]]
    if fuzz:
        fobjs = _objects(gxx, "_fuzz", FUZZ)
        if isinstance(fobjs, int):
            return fobjs
        jobs.append([gxx, *FLAGS, *FUZZ, *LINK, "-shared", "-o", str(OUT / FUZZ_NAME), *fobjs,
                     *LIBS])
        if WIN:   # (the stress host is Windows-only, like the audio maths' one)
            jobs.append([gxx, *FLAGS, *OURS, *LINK, "-s", "-o", str(OUT / "fuzzhost.exe"),
                         str(SRC / "fuzzhost.cpp")])
    for cmd in jobs:
        r = subprocess.run(cmd, cwd=SRC)
        if r.returncode:
            return r.returncode
    print(f"built {OUT / NAME} ({(OUT / NAME).stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(build("--fuzz" in sys.argv))
