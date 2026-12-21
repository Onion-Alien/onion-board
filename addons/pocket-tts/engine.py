"""Pocket TTS: a computer voice that sounds like a short clip, on the PC's CPU.

The app starts this once (`{python} engine.py`, in this add-on's own Python) and keeps
it running; one JSON line at a time on stdin, one answer on stdout:

    {"encode": "<clip>.wav", "out": "<voice>.npy"}
        a 24 kHz mono clip (the app makes it from the user's file) -> the voice
    {"text": "...", "model": "<voice>.npy", "out": "<file>.wav", "speed": 1.0}
        the line read in that voice -> a 24 kHz WAV
    -> {"ok": true}  or  {"error": "why"}

The first line is {"ready": true} once the model is loaded (or {"error": ...}).

The model is Kyutai's Pocket TTS (CC BY 4.0), as an ONNX export with int8 weights,
in model/ (see README.md). A voice is the clip run through the model's audio encoder:
a few hundred numbers a frame, kept in the .npy. The clip itself is never kept.

    engine.py --say "text" --model voice.npy --out y.wav     one line, for a quick check
    engine.py --encode clip.wav --out voice.npy               one clip
    engine.py --self-test                                     load the model, then exit
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import wave
from collections import OrderedDict
from pathlib import Path

import numpy as np

log = logging.getLogger("pocket-tts")
HERE = Path(__file__).resolve().parent
MODEL = HERE / "model"
RATE = 24000
KEEP = 4                    # voices kept ready (each a few MB of model state)
TEMPERATURE = 0.7           # Kyutai's default: how much a line varies
EOS_LOGIT = -4.0            # the model's "the line is over" above this
TOKENS_PER_S = 3.0          # to bound a line's length: a line can't run on forever
PAD_S = 2.0
MAX_CLIP_S = 30.0           # longer clips leave no room for the line in the model's memory


def _threads() -> int:
    # the loop is many small steps: more than 2 threads only costs more CPU
    return 1 if os.environ.get("ONIONBOARD_LESS_CPU") == "1" else 2


class Engine:
    def __init__(self, model: Path = MODEL):
        import onnxruntime as ort
        import sentencepiece as spm
        self._ort = ort
        self.dir = model
        self.meta = json.loads((model / "bundle.json").read_text(encoding="utf-8"))
        self.latent = int(self.meta["latent_dim"])
        self.cond_dim = int(self.meta["conditioning_dim"])
        self.frame_rate = float(self.meta["frame_rate"])
        self.chunk_tokens = int(self.meta.get("max_token_per_chunk", 50))
        self.flow_state = self.meta["flow_lm_state_manifest"]
        self.mimi_state = self.meta["mimi_state_manifest"]
        self.bos = None
        if self.meta.get("insert_bos_before_voice") and self.meta.get("bos_before_voice_file"):
            self.bos = np.load(model / self.meta["bos_before_voice_file"]).astype(np.float32)
        # read here, not by sentencepiece: on Windows it can't open a path with a letter
        # outside ASCII (a user name like "José"), and said NOT_FOUND
        self.tok = spm.SentencePieceProcessor(
            model_proto=(model / self.meta["tokenizer_file"]).read_bytes())
        self.text_cond = self._session("text_conditioner.onnx")
        self.main = self._session("flow_lm_main_int8.onnx")
        self.flow = self._session("flow_lm_flow_int8.onnx")
        self.decoder = self._session("mimi_decoder_int8.onnx")
        self._encoder = None        # only to make a voice: loaded the first time
        self._voices: OrderedDict[str, dict] = OrderedDict()
        self._eos = set(self.tok.Encode(".!...?")[1:])
        self._commas = set(self.tok.Encode(",;:")[1:])

    def _session(self, name: str):
        opts = self._ort.SessionOptions()
        opts.intra_op_num_threads = _threads()
        opts.inter_op_num_threads = 1
        return self._ort.InferenceSession(str(self.dir / name), sess_options=opts,
                                          providers=["CPUExecutionProvider"])

    # ------------------------------------------------------------ model state
    @staticmethod
    def _dtype(name: str):
        return {"float32": np.float32, "float16": np.float16, "int64": np.int64,
                "bool": np.bool_}[name]

    def _new_state(self, manifest: list[dict]) -> dict[str, np.ndarray]:
        state = {}
        for e in manifest:
            dt = self._dtype(e["dtype"])
            fill = {"nan": np.nan, "ones": 1}.get(e["fill"], 0)
            state[e["input_name"]] = np.full(e["shape"], fill, dtype=dt)
        return state

    @staticmethod
    def _take(state: dict, result: list, manifest: list[dict], offset: int) -> None:
        for e in manifest:
            state[e["input_name"]] = result[offset + e["index"]]

    # ------------------------------------------------------------ voices
    def encode(self, clip: str, out: str) -> None:
        """A 24 kHz mono 16-bit WAV clip -> the voice, saved as a .npy."""
        audio = read_wav(clip)
        if len(audio) < RATE:
            raise ValueError("the clip is shorter than a second")
        audio = audio[: int(MAX_CLIP_S * RATE)]
        if self._encoder is None:
            self._encoder = self._session("mimi_encoder.onnx")
        emb = self._encoder.run(None, {"audio": audio.reshape(1, 1, -1)})[0]
        while emb.ndim > 3:
            emb = emb.squeeze(0)
        if emb.ndim < 3:
            emb = emb[None]
        tmp = out + ".part.npy"
        np.save(tmp, emb.astype(np.float32))
        os.replace(tmp, out)

    def _voice(self, path: str) -> dict:
        st = self._voices.pop(path, None)
        if st is None:
            if not path.endswith(".npy") or not Path(path).is_file():
                raise FileNotFoundError(f"no voice file {path}")
            emb = np.load(path, allow_pickle=False).astype(np.float32)
            if emb.ndim != 3 or emb.shape[0] != 1 or emb.shape[2] != self.cond_dim:
                raise ValueError("that voice file isn't one this model made")
            if self.bos is not None:
                emb = np.concatenate([self.bos, emb], axis=1)
            st = self._new_state(self.flow_state)
            seq = np.zeros((1, 0, self.latent), np.float32)
            r = self.main.run(None, {"sequence": seq, "text_embeddings": emb, **st})
            self._take(st, r, self.flow_state, 2)
        self._voices[path] = st
        while len(self._voices) > KEEP:
            self._voices.popitem(last=False)
        return st

    # ------------------------------------------------------------ text
    @staticmethod
    def _prepare(text: str) -> tuple[str, int]:
        text = " ".join(text.split())
        if not text:
            raise ValueError("there's nothing to say")
        after = 3 if len(text.split()) <= 4 else 1
        text = text[0].upper() + text[1:]
        if text[-1].isalnum():
            text += "."
        return text, after

    @staticmethod
    def _cut(tokens: list[int], marks: set[int]) -> list[tuple[int, int]]:
        """(start, end) of each run of tokens ending in one of `marks`."""
        bounds, prev = [0], False
        for i, t in enumerate(tokens):
            if t in marks:
                prev = True
            elif prev:
                bounds.append(i)
                prev = False
        bounds.append(len(tokens))
        return [(a, b) for a, b in zip(bounds, bounds[1:]) if b > a]

    def chunks(self, text: str) -> list[str]:
        """The line in pieces of at most about `chunk_tokens` tokens, cut at a
        sentence's end (or a comma in a long sentence)."""
        prepared, _ = self._prepare(text)
        toks = self.tok.Encode(prepared)
        parts: list[tuple[int, str]] = []
        for a, b in self._cut(toks, self._eos):
            piece = self.tok.Decode(toks[a:b])
            if b - a <= self.chunk_tokens:
                parts.append((b - a, piece))
                continue
            sub = self.tok.Encode(piece.strip())
            subs = self._cut(sub, self._commas)
            if len(subs) > 1:
                parts += [(d - c, self.tok.Decode(sub[c:d])) for c, d in subs]
            else:
                parts.append((b - a, piece))
        out, cur, n = [], "", 0
        for count, piece in parts:
            if cur and n + count > self.chunk_tokens:
                out.append(cur.strip())
                cur, n = "", 0
            cur, n = (cur + " " + piece if cur else piece), n + count
        if cur.strip():
            out.append(cur.strip())
        return out

    # ------------------------------------------------------------ speech
    def _latents(self, base: dict, text: str, rng: np.random.Generator) -> list[np.ndarray]:
        prepared, after = self._prepare(text)
        ids = np.array(self.tok.Encode(prepared), np.int64).reshape(1, -1)
        st = {k: v.copy() for k, v in base.items()}
        emb = self.text_cond.run(None, {"token_ids": ids})[0]
        if emb.ndim == 2:
            emb = emb[None]
        r = self.main.run(None, {"sequence": np.zeros((1, 0, self.latent), np.float32),
                                 "text_embeddings": emb, **st})
        self._take(st, r, self.flow_state, 2)
        no_text = np.zeros((1, 0, self.cond_dim), np.float32)
        cur = np.full((1, 1, self.latent), np.nan, np.float32)
        limit = int(np.ceil((ids.shape[1] / TOKENS_PER_S + PAD_S) * self.frame_rate))
        frames_after = after + 2
        s, t = np.array([[0.0]], np.float32), np.array([[1.0]], np.float32)
        out, eos = [], None
        for step in range(limit):
            r = self.main.run(None, {"sequence": cur, "text_embeddings": no_text, **st})
            cond, eos_logit = r[0], r[1]
            self._take(st, r, self.flow_state, 2)
            if eos is None and eos_logit[0][0] > EOS_LOGIT:
                eos = step
            if eos is not None and step >= eos + frames_after:
                break
            x = rng.normal(0.0, np.sqrt(TEMPERATURE), (1, self.latent)).astype(np.float32)
            x = x + self.flow.run(None, {"c": cond, "s": s, "t": t, "x": x})[0]
            cur = x.reshape(1, 1, self.latent)
            out.append(cur)
        return out

    def _decode(self, latents: list[np.ndarray]) -> np.ndarray:
        st = self._new_state(self.mimi_state)
        pcm = []
        for i in range(0, len(latents), 15):
            r = self.decoder.run(None, {"latent": np.concatenate(latents[i:i + 15], axis=1),
                                        **st})
            pcm.append(r[0].reshape(-1))
            self._take(st, r, self.mimi_state, 1)
        return np.concatenate(pcm) if pcm else np.zeros(0, np.float32)

    def say(self, text: str, voice: str, out: str, speed: float = 1.0) -> None:
        """`text` in the voice `voice` (.npy) into the WAV `out`. Pocket TTS has no
        speed of its own: `speed` is taken but not used (the app says so)."""
        base = self._voice(voice)
        rng = np.random.default_rng()
        audio = [self._decode(self._latents(base, c, rng)) for c in self.chunks(text)]
        write_wav(out, np.concatenate(audio) if audio else np.zeros(0, np.float32))


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        if w.getframerate() != RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("the clip must be 24 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def write_wav(path: str, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def handle(engine: Engine, req: dict) -> None:
    if "encode" in req:
        engine.encode(str(req["encode"]), str(req["out"]))
    else:
        engine.say(str(req["text"]), str(req["model"]), str(req["out"]),
                   float(req.get("speed", 1.0)))


def serve(stdin=sys.stdin, stdout=sys.stdout, make=Engine) -> int:
    def answer(**obj):
        stdout.write(json.dumps(obj) + "\n")
        stdout.flush()

    try:
        engine = make()
    except Exception as e:  # noqa: BLE001 - say why instead of dying silently
        log.exception("couldn't load the model")
        answer(error=f"Pocket TTS couldn't load ({e or type(e).__name__})")
        return 1
    answer(ready=True)
    for line in stdin:
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("expected a JSON object")
            handle(engine, req)
        except Exception as e:  # noqa: BLE001 - one bad line must not end the engine
            log.exception("couldn't do a line")
            answer(error=str(e) or type(e).__name__)
            continue
        answer(ok=True)
    return 0


def self_test() -> int:
    t = time.perf_counter()
    eng = Engine()
    if not eng.chunks("Hello there. This is a check."):   # the tokenizer works too
        raise SystemExit("the tokenizer read nothing")
    print(f"loaded in {time.perf_counter() - t:.2f} s")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--say", help="say this one line, then exit")
    ap.add_argument("--encode", help="make a voice from this 24 kHz mono WAV clip")
    ap.add_argument("--model", help="the voice (.npy)")
    ap.add_argument("--out", help="the file to write")
    ap.add_argument("--self-test", action="store_true", help="load the model, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    if a.self_test:
        return self_test()
    if a.encode is not None or a.say is not None:
        if not a.out or (a.say is not None and not a.model):
            ap.error("--encode needs --out; --say needs --model and --out")
        eng = Engine()
        if a.encode is not None:
            eng.encode(a.encode, a.out)
        else:
            eng.say(a.say, a.model, a.out)
        return 0
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    return serve()


if __name__ == "__main__":
    sys.exit(main())
