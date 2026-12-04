"""The voice-import add-on: turns a beatrice-trainer checkpoint into an imported AI voice.

Run by the app's Import a model (soundboard/speech/aivoiceimport.py), never by hand:

    convert.py --download
        install step: fetch beatrice-trainer's model code (one file, pinned and checked)
    convert.py --ai-voices <the AI voices add-on's folder> --checkpoint <file> --out <folder>
        convert, with the AI voices add-on's own tools/import_model.py, so the model it
        writes is the one that add-on's version runs

Its own Python environment has torch (CPU only); the app never imports any of it.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", action="store_true", help="fetch the model code and exit")
    ap.add_argument("--ai-voices", type=Path, help="the AI voices add-on's folder")
    a, rest = ap.parse_known_args(argv)
    if a.download:
        return download(lambda s: print(s, flush=True))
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
