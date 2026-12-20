"""Build the "kokoro-voices" release: Kokoro (Apache 2.0) and its voices, re-hosted on
this project's GitHub page for the AI voices card's Computer voices
(soundboard/speech/voices/voicecatalog.py).

    python scripts/buildtools/make_kokoro_voices.py --python <ai-voices .venv python>
        [--out dist/kokoro-voices] [--list]

It takes the int8 export of Kokoro-82M v1.0 (onnx-community/Kokoro-82M-v1.0-ONNX at the
pinned REVISION: model_quantized.onnx, ~90 MB) and its voices, and the voices' grades
from hexgrad/Kokoro-82M's VOICES.md. Voices whose language the AI voices add-on's
reader can't sound out are left out (LANGUAGES: Japanese and Chinese need misaki's
own packages; espeak-ng alone makes them gibberish).

It writes into --out:
  kokoro-model.zip   kokoro.onnx, vocab.json (the sounds it knows) and LICENSE.txt
  <asset>.bin        a voice (510 x 256 float32), for every voice it keeps
  <asset>.mp3        a few seconds of it, read by the add-on's own reader.py (--python
                     is the add-on's Python, with Piper; ffmpeg makes the MP3)
and then catalog.json: the model's size and SHA-256 once, and every voice's key, name,
language, the espeak-ng voice its words are read with, quality, licence, and both its
files' size and SHA-256. Upload catalog.json first, then the rest:
    gh release upload kokoro-voices <out>/catalog.json && gh release upload kokoro-voices <out>/*
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = "onnx-community/Kokoro-82M-v1.0-ONNX"
REVISION = "1939ad2a8e416c0acfeecc08a694d14ef25f2231"
FILES = f"https://huggingface.co/{REPO}/resolve/{REVISION}/"
GRADES = ("https://huggingface.co/hexgrad/Kokoro-82M/resolve/"
          "f3ff3571791e39611d31c381e3a41a3af07b4987/VOICES.md")
READER = ROOT / "modules" / "ai-voices" / "reader.py"
TIMEOUT_S = 120
CATALOG_VERSION = 1

# a voice's first letter: its language, the espeak-ng voice that sounds it out, and a
# line for its sample. Japanese (j) and Chinese (z) aren't here: see above.
LANGUAGES = {
    "a": ("en-US", "English", "United States", "en-us",
          "Hello! This is how I sound. I can read out anything you type."),
    "b": ("en-GB", "English", "United Kingdom", "en-gb-x-rp",
          "Hello! This is how I sound. I can read out anything you type."),
    "e": ("es-ES", "Spanish", "Spain", "es",
          "¡Hola! Así es como sueno. Puedo leer en voz alta todo lo que escribas."),
    "f": ("fr-FR", "French", "France", "fr",
          "Bonjour ! Voici ma voix. Je peux lire tout ce que tu écris."),
    "h": ("hi-IN", "Hindi", "India", "hi",
          "नमस्ते! मेरी आवाज़ ऐसी है। आप जो भी लिखें, मैं पढ़ कर सुना सकती हूँ।"),
    "i": ("it-IT", "Italian", "Italy", "it",
          "Ciao! Ecco come suono. Posso leggere ad alta voce tutto quello che scrivi."),
    "p": ("pt-BR", "Portuguese", "Brazil", "pt-br",
          "Olá! Esta é a minha voz. Posso ler em voz alta tudo o que você escrever."),
}
# voices whose own training data has another licence than the model's
LICENCES = {"ff_siwis": "CC BY"}     # the SIWIS French speech data
# VOICES.md's overall grade -> the app's quality words
QUALITY = (("A", "high"), ("B", "high"), ("C", "medium"), ("D", "low"), ("F", "low"))
LICENSE_TEXT = """Kokoro-82M v1.0 (hexgrad/Kokoro-82M), int8 ONNX export by onnx-community
(onnx-community/Kokoro-82M-v1.0-ONNX), and its voices: Apache License 2.0,
https://www.apache.org/licenses/LICENSE-2.0

