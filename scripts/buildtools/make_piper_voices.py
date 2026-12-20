"""Build the "piper-voices" release: the Piper voices anyone may pass on, re-hosted on
this project's GitHub page for the AI voices card's Computer voices
(soundboard/speech/voices/voicecatalog.py).

    python scripts/buildtools/make_piper_voices.py [--out dist/piper-voices] [--list]

It reads rhasspy/piper-voices (voices.json and every voice's MODEL_CARD, at the pinned
REVISION) and keeps a voice only when every licence its card names is one we can pass
on (CC0, public domain, CC BY, CC BY-SA, MIT, Apache 2.0, the CMU licence) and it wasn't
fine-tuned from a voice whose licence we can't (BAD_BASES: research-only or
non-commercial data). Anything else - non-commercial, no-derivatives, "see URL",
unknown - is left out. --list only prints what it would keep and why the rest went.

For each voice it keeps, it writes into --out:
  <asset>.zip   voice.onnx, voice.onnx.json and MODEL_CARD.txt (its licence and
                credits), each checked against voices.json's MD5 first
  <asset>.mp3   a few seconds of it (rhasspy/piper-samples), for Hear it
(<asset> is the voice's key in plain ASCII: GitHub renames other file names).
and then catalog.json: every voice's key, name, language, quality, speakers, licence,
and both files' size and SHA-256 (the app checks each download against it; GitHub's
own SHA-256 for catalog.json is what the app checks catalog.json against).
Upload catalog.json first, then the rest, to the "piper-voices" release:
    gh release upload piper-voices <out>/catalog.json && gh release upload piper-voices <out>/*
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = "rhasspy/piper-voices"
REVISION = "main"
FILES = f"https://huggingface.co/{REPO}/resolve/{REVISION}/"
SAMPLES = "https://rhasspy.github.io/piper-samples/samples/"
TIMEOUT_S = 60
CATALOG_VERSION = 1

# licences we can pass on, as cards write them (lower case)
GOOD = (
    (r"\bcc0\b|public domain|creativecommons\.org/publicdomain", "CC0"),
    (r"by-sa|by sa|sharealike|share-alike", "CC BY-SA"),
    (r"cc[- ]?by\b|creative commons attribution|attribution \d|creativecommons\.org/licenses/by/",
     "CC BY"),
    (r"\bmit\b", "MIT"),
    (r"apache", "Apache 2.0"),
    (r"\bcmu license\b", "CMU"),
)
# anything here means we can't (checked before GOOD)
BAD = r"\bnc\b|by-nc|non-?commercial|\bnd\b|by-nd|no-?deriv|all rights reserved|research|" \
      r"unknown|see url|see dataset|see license|without a licen[cs]e|no licen[cs]e|" \
      r"\bnone\b|openrail|gpl"
# voices others were fine-tuned from whose data isn't free to pass on
BAD_BASES = r"lessac|ryan\b|\bamy\b|irina|danny|kusal"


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


def quote(path: str) -> str:
    return urllib.parse.quote(path, safe="/")


def licences(card: str) -> list[str]:
    """Every licence line the card names (`License: …`, a front matter `license: …`)."""
    return [m.strip() for m in re.findall(r"^\W*licen[cs]e\W*:?\**\s*(.+)$", card, re.I | re.M)
            if m.strip()]


def judge(card: str) -> tuple[str, str]:
    """(short licence name, "") for a voice we can pass on, else ("", why not)."""
    lines = licences(card)
    if not lines:
        return "", "no licence on its card"
    names = []
    for line in lines:
        low = line.lower()
        if re.search(BAD, low):
            return "", f"licence: {line[:70]}"
        name = next((n for pat, n in GOOD if re.search(pat, low)), "")
        if not name:
            return "", f"licence not known: {line[:70]}"
        names.append(name)
    base = re.search(r"fine-?tun\w*\s+(?:from|on)\s+([^\n]*)", card, re.I)
    if base and re.search(BAD_BASES, base.group(1), re.I):
        return "", f"fine-tuned from {base.group(1)[:50]}"
    # the strictest one says what applies (share-alike over attribution over none)
    for n in ("CC BY-SA", "CC BY", "Apache 2.0", "MIT", "CMU", "CC0"):
        if n in names:
            return n, ""
    return names[0], ""


def card_of(voice: dict) -> str:
    path = next((p for p in voice["files"] if p.endswith("MODEL_CARD")), "")
    return get(FILES + quote(path)).decode("utf-8", "replace") if path else ""


def asset(key: str) -> str:
    """A voice's file name on GitHub, which turns anything but ASCII letters, digits,
    "-", "_" and "." into dots ("tugão" -> "tugao")."""
    plain = unicodedata.normalize("NFKD", key).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_.-]", "_", plain)


def zip_name(path: str) -> str:
    """The same names in every voice's zip, so the app needn't know the voice's key."""
    if path.endswith(".onnx.json"):
        return "voice.onnx.json"
    if path.endswith(".onnx"):
        return "voice.onnx"
    return "MODEL_CARD.txt"


