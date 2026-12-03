"""Pack the optional Pocket TTS add-on for its GitHub release (soundboard/addons/pockettts.py).

    python scripts/buildtools/make_pocket_tts_zip.py [--cache <folder>] [--out dist]

PocketTts-module.zip holds one pocket-tts/ folder: the add-on's code from
modules/pocket-tts plus the model in pocket-tts/model/: the english_2026-04 files of
the KevinAHM/pocket-tts-onnx export of Kyutai's Pocket TTS (CC BY 4.0), downloaded at
a pinned revision and kept only if each matches the SHA-256 pinned here. Upload it to
the "pocket-tts" release; GitHub lists its SHA-256, which the app checks before
installing it.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "modules" / "pocket-tts"
REPO = "KevinAHM/pocket-tts-onnx"
REVISION = "58a6d00cf13d239b6748cb0769f35c580a8f606c"
FOLDER = "onnx/english_2026-04"
FILES = {   # name: SHA-256
    "bundle.json": "bab643150f437f37df080a710520ff39ed9ebd9a339f8ebdc739f7eddfc28b3f",
    "tokenizer.model": "d461765ae179566678c93091c5fa6f2984c31bbe990bf1aa62d92c64d91bc3f6",
    "bos_before_voice.npy": "f46edf4f7007b7ba4ea58831f49d003e59e167b4641c44bb3addfe9231a780b1",
    "text_conditioner.onnx": "4ecee995fb69f85c7a7493d11f7b5ee15d9950facc7ab3f5c9c49ef1e03847bb",
    "flow_lm_main_int8.onnx": "f9bd8106b79a0192c1c43399ab938fb24900a95c1c599870d75a884e99000116",
    "flow_lm_flow_int8.onnx": "3dd781ee5abee9e195320bf0106bebd6372a852b3b36352524ee78b40554635d",
    "mimi_decoder_int8.onnx": "3630450a3297a101792a6ac66619ebc70ab916b265e6220c2afaef8b1673f925",
    "mimi_encoder.onnx": "853e2ca623b8782d94c3745ec6133bfdff7ce33d9b11128bd29ea03f28d76e3d",
}
SKIP_DIRS = {".venv", "__pycache__", "model"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(name: str, cache: Path) -> Path:
    """One model file, from the cache when it's there and right, else downloaded."""
    dest = cache / name
    if dest.is_file() and sha256(dest) == FILES[name]:
        return dest
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{FOLDER}/{name}"
    print(f"downloading {name}")
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as r, part.open("wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    got = sha256(part)
    if got != FILES[name]:
        part.unlink()
        raise SystemExit(f"{name}: SHA-256 {got} isn't the pinned {FILES[name]}")
    part.replace(dest)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=ROOT / "dist" / "pocket-tts-model")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    a = ap.parse_args()
    a.cache.mkdir(parents=True, exist_ok=True)
    model = {name: fetch(name, a.cache) for name in FILES}
    a.out.mkdir(parents=True, exist_ok=True)
    z = a.out / "PocketTts-module.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(SRC.rglob("*")):
            rel = f.relative_to(SRC)
            if f.is_dir() or SKIP_DIRS & set(rel.parts) or f.suffix == ".pyc":
                continue
            zf.write(f, f"pocket-tts/{rel.as_posix()}")
        for name, path in model.items():
            zf.write(path, f"pocket-tts/model/{name}")
    print(f"{z}  {z.stat().st_size / 1e6:.1f} MB  SHA-256 {sha256(z)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
