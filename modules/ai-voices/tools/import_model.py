"""Turn a voice you trained with beatrice-trainer into a model this add-on can run.

    python import_model.py --checkpoint checkpoint_<name>.pt.gz --out <folder>
                           [--info beatrice_paraphernalia_<name>.toml] [--trainer <checkout>]

Run by the app's Import a model (with the voice-import add-on's Python: it needs torch),
never inside the app. Writes into --out what helper.py loads for an imported voice:

    stream.onnx, stream4.onnx  the streaming converter, 20 ms and 40 ms a call
    speaker.onnx, voices.npz   its speakers (a trained model has one or a few)
    voice.json                 {"speakers": [{"index", "name", "pitch_hz"}], "format"}

The names and each voice's own pitch come from the paraphernalia .toml the trainer writes
beside the checkpoint (found by itself when it's there): without it a voice is named
after the file and has no pitch of its own, so Match the voice leaves your pitch alone.

Prints one JSON object a line: {"step": "load" | "stream" | "light" | "voices"} as it
goes, then {"done": voice.json} or {"error": why, "text": details}, why one of
"unsafe" (the file holds code, not just weights: refused), "not-beatrice", "version"
(made with a beatrice-trainer this can't read), "memory", "bad-file".
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def say(**obj) -> None:
    print(json.dumps(obj), flush=True)


def info_for(checkpoint: Path) -> Path | None:
    """The paraphernalia .toml the trainer wrote beside `checkpoint_<name>.pt.gz`."""
    m = re.fullmatch(r"checkpoint_(.+)\.pt\.gz", checkpoint.name)
    if not m:
        return None
    name = m.group(1)
    for d in sorted(checkpoint.parent.glob(f"paraphernalia_{glob_escape(name)}*")):
        f = d / f"beatrice_paraphernalia_{name}.toml"
        if f.is_file():
            return f
    return None


def glob_escape(s: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", s)


def midi_hz(note: float) -> float:
    return 440.0 * 2.0 ** ((float(note) - 69.0) / 12.0)


def speakers(n: int, info: Path | None, fallback: str) -> list[dict]:
    """A name and own pitch for each of the model's `n` speakers."""
    voices: dict = {}
    if info is not None:
        try:
            voices = tomllib.loads(info.read_text(encoding="utf-8")).get("voice", {}) or {}
        except (OSError, ValueError):
            voices = {}
    out = []
    for i in range(n):
        v = voices.get(str(i), {}) if isinstance(voices, dict) else {}
        name = " ".join(str(v.get("name", "") or "").split())[:40] if isinstance(v, dict) else ""
        pitch = v.get("average_pitch") if isinstance(v, dict) else None
        hz = (round(midi_hz(pitch), 1)
              if isinstance(pitch, (int, float)) and math.isfinite(pitch) and 20 < pitch < 100
              else 0.0)
        out.append({"index": i,
                    "name": name or (fallback if n == 1 else f"{fallback} {i + 1}"),
                    "pitch_hz": hz})
    return out


def why(e: BaseException) -> str:
    text = str(e)
    if isinstance(e, MemoryError) or "not enough memory" in text.lower():
        return "memory"
    if "Weights only load failed" in text or "UnpicklingError" in type(e).__name__:
        return "unsafe"
    if type(e).__name__ == "NotBeatrice":
        return "not-beatrice"
    if "state_dict" in text or "size mismatch" in text or "Missing key" in text:
        return "version"
    return "bad-file"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--info", type=Path, help="the paraphernalia .toml (found by itself)")
    ap.add_argument("--trainer", type=Path, help="the beatrice-trainer checkout")
    ap.add_argument("--name", default="", help="the name for a voice the .toml doesn't name")
    a = ap.parse_args(argv)
    if a.trainer:
        os.environ["BEATRICE_TRAINER"] = str(a.trainer)
    sys.path.insert(0, str(HERE))
    say(step="load")
    try:
        import torch
        from export_model import export_stream, prepare, write_voices
        torch.set_num_threads(max(1, min(4, (os.cpu_count() or 2) // 2)))
        net = prepare(a.checkpoint)
    except SystemExit as e:          # beatrice.py: no trainer checkout
        say(error="setup", text=str(e))
        return 1
    except Exception as e:  # noqa: BLE001
        say(error=why(e), text=f"{type(e).__name__}: {e}"[:400])
        return 1
    try:
        a.out.mkdir(parents=True, exist_ok=True)
        say(step="stream")
        export_stream(net, a.out, 2)
        say(step="light")
        export_stream(net, a.out, 4)
        say(step="voices")
        write_voices(net, a.out)
        n = int(net.embed_speaker.weight.shape[0])
        fallback = " ".join((a.name or "").split())[:40] or "My voice"
        meta = {"speakers": speakers(n, a.info or info_for(a.checkpoint), fallback),
                "format": "beatrice2"}
        (a.out / "voice.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        say(error=why(e), text=f"{type(e).__name__}: {e}"[:400])
        return 1
    say(done=meta)
    return 0


if __name__ == "__main__":
    sys.exit(main())