def build(key: str, voice: dict, out: Path) -> dict:
    """One voice's zip and sample in `out` (kept from an earlier run when both are
    there); its catalog entry's files."""
    zpath, spath = out / f"{asset(key)}.zip", out / f"{asset(key)}.mp3"
    if not (zpath.is_file() and spath.is_file()):
        part = zpath.with_suffix(".part")
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as zf:
            for path, meta in sorted(voice["files"].items()):
                data = get(FILES + quote(path))
                if hashlib.md5(data).hexdigest() != meta["md5_digest"]:   # noqa: S324 - theirs
                    raise ValueError(f"{path}: MD5 doesn't match voices.json")
                zf.writestr(zip_name(path), data)
        lang = voice["language"]
        spath.write_bytes(get(SAMPLES + quote(f"{lang['family']}/{lang['code']}/"
                                              f"{voice['name']}/{voice['quality']}/speaker_0.mp3")))
        part.replace(zpath)
    sample = spath.read_bytes()
    z = zpath.read_bytes()
    return {"zip": {"size": len(z), "sha256": hashlib.sha256(z).hexdigest()},
            "sample": {"size": len(sample), "sha256": hashlib.sha256(sample).hexdigest()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "piper-voices")
    ap.add_argument("--list", action="store_true", help="only say what it would keep")
    a = ap.parse_args()
    voices = json.loads(get(FILES + "voices.json"))
    with cf.ThreadPoolExecutor(8) as ex:
        cards = dict(zip(voices, ex.map(lambda k: card_of(voices[k]), voices)))
    keep, dropped = {}, []
    for key in sorted(voices):
        lic, why = judge(cards[key])
        if lic:
            keep[key] = lic
        else:
            dropped.append((key, why))
    for key, why in dropped:
        print(f"  left out {key}: {why}")
    size = sum(m["size_bytes"] for k in keep for p, m in voices[k]["files"].items()
               if p.endswith(".onnx"))
    langs = {voices[k]["language"]["family"] for k in keep}
    print(f"{len(keep)} of {len(voices)} voices kept, {len(langs)} languages, "
          f"{size / 1e9:.2f} GB")
    if a.list:
        return 0
    a.out.mkdir(parents=True, exist_ok=True)
    entries = []
    with cf.ThreadPoolExecutor(4) as ex:
        futs = {k: ex.submit(build, k, voices[k], a.out) for k in keep}
        for k, f in futs.items():
            v, lang = voices[k], voices[k]["language"]
            files = f.result()
            print(f"  {k}: {files['zip']['size'] / 1e6:.0f} MB", flush=True)
            entries.append({
                "key": k, "asset": asset(k), "name": v["name"].replace("_", " ").title(),
                "language": lang["code"].replace("_", "-"),
                "language_name": lang["name_english"], "country": lang["country_english"],
                "quality": v["quality"], "speakers": int(v.get("num_speakers") or 1),
                "licence": keep[k], **files})
    catalog = {"version": CATALOG_VERSION, "source": f"https://huggingface.co/{REPO}",
               "voices": entries}
    (a.out / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
    print(f"wrote {len(entries)} voices to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
