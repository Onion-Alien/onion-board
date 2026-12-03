"""Pack the optional voice trainer add-on for its GitHub release
(soundboard/addons/traineraddon.py).

    python scripts/buildtools/make_voice_trainer_zip.py
        --trainer <beatrice-trainer checkout, with its LFS files> [--out dist]

Makes two files for the "voice-trainer" release:

- BeatriceTrainer.zip: the trainer at the commit modules/voice-trainer/trainer.json
  names (its code, licence, default config and assets: pretrained weights, the noise
  and room sounds it trains with). Its size and SHA-256 go into trainer.json, which
  the add-on's install checks the download against (train.py --download).
- VoiceTrainer-module.zip: one voice-trainer/ folder, the add-on's code from
  modules/voice-trainer (with the trainer.json just written) plus the AI voices
  add-on's export tools in voice-trainer/tools/. GitHub lists its SHA-256, which the
  app checks before installing it.

Commit the trainer.json it wrote along with the release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "modules" / "voice-trainer"
TOOLS = ROOT / "modules" / "ai-voices" / "tools"
TRAINER_ZIP = "BeatriceTrainer.zip"
MODULE_ZIP = "VoiceTrainer-module.zip"
URL = ("https://github.com/Onion-Alien/onion-board/releases/download/voice-trainer/"
       + TRAINER_ZIP)
TRAINER_KEEP = ("LICENSE", "README.md", "pyproject.toml", "beatrice_trainer", "assets")
SKIP_DIRS = {".venv", "__pycache__", "beatrice-trainer", "tools"}
PRETRAINED = ("104_3_checkpoint_00300000.pt", "122_checkpoint_03000000.pt",
              "151_checkpoint_libritts_r_200_02750000.pt.gz")


def _deterministic(zf: zipfile.ZipFile, path: Path, name: str) -> None:
    """The same bytes every time: a fixed date, so the SHA-256 only follows the files."""
    info = zipfile.ZipInfo(name, (2024, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, path.read_bytes())


def pack_trainer(trainer: Path, out: Path, commit: str) -> dict:
    head = subprocess.run(["git", "-C", str(trainer), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    if head != commit:
        raise SystemExit(f"{trainer} is at {head}, trainer.json names {commit}")
    for f in PRETRAINED:
        p = trainer / "assets" / "pretrained" / f
        if not p.is_file() or p.stat().st_size < 1_000_000:
            raise SystemExit(f"{p} is missing or an LFS pointer: run `git lfs pull` there")
    z = out / TRAINER_ZIP
    with zipfile.ZipFile(z, "w") as zf:
        for top in TRAINER_KEEP:
            base = trainer / top
            files = [base] if base.is_file() else sorted(f for f in base.rglob("*") if f.is_file())
            for f in files:
                rel = f.relative_to(trainer)
                if "__pycache__" not in rel.parts:
                    _deterministic(zf, f, rel.as_posix())
    data = z.read_bytes()
    return {"url": URL, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def pack_module(out: Path) -> Path:
    z = out / MODULE_ZIP
    with zipfile.ZipFile(z, "w") as zf:
        for f in sorted(SRC.rglob("*")):
            rel = f.relative_to(SRC)
            if f.is_dir() or SKIP_DIRS & set(rel.parts) or f.suffix == ".pyc":
                continue
            _deterministic(zf, f, f"voice-trainer/{rel.as_posix()}")
        for f in sorted(TOOLS.glob("*.py")):
            _deterministic(zf, f, f"voice-trainer/tools/{f.name}")
    return z


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trainer", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    spec_path = SRC / "trainer.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec.update(pack_trainer(a.trainer, a.out, spec["commit"]))
    spec_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{a.out / TRAINER_ZIP}  {spec['bytes'] / 1e6:.1f} MB  SHA-256 {spec['sha256']}")
    z = pack_module(a.out)
    data = z.read_bytes()
    print(f"{z}  {len(data) / 1e6:.2f} MB  SHA-256 {hashlib.sha256(data).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
