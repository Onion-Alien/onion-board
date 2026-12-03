"""Pack the optional Voice from a clip add-on for its GitHub release
(soundboard/addons/clipaddon.py).

    python scripts/buildtools/make_clip_voices_zip.py --model <model folder> [--out dist]

<model folder> is VoxShift's ONNX export of Seed-VC (`voxshift export-onnx`, the
whisper-small-bigvgan model: config.json, features.npz and five .onnx files).

Makes, in <out>/clip-voices/:
- ClipVoices-module.zip: one clip-voices/ folder with the add-on's code from
  modules/clip-voices and pack.json, which lists the model's chunks and files with
  their SHA-256. GitHub lists the zip's SHA-256, which the app checks before installing.
- whisper-small-bigvgan.part001 … : the model cut into 25 MB chunks. The add-on's
  install step (helper.py --download) fetches them from the same release, checks each
  against pack.json, joins them and checks every file again.

Upload all of them to the "clip-voices" release (title "Voice from a clip X.Y.Z").
"""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "modules" / "clip-voices"
TAG = "clip-voices"
BASE_URL = f"https://github.com/Onion-Alien/onion-board/releases/download/{TAG}/"
NAME = "whisper-small-bigvgan"
FILES = ("campplus.onnx", "config.json", "dit_step.onnx", "features.npz",
         "length_regulator.onnx", "vocoder.onnx", "whisper_encoder.onnx")
CHUNK = 25 << 20
SKIP_DIRS = {".venv", "__pycache__", "model", ".download", "model.new"}
SKIP_FILES = {"selftest.json"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def cut(model: Path, out: Path) -> dict:
    """The model's files, one after the other, cut into CHUNK-sized parts."""
    pack = {"name": NAME, "base_url": BASE_URL, "files": [], "chunks": []}
    part, fill, h = None, 0, None

    def close():
        nonlocal part
        if part is not None:
            part.close()
            pack["chunks"][-1].update(size=fill, sha256=h.hexdigest())
            part = None

    for name in FILES:
        p = model / name
        pack["files"].append({"path": name, "size": p.stat().st_size, "sha256": _sha256(p)})
        with open(p, "rb") as f:
            while block := f.read(1 << 20):
                while block:
                    if part is None:
                        cname = f"{NAME}.part{len(pack['chunks']) + 1:03d}"
                        pack["chunks"].append({"name": cname})
                        part, fill, h = open(out / cname, "wb"), 0, hashlib.sha256()
                    take = min(len(block), CHUNK - fill)
                    part.write(block[:take])
                    h.update(block[:take])
                    fill += take
                    block = block[take:]
                    if fill == CHUNK:
                        close()
    close()
    pack["total_size"] = sum(c["size"] for c in pack["chunks"])
    return pack


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    a = ap.parse_args()
    missing = [f for f in FILES if not (a.model / f).is_file()]
    if missing:
        raise SystemExit(f"{a.model} is missing {', '.join(missing)}")
    out = a.out / TAG
    out.mkdir(parents=True, exist_ok=True)
    pack = cut(a.model, out)
    z = out / "ClipVoices-module.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(SRC.rglob("*")):
            rel = f.relative_to(SRC)
            if (f.is_dir() or SKIP_DIRS & set(rel.parts) or f.suffix == ".pyc"
                    or f.name in SKIP_FILES or f.name == "pack.json"):
                continue
            zf.write(f, f"clip-voices/{rel.as_posix()}")
        zf.writestr("clip-voices/pack.json", json.dumps(pack, indent=1))
        zf.write(ROOT / "LICENSE", "clip-voices/LICENSE-GPL-3.0.txt")
    print(f"{z}  {z.stat().st_size / 1e3:.0f} KB  SHA-256 {_sha256(z)}")
    print(f"{len(pack['chunks'])} chunks, {pack['total_size'] / 1e6:.0f} MB, in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
