"""The voice-import add-on: turns a beatrice-trainer checkpoint into an imported AI voice.

Run by the app's Import a model (soundboard/speech/aivoiceimport.py), never by hand:

    convert.py --download
        install step: fetch beatrice-trainer's model code (one file, pinned and checked)
    convert.py --ai-voices <the AI voices add-on's folder> --checkpoint <file> --out <folder>
        convert, with the AI voices add-on's own tools/import_model.py, so the model it
        writes is the one that add-on's version runs
    convert.py --download-rvc
        before the first RVC import: fetch what every RVC voice shares (rvc-shared/:
        ContentVec, the FCPE pitch tracker, RVC's model code), one zip from Onion Board's
        own release, checked against its SHA-256
    convert.py --rvc <model.pth | model.onnx> --out <folder> [--name NAME]
        turn an RVC voice model into one rvc.py runs (rvc_export.py), for sounds

Its own Python environment has torch (CPU only); the app never imports any of it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRAINER = HERE / "trainer"
# beatrice-trainer (MIT licence, Project Beatrice) at the commit the AI voices add-on's
# export is written for: the model code only (its training data and weights aren't needed:
# a trained checkpoint carries its own)
COMMIT = "f34836de014b86956096878aecb8d3b17feaaa0b"
BASE = f"https://huggingface.co/fierce-cats/beatrice-trainer/resolve/{COMMIT}/"
FILES = {
    "beatrice_trainer/__main__.py":
        "c191a4fabdb63730b749fc2fbbe27384223fc27862a06a0d9db713bdee688e83",
    "LICENSE": "bb2ecb37308bc53d3377ff6545dde1820a008ba9a81cb49015bc191ed8305732",
}
MAX_BYTES = 2 << 20


def ready() -> bool:
    return all(_ok(TRAINER / name, sha) for name, sha in FILES.items())


def _ok(path: Path, sha: str) -> bool:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == sha
    except OSError:
        return False


def download(on_line=print) -> int:
    """Fetch the model code into trainer/, each file checked against its SHA-256."""
    if ready():
        on_line("The model code is already here.")
        return 0
    import urllib.request
    on_line("Downloading the model code…")
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        got = {}
        for name, sha in FILES.items():
            try:
                # https_proxy (the app's relay) is honoured by urllib
                with urllib.request.urlopen(BASE + name, timeout=30) as r:
                    data = r.read(MAX_BYTES + 1)
            except OSError as e:
                on_line(f"Couldn't download the model code ({e}). If downloads are switched "
                        "off in Settings > Privacy & security, switch them on and try again.")
                return 1
            if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != sha:
                on_line("The download was damaged (its checksum is wrong); try again.")
                return 1
            part = Path(tmp) / name.replace("/", "_")
            part.write_bytes(data)
            got[name] = part
        for name, part in got.items():
            dest = TRAINER / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            part.replace(dest)
    on_line("Model code ready.")
    return 0


# ---------------------------------------------------------------- RVC
RVC_SHARED = HERE / "rvc-shared"
# ContentVec (MIT, lengyue233/content-vec-best), FCPE (MIT, torchfcpe 0.0.4) and RVC's
# model code (MIT, RVC-Project), packed by scripts/buildtools/make_rvc_shared_zip.py
RVC_URL = ("https://github.com/Onion-Alien/onion-board/releases/download/rvc-voices/"
           "rvc-shared.zip")
RVC_SHA = "44b44817f263d1b83ad3818c90f45814095bedd6cfda7d4f4d1caeb9e5822851"
RVC_BYTES = 233_210_631
RVC_MAX = 400 << 20
# what the zip holds (only these are taken out of it: no paths from the zip itself)
RVC_FILES = ("contentvec.graph.onnx", "contentvec.f16.npz", "fcpe.onnx", "fcpe.npz",
             "rvc_code/infer/module/models.py", "rvc_code/infer/module/attentions.py",
             "rvc_code/infer/module/commons.py", "rvc_code/infer/module/modules.py",
             "rvc_code/infer/module/transforms.py", "LICENSES.txt")
RVC_READY = ("contentvec.onnx", "fcpe.onnx", "fcpe.npz", "rvc_code/infer/module/models.py",
             "rvc_code/infer/module/attentions.py", "rvc_code/infer/module/commons.py",
             "rvc_code/infer/module/modules.py", "rvc_code/infer/module/transforms.py",
             "ready.json")


def rvc_ready() -> bool:
    if not all((RVC_SHARED / f).is_file() for f in RVC_READY):
        return False
    try:
        return json.loads((RVC_SHARED / "ready.json").read_text(encoding="utf-8")).get(
            "sha256") == RVC_SHA
    except (OSError, ValueError, AttributeError):
        return False


def _fill_weights(graph: Path, weights: Path, out: Path) -> None:
    """ContentVec comes as its graph plus its weights in half precision (half the
    download): put them back in, as full-precision numbers, the way the model was made."""
    import numpy as np
    import onnx
    from onnx import numpy_helper
    m = onnx.load(str(graph))
    known = {i.name for i in m.graph.initializer}
    with np.load(weights) as w:
        for name in w.files:
            if name in known:
                raise ValueError(f"{name} twice")
            m.graph.initializer.append(
                numpy_helper.from_array(w[name].astype(np.float32), name))
    onnx.checker.check_model(m)
    onnx.save(m, str(out))


def download_rvc(on_line=print) -> int:
    """Fetch rvc-shared.zip into rvc-shared/, checked against its SHA-256."""
    if rvc_ready():
        on_line("The RVC files are already here.")
        return 0
    import urllib.request
    on_line(f"Downloading the RVC files (about {RVC_BYTES / 1e6:.0f} MB)…")
    h = hashlib.sha256()
    got = 0
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        part = Path(tmp) / "rvc-shared.zip"
        try:
            # https_proxy (the app's relay) is honoured by urllib
            with urllib.request.urlopen(RVC_URL, timeout=30) as r, open(part, "wb") as f:
                last = 0.0
                while chunk := r.read(1 << 16):
                    got += len(chunk)
                    if got > RVC_MAX:
                        on_line("The download is far bigger than it should be; stopped.")
                        return 1
                    f.write(chunk)
                    h.update(chunk)
                    if time.monotonic() - last > 1.0:
                        last = time.monotonic()
                        on_line(f"RVC files: {min(99, got * 100 // RVC_BYTES)} %")
        except OSError as e:
            on_line(f"Couldn't download the RVC files ({e}). If downloads are switched "
                    "off in Settings > Privacy & security, switch them on and try again.")
            return 1
        if h.hexdigest() != RVC_SHA:
            on_line("The download was damaged (its checksum is wrong); try again.")
            return 1
        new = Path(tmp) / "rvc-shared"
        try:
            with zipfile.ZipFile(part) as z:
                names = set(z.namelist())
                if not set(RVC_FILES) <= names:
                    on_line("The download isn't the RVC files.")
                    return 1
                for name in RVC_FILES:
                    dest = new / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(z.read(name))
            part.unlink()
            on_line("Unpacking the RVC files…")
            _fill_weights(new / "contentvec.graph.onnx", new / "contentvec.f16.npz",
                          new / "contentvec.onnx")
            (new / "contentvec.graph.onnx").unlink()
            (new / "contentvec.f16.npz").unlink()
            (new / "ready.json").write_text(json.dumps({"sha256": RVC_SHA}), encoding="utf-8")
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            on_line(f"Couldn't unpack the RVC files ({e}).")
            return 1
        old = RVC_SHARED.with_name(RVC_SHARED.name + ".bak")
        if old.exists() and not RVC_SHARED.exists():
            old.replace(RVC_SHARED)
        if RVC_SHARED.exists():
            if old.exists():
                shutil.rmtree(old)
            RVC_SHARED.replace(old)
        try:
            new.replace(RVC_SHARED)
        except OSError:
            if old.exists() and not RVC_SHARED.exists():
                old.replace(RVC_SHARED)
            raise
    on_line("RVC files ready.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", action="store_true", help="fetch the model code and exit")
    ap.add_argument("--download-rvc", action="store_true", help="fetch the RVC files and exit")
    ap.add_argument("--rvc", type=Path, help="an RVC model (.pth or .onnx) to convert")
    ap.add_argument("--ai-voices", type=Path, help="the AI voices add-on's folder")
    a, rest = ap.parse_known_args(argv)
    if a.download:
        return download(lambda s: print(s, flush=True))
    if a.download_rvc:
        return download_rvc(lambda s: print(s, flush=True))
    if a.rvc:
        r = argparse.ArgumentParser()
        r.add_argument("--out", type=Path, required=True)
        r.add_argument("--name", default="")
        b = r.parse_args(rest)
        if not rvc_ready():
            print('{"error": "setup", "text": "the RVC files are missing"}', flush=True)
            return 1
        sys.path.insert(0, str(HERE))
        import rvc_export
        return rvc_export.main(a.rvc, b.out, b.name)
    tools = a.ai_voices / "tools" if a.ai_voices else None
    if tools is None or not (tools / "import_model.py").is_file():
        ap.error("--ai-voices must be an AI voices add-on with tools/import_model.py")
    if not ready():
        print('{"error": "setup", "text": "the model code is missing: install again"}',
              flush=True)
        return 1
    sys.path.insert(0, str(tools))
    import import_model
    return import_model.main([*rest, "--trainer", str(TRAINER)])


if __name__ == "__main__":
    sys.exit(main())
