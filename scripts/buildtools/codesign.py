"""The files of a built app that code signing signs, out and back in again.

The release workflow (.github/workflows/release.yml) signs only Onion Board's own
programs, never the other projects' files it ships with (Python, Qt, QuickJS, RNNoise):

    python scripts/buildtools/codesign.py collect dist/OnionBoard build/tosign
        copies them, keeping their paths, into build/tosign (what goes to SignPath)
    python scripts/buildtools/codesign.py restore build/signed dist/OnionBoard
        puts the signed copies back, then redoes what was made from their bytes: each
        named helper's .pkg (a copy of OnionBoard.exe, scripts/buildtools/helper_exes.py),
        the mic helper's copy of the mic effect (engine/mic/michelper.py: the app
        only sets the effect up through a helper carrying the same DLL) and the mic
        helper's manifest (it refuses a build whose files don't match it).

Restoring unsigned files (the workflow before signing is set up) changes nothing, so the
same steps run on every build.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EFFECT = "_internal/directmic/obmic.dll"
HELPER_DIR = "_internal/michelper"
HELPER_EFFECT = f"{HELPER_DIR}/_internal/directmic/obmic.dll"


def own_files() -> list[str]:
    """Onion Board's own programs in a built app folder, relative to it."""
    sys.path.insert(0, str(ROOT))
    from soundboard.core.runtime.helperexe import HELPERS
    return (["OnionBoard.exe"]
            + [f"{stem}.exe" for stem, _ in HELPERS.values()]
            + [f"{HELPER_DIR}/obmichelper.exe", EFFECT, "_internal/dsp/obdsp.dll",
               "_internal/engine/obengine.dll"])


def collect(dist: Path, out: Path) -> int:
    if out.exists():
        shutil.rmtree(out)
    for rel in own_files():
        src = dist / rel
        if not src.is_file():
            print(f"missing {src}", file=sys.stderr)
            return 1
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out / rel)
    print(f"{len(own_files())} files to sign in {out}")
    return 0


def restore(signed: Path, dist: Path) -> int:
    sys.path.insert(0, str(ROOT))
    from soundboard.core.runtime.helperexe import HELPERS
    from engine.mic import michelper
    for rel in own_files():
        if not (signed / rel).is_file():
            print(f"no signed {rel} in {signed}", file=sys.stderr)
            return 1
    for rel in own_files():
        shutil.copyfile(signed / rel, dist / rel)
    for stem, _ in HELPERS.values():
        shutil.copyfile(dist / "OnionBoard.exe", dist / f"{stem}.pkg")
    if (dist / HELPER_EFFECT).is_file():
        shutil.copyfile(dist / EFFECT, dist / HELPER_EFFECT)
    michelper.write_manifest(dist / HELPER_DIR)
    if not michelper.verify_build(dist / HELPER_DIR):
        print("the mic helper doesn't match its new manifest", file=sys.stderr)
        return 1
    print(f"put {len(own_files())} signed files back in {dist}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "collect":
        return collect(Path(argv[1]), Path(argv[2]))
    if len(argv) == 3 and argv[0] == "restore":
        return restore(Path(argv[1]), Path(argv[2]))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