The ff_siwis voice was trained on the SIWIS French Speech Synthesis Database
(https://datashare.ed.ac.uk/handle/10283/2353), CC BY 4.0.

Re-hosted unchanged by Onion Board for its Computer voices; vocab.json is the model's
tokenizer.json vocabulary.
"""


def get(url: str, tries: int = 3) -> bytes:
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT_S) as r:
                return r.read()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))
    raise AssertionError


def grades(md: str) -> dict[str, str]:
    """{voice: overall grade} from VOICES.md's tables (a voice with none: "")."""
    out = {}
    for line in md.splitlines():
        cells = [c.strip().strip("*").replace("\\_", "_") for c in line.split("|")[1:-1]]
        if cells and re.fullmatch(r"[a-z]{2}_[a-z]+", cells[0]):
            graded = [c for c in cells if re.fullmatch(r"[A-F][+-]?", c.strip("*"))]
            out[cells[0]] = graded[-1].strip("*") if graded else ""
    return out


def quality(grade: str) -> str:
    return next((q for g, q in QUALITY if grade.startswith(g)), "medium")


def asset(name: str) -> str:
    return "kokoro-" + name


def sha(data: bytes) -> dict:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def kept_voices(names: list[str], graded: dict[str, str]) -> list[str]:
    return [n for n in names if n[0] in LANGUAGES and n in graded and n[1] in "fm"]


def sample(python: str, voice_dir: Path, text: str, out: Path) -> bytes:
    """The voice reading `text`, as an MP3, by the add-on's own reader."""
    wav = voice_dir / "sample.wav"
    subprocess.run([python, str(READER), "--say", text, "--model", str(voice_dir / "voice.bin"),
                    "--out", str(wav)], check=True, timeout=300,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-b:a", "64k",
                    str(out)], check=True, timeout=120,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.read_bytes()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", help="the AI voices add-on's Python (it has Piper)")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "kokoro-voices")
    ap.add_argument("--list", action="store_true", help="only print what it would keep")
    a = ap.parse_args()
    info = json.loads(get(f"https://huggingface.co/api/models/{REPO}/revision/{REVISION}"))
    names = sorted(Path(s["rfilename"]).stem for s in info["siblings"]
                   if s["rfilename"].startswith("voices/") and s["rfilename"].endswith(".bin"))
    graded = grades(get(GRADES).decode("utf-8"))
    keep = kept_voices(names, graded)
    left = sorted(set(names) - set(keep))
    print(f"keeping {len(keep)} of {len(names)} voices; left out: {', '.join(left)}")
    if a.list:
        for n in keep:
            print(f"  {n:16} {LANGUAGES[n[0]][0]:6} grade {graded[n] or '-':3} "
                  f"{LICENCES.get(n, 'Apache 2.0')}")
        return 0
    if not a.python or not shutil.which("ffmpeg"):
        ap.error("--python (the AI voices add-on's Python) and ffmpeg are needed")
    out = a.out
    out.mkdir(parents=True, exist_ok=True)
    zpath = out / "kokoro-model.zip"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        model = work / "kokoro" / "model"
        model.mkdir(parents=True)
        (model / "kokoro.onnx").write_bytes(get(FILES + "onnx/model_quantized.onnx"))
        vocab = json.loads(get(FILES + "tokenizer.json"))["model"]["vocab"]
        (model / "vocab.json").write_text(json.dumps(vocab, ensure_ascii=False),
                                          encoding="utf-8")
        (model / "LICENSE.txt").write_text(LICENSE_TEXT, encoding="utf-8")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
            for f in ("kokoro.onnx", "vocab.json", "LICENSE.txt"):
                z.write(model / f, f)
        voices = []
        for n in keep:
            code, lang_name, country, espeak, line = LANGUAGES[n[0]]
            if n[1] == "m":   # Hindi says who's speaking: "I can" for a man
                line = line.replace("सकती", "सकता")
            data = get(FILES + f"voices/{n}.bin")
            if not data or len(data) % (256 * 4):
                raise SystemExit(f"{n}.bin isn't a voice ({len(data)} bytes)")
            d = work / "kokoro" / asset(n)
            d.mkdir()
            (d / "voice.bin").write_bytes(data)
            (d / "about.json").write_text(json.dumps({"espeak": espeak}), encoding="utf-8")
            (out / f"{asset(n)}.bin").write_bytes(data)
            mp3 = sample(a.python, d, line, out / f"{asset(n)}.mp3")
            voices.append({
                "key": asset(n), "asset": asset(n), "name": n[3:].capitalize(),
                "language": code, "language_name": lang_name, "country": country,
                "espeak": espeak, "quality": quality(graded[n]), "speakers": 1,
                "licence": LICENCES.get(n, "Apache 2.0"), "file": sha(data),
                "sample": sha(mp3)})
            print(f"  {n}: {len(mp3) // 1000} KB sample", flush=True)
    catalog = {"version": CATALOG_VERSION, "source": f"{REPO}@{REVISION}",
               "model": sha(zpath.read_bytes()), "voices": voices}
    (out / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    total = sum(f.stat().st_size for f in out.iterdir())
    print(f"{len(voices)} voices, {total / 1e6:.0f} MB in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
