"""Reads text out loud with a Piper voice (the voice a language speaks in, or one
downloaded from the app's Computer voices list) or a Kokoro voice.

The AI voices turn sound into another voice, so a translated line (text) has to be
read out first. The app starts this once (`{python} reader.py`, in this add-on's own
Python) and keeps it running; one line at a time on stdin, one answer on stdout:

    {"text": "...", "model": "<voice>.onnx", "out": "<file>.wav", "speed": 1.0}
    -> {"ok": true}  or  {"error": "why"}

The first line is {"ready": true} once Piper is loaded (or {"error": ...} if it
can't be). A voice stays loaded after its first line (the last few are kept), so the
next line in that language starts at once.

A "model" ending in .bin is a Kokoro voice (one of the app's Computer voices): its
folder has about.json ({"espeak": "en-us", ...}) and the Kokoro model it needs is in
../model/ (kokoro.onnx, vocab.json). Its text is turned into sounds by the espeak-ng
that comes with Piper, so Kokoro needs no package of its own.

    reader.py --say "text" --model x.onnx --out y.wav   one line, for a quick check
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import wave
from collections import OrderedDict
from pathlib import Path

log = logging.getLogger("ai-voices-reader")
KEEP = 3            # voices kept loaded (one is ~60 MB of memory)
KOKORO_RATE = 24000
KOKORO_MAX = 400    # sounds per Kokoro run: it takes 510, and rushes near the end

# espeak-ng's sounds as the ones Kokoro was trained on (misaki's espeak.py, Apache 2.0):
# English, then every other language (its two-letter sounds were tied in misaki's
# espeak; Piper's has no ties, so only the ones that can't be two sounds are joined)
KOKORO_EN = sorted({
    "aɪ": "I", "aʊ": "W", "dʒ": "ʤ", "eɪ": "A", "tʃ": "ʧ", "ɔɪ": "Y", "oʊ": "O",
    "əʊ": "Q", "ɚ": "əɹ", "r": "ɹ", "x": "k", "ç": "k", "ɐ": "ə", "ɬ": "l", "ʲ": "",
    "̃": "", "ʔ": "t"}.items(), key=lambda kv: -len(kv[0]))
KOKORO_OTHER = sorted({
    "aɪ": "I", "aʊ": "W", "dʒ": "ʤ", "eɪ": "A", "oʊ": "O", "əʊ": "Q", "tʃ": "ʧ",
    "ɔɪ": "Y"}.items(), key=lambda kv: -len(kv[0]))

UNSTRESSED_I = re.compile(r"(?<!\S)(?=I)(?!\S*[ˈˌ])")   # a word from "aɪ", no stress mark


def kokoro_sounds(clauses: list[tuple[str, str, bool]], lang: str) -> list[str]:
    """espeak-ng's clauses (phonemes, punctuation, sentence end) as Kokoro's sounds,
    a list of runs short enough for one go each."""
    table = KOKORO_EN if lang.startswith("en") else KOKORO_OTHER
    runs, run = [], ""
    for ph, term, _end in clauses:
        ph = re.sub(r"\([^)]+\)", "", ph)   # a word in another language: its flags
        for old, new in table:
            ph = ph.replace(old, new)
        if lang == "en-us":
            ph = ph.replace("ː", "").replace("ɾ", "T")
        if lang.startswith("en"):    # "I", "I'm", "I'd": espeak leaves them unstressed,
            ph = UNSTRESSED_I.sub("ˈ", ph)   # and Kokoro (taught "ˈI") swallowed them
        part = (ph + term).strip()
        if run and len(run) + len(part) + 1 > KOKORO_MAX:
            runs.append(run)
            run = ""
        while len(part) > KOKORO_MAX:      # one clause too long by itself: cut at a space
            cut = part.rfind(" ", 0, KOKORO_MAX)
            cut = cut if cut > 0 else KOKORO_MAX
            runs.append(part[:cut].strip())
            part = part[cut:].strip()
        run = f"{run} {part}".strip()
    if run:
        runs.append(run)
    return runs


class Kokoro:
    """The Kokoro model (one, ~90 MB) and its voices (a few hundred KB each)."""

    def __init__(self, model: Path):
        import numpy as np
        import onnxruntime as ort
        from piper import espeakbridge
        from piper.phonemize_espeak import ESPEAK_DATA_DIR
        self.np, self.espeak = np, espeakbridge
        espeakbridge.initialize(str(ESPEAK_DATA_DIR))
        self.vocab = json.loads((model.parent / "vocab.json").read_text(encoding="utf-8"))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2     # a line reads ~8x faster than it's said
        self.session = ort.InferenceSession(str(model), opts,
                                            providers=["CPUExecutionProvider"])

    def say(self, text: str, voice: Path, speed: float):
        np = self.np
        about = json.loads((voice.parent / "about.json").read_text(encoding="utf-8"))
        lang = str(about.get("espeak") or "en-us")
        styles = np.fromfile(voice, dtype=np.float32).reshape(-1, 1, 256)
        self.espeak.set_voice(lang)
        parts = []
        for run in kokoro_sounds(self.espeak.get_phonemes(text), lang):
            ids = [self.vocab[c] for c in run if c in self.vocab][:510]
            if not ids:
                continue
            style = styles[min(len(ids), len(styles) - 1)]
            audio = self.session.run(None, {
                "input_ids": np.array([[0, *ids, 0]], dtype=np.int64), "style": style,
                "speed": np.array([speed], dtype=np.float32)})[0]
            parts.append(np.clip(audio.reshape(-1), -1.0, 1.0))
        a = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        return (a * 32767).astype("<i2").tobytes()


class Reader:
    def __init__(self):
        from piper import PiperVoice, SynthesisConfig
        self._load, self._config = PiperVoice.load, SynthesisConfig
        self._voices: OrderedDict[str, object] = OrderedDict()
        self._kokoro: Kokoro | None = None

    def voice(self, model: str):
        v = self._voices.pop(model, None)
        if v is None:
            if not model.endswith(".onnx") or not Path(model).is_file():
                raise FileNotFoundError(f"no voice file {model}")
            v = self._load(model)
        self._voices[model] = v
        while len(self._voices) > KEEP:
            self._voices.popitem(last=False)
        return v

    def say(self, text: str, model: str, out: str, speed: float = 1.0) -> None:
        if model.endswith(".bin"):
            self.say_kokoro(text, Path(model), out, speed)
            return
        v = self.voice(model)
        if getattr(v.config, "phoneme_type", "") == "text":
            text = text.lower()   # letters as sounds (Ukrainian): its map has no capitals
        # length_scale: bigger is slower
        cfg = self._config(length_scale=1.0 / max(0.5, min(2.0, speed)))
        with wave.open(out, "wb") as w:
            v.synthesize_wav(text, w, syn_config=cfg)

    def say_kokoro(self, text: str, voice: Path, out: str, speed: float) -> None:
        if not voice.is_file():
            raise FileNotFoundError(f"no voice file {voice}")
        model = voice.parent.parent / "model" / "kokoro.onnx"
        if not model.is_file():
            raise FileNotFoundError("the Kokoro model isn't downloaded")
        if self._kokoro is None:
            self._kokoro = Kokoro(model)
        frames = self._kokoro.say(text, voice, max(0.5, min(2.0, speed)))
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(KOKORO_RATE)
            w.writeframes(frames)


def serve(stdin=sys.stdin, stdout=sys.stdout) -> int:
    def answer(**obj):
        stdout.write(json.dumps(obj) + "\n")
        stdout.flush()

    try:
        reader = Reader()
    except ImportError:
        answer(error="the language voices aren't installed: press Update under AI voices' "
                     "More options")
        return 1
    answer(ready=True)
    for line in stdin:
        try:
            req = json.loads(line)
            reader.say(str(req["text"]), str(req["model"]), str(req["out"]),
                       float(req.get("speed", 1.0)))
        except Exception as e:  # noqa: BLE001 - one bad line must not end the reader
            log.exception("couldn't read a line")
            answer(error=str(e) or type(e).__name__)
            continue
        answer(ok=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--say", help="read this one line, then exit")
    ap.add_argument("--model", help="the Piper voice (.onnx) or Kokoro voice (.bin)")
    ap.add_argument("--out", help="the WAV file to write")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    if args.say is not None:
        if not args.model or not args.out:
            ap.error("--say needs --model and --out")
        Reader().say(args.say, args.model, args.out)
        return 0
    # stdin/stdout carry the lines: UTF-8 whatever the console's code page
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    return serve()


if __name__ == "__main__":
    sys.exit(main())
