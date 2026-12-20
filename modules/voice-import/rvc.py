"""Say a sound in an RVC voice you imported: onnxruntime and numpy only, offline.

Run by the app (soundboard/speech/ai/rvcvoices.py), never by hand, with the voice-import
add-on's Python:

    rvc.py --say IN.wav --voice <folder> --out OUT.wav [--pitch SEMITONES]
        IN: mono 16-bit 16 kHz. OUT: mono 16-bit at the voice's own rate (voice.json)
    rvc.py --self-test --voice <folder>
        proves the voice loads and runs; prints "real-time factor X" (seconds of work
        for each second of sound)

How a sound is said (RVC's own recipe, without its search index):

    16 kHz ─┬─ ContentVec (what is said: 50 frames a second, doubled to 100) ─┐
            └─ FCPE (the pitch, 100 frames a second, then --pitch) ───────────┴─ the
       voice's own generator (rvc.onnx, made from your .pth by rvc_export.py) ─ voice

ContentVec and FCPE are shared by every RVC voice (rvc-shared/, fetched by
convert.py --download-rvc). Progress goes out as JSON lines: {"step": "load"},
{"progress": 0.0-1.0}, then {"done": OUT} or {"error": why, "text": details}.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SHARED = HERE / "rvc-shared"
RATE = 16000
HOP = 160                       # 10 ms at 16 kHz: one pitch / generator frame
PAD_S = 1.0                     # reflected audio either side (RVC's x_pad)
CHUNK_FRAMES = 1500             # the generator takes 15 s a call...
CONTEXT_FRAMES = 50             # ...with 0.5 s either side it hears but doesn't keep
CV_CHUNK = 30 * RATE            # ContentVec: 30 s a call
CV_CONTEXT = RATE               # with 1 s either side
F0_MIN, F0_MAX = 50.0, 1100.0   # RVC's coarse pitch range
FCPE_THRESHOLD = 0.006
MAX_S = 600.0


def say(**obj) -> None:
    print(json.dumps(obj), flush=True)


def threads() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def session(path: Path):
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.intra_op_num_threads = threads()
    o.inter_op_num_threads = 1
    o.log_severity_level = 3
    return ort.InferenceSession(str(path), o, providers=["CPUExecutionProvider"])


# ---------------------------------------------------------------- pitch (FCPE)
class Pitch:
    """FCPE's pitch tracker: its mel front end here in numpy (torchfcpe's own maths),
    the network in ONNX, its local-argmax decoder in numpy."""

    def __init__(self, folder: Path = SHARED):
        t = np.load(folder / "fcpe.npz")
        self.basis = t["mel_basis"].astype(np.float32)        # (128, 513)
        self.cents = t["cent_table"].astype(np.float32)       # (360,)
        self.window = t["window"].astype(np.float32)
        n_fft, win, hop, clip = t["cfg"]
        self.n_fft, self.win, self.hop, self.clip = int(n_fft), int(win), int(hop), float(clip)
        self.f0_min = float(t["f0_min"])
        self.net = session(folder / "fcpe.onnx")

    def mel(self, x: np.ndarray) -> np.ndarray:
        left = (self.win - self.hop) // 2
        right = max((self.win - self.hop + 1) // 2, self.win - len(x) - left)
        x = np.pad(x, (left, right), mode="reflect" if right < len(x) else "constant")
        n = 1 + (len(x) - self.n_fft) // self.hop
        idx = np.arange(self.n_fft)[None, :] + self.hop * np.arange(n)[:, None]
        spec = np.abs(np.fft.rfft(x[idx] * self.window, n=self.n_fft, axis=1))
        spec = np.sqrt(spec ** 2 + 1e-9)
        mel = spec.astype(np.float32) @ self.basis.T
        return np.log(np.maximum(mel, self.clip))              # (n, 128)

    def f0(self, x: np.ndarray) -> np.ndarray:
        """Hz per 10 ms frame (len(x) // 160 + 1 of them), 0 where there's no voice."""
        frames = len(x) // HOP + 1
        mel = self.mel(x)
        if len(mel) < frames:
            mel = np.concatenate([mel, mel[-1:].repeat(frames - len(mel), 0)])
        mel = mel[:frames]
        out = []
        step = 3000                       # 30 s a call keeps memory flat
        for s in range(0, frames, step):
            lat = self.net.run(None, {"mel": mel[None, s:s + step]})[0][0]
            out.append(self._decode(lat))
        return np.concatenate(out)

    def _decode(self, lat: np.ndarray) -> np.ndarray:
        top = lat.argmax(-1)
        conf = lat.max(-1)
        idx = np.clip(top[:, None] + np.arange(-4, 5)[None, :], 0, lat.shape[-1] - 1)
        w = np.take_along_axis(lat, idx, -1)
        cents = (self.cents[idx] * w).sum(-1) / np.maximum(w.sum(-1), 1e-9)
        f0 = 10.0 * 2.0 ** (cents / 1200.0)
        f0[(conf <= FCPE_THRESHOLD) | (f0 < self.f0_min)] = 0.0
        return f0.astype(np.float32)


def coarse(f0: np.ndarray) -> np.ndarray:
    """RVC's 1-255 pitch steps (mel scale), 1 = no voice."""
    lo, hi = 1127 * np.log(1 + F0_MIN / 700), 1127 * np.log(1 + F0_MAX / 700)
    m = 1127 * np.log(1 + f0 / 700)
    m[m > 0] = (m[m > 0] - lo) * 254 / (hi - lo) + 1
    return np.rint(np.clip(m, 1, 255)).astype(np.int64)


# ---------------------------------------------------------------- what is said
class Content:
    """ContentVec: v1 voices take layer 9 through its projection (256), v2 the last
    layer (768). 50 frames a second."""

    def __init__(self, folder: Path = SHARED):
        self.net = session(folder / "contentvec.onnx")

    def feats(self, x: np.ndarray, version: str, progress=lambda _f: None) -> np.ndarray:
        want = 0 if version == "v1" else 1
        n = len(x) // 320          # its frames (hop 320 at 16 kHz)
        out = []
        for s in range(0, len(x), CV_CHUNK):
            a = max(0, s - CV_CONTEXT)
            b = min(len(x), s + CV_CHUNK + CV_CONTEXT)
            f = self.net.run(None, {"wav": x[None, a:b].astype(np.float32)})[want][0]
            skip = (s - a) // 320
            keep = (min(len(x), s + CV_CHUNK) - s) // 320
            out.append(f[skip:skip + keep])
            progress(min(1.0, (s + CV_CHUNK) / max(1, len(x))))
        f = np.concatenate(out) if out else np.zeros((0, 768 if want else 256), np.float32)
        if len(f) < n:
            f = np.concatenate([f, np.repeat(f[-1:], n - len(f), 0)]) if len(f) else \
                np.zeros((n, f.shape[1]), np.float32)
        return np.repeat(f[:n], 2, axis=0)          # 100 frames a second, as RVC does


# ---------------------------------------------------------------- the voice
class Voice:
    def __init__(self, folder: Path):
        meta = json.loads((folder / "voice.json").read_text(encoding="utf-8"))
        self.sr = int(meta["sr"])
        self.version = str(meta.get("version", "v2"))
        self.f0 = bool(meta.get("f0", 1))
        self.speaker = int(meta.get("speaker", 0))
        self.net = session(folder / "rvc.onnx")
        self.upp = self.sr // 100

    def run(self, feats, pitch, pitchf) -> np.ndarray:
        """One call: by the input names of RVC's exporters (ours: phone, lengths, pitch,
        pitchf, sid; others: feats, p_len / phone_lengths, ds, rnd, maybe float16)."""
        t = len(feats)
        out = {}
        for i in self.net.get_inputs():
            n = i.name
            if n in ("phone", "feats"):
                v = feats[None].astype(np.float32)
            elif n in ("lengths", "phone_lengths", "p_len"):
                v = np.array([t], np.int64)
            elif n == "pitch":
                v = pitch[None].astype(np.int64)
            elif n == "pitchf":
                v = pitchf[None].astype(np.float32)
            elif n in ("sid", "ds"):
                v = np.array([self.speaker], np.int64)
            elif n == "rnd":
                v = np.random.randn(1, 192, t).astype(np.float32)
            else:
                raise ValueError(f"unknown input {n}")
            if v.dtype == np.float32 and "float16" in i.type:
                v = v.astype(np.float16)
            out[n] = v
        return self.net.run(None, out)[0].reshape(-1).astype(np.float32)


def convert(x: np.ndarray, voice: Voice, content: Content, pitch: Pitch | None,
            semitones: float = 0.0, progress=lambda _f: None) -> np.ndarray:
    """`x` (float32, 16 kHz) said in `voice`, at voice.sr, the same length."""
    n = len(x)
    pad = int(PAD_S * RATE)
    xp = np.pad(x, (pad, pad), mode="reflect" if n > pad else "constant")
    frames = len(xp) // HOP
    progress(0.02)
    if voice.f0 and pitch is not None:
        f0 = pitch.f0(xp)[:frames] * (2.0 ** (semitones / 12.0))
    else:
        f0 = np.zeros(frames, np.float32)
    progress(0.1)
    feats = content.feats(xp, voice.version, lambda f: progress(0.1 + 0.3 * f))
    frames = min(frames, len(feats), len(f0))
    feats, f0 = feats[:frames], f0[:frames].astype(np.float32)
    steps = coarse(f0.copy())
    out = []
    for s in range(0, frames, CHUNK_FRAMES):
        a, b = max(0, s - CONTEXT_FRAMES), min(frames, s + CHUNK_FRAMES + CONTEXT_FRAMES)
        y = voice.run(feats[a:b], steps[a:b], f0[a:b])
        keep = min(frames, s + CHUNK_FRAMES) - s
        out.append(y[(s - a) * voice.upp:(s - a + keep) * voice.upp])
        progress(0.4 + 0.6 * min(1.0, (s + CHUNK_FRAMES) / frames))
    y = np.concatenate(out) if out else np.zeros(0, np.float32)
    cut = int(PAD_S * voice.sr)
    want = int(round(n * voice.sr / RATE))
    y = y[cut:cut + want]
    if len(y) < want:
        y = np.pad(y, (0, want - len(y)))
    return np.clip(y, -1.0, 1.0).astype(np.float32)


# ---------------------------------------------------------------- files
def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != RATE:
            raise ValueError("expects mono 16-bit 16 kHz")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0


def write_wav(p: Path, y: np.ndarray, rate: int) -> None:
    tmp = p.with_name(p.name + ".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    os.replace(tmp, p)


def load(folder: Path) -> tuple[Voice, Content, Pitch | None]:
    voice = Voice(folder)
    return voice, Content(), (Pitch() if voice.f0 else None)


def self_test(folder: Path) -> float:
    voice, content, pitch = load(folder)
    t = np.arange(int(3 * RATE)) / RATE
    hz = 140 + 30 * np.sin(2 * np.pi * 0.7 * t)          # a gliding hum, with breath
    x = (0.3 * np.sin(2 * np.pi * np.cumsum(hz) / RATE)
         + 0.01 * np.random.RandomState(0).randn(len(t))).astype(np.float32)
    convert(x[:RATE], voice, content, pitch)               # (the first call warms up)
    t0 = time.perf_counter()
    y = convert(x, voice, content, pitch)
    if not np.isfinite(y).all() or float(np.abs(y).max()) < 1e-4:
        raise RuntimeError("the voice made no sound")
    return (time.perf_counter() - t0) / 3.0


def why(e: BaseException) -> str:
    if isinstance(e, MemoryError) or "allocat" in str(e).lower():
        return "memory"
    if isinstance(e, FileNotFoundError):
        return "setup"
    return "bad-file"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", type=Path, required=True)
    ap.add_argument("--say", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.self_test:
            rtf = self_test(a.voice)
            print(f"real-time factor {rtf:.3f}", flush=True)
            return 0
        if a.say is None or a.out is None:
            ap.error("--say and --out, or --self-test")
        say(step="load")
        x = read_wav(a.say)
        if len(x) > MAX_S * RATE:
            say(error="too-long", text=f"longer than {MAX_S:.0f} s")
            return 1
        voice, content, pitch = load(a.voice)
        y = convert(x, voice, content, pitch, max(-24.0, min(24.0, a.pitch)),
                    lambda f: say(progress=round(f, 3)))
        write_wav(a.out, y, voice.sr)
        say(done=str(a.out))
        return 0
    except Exception as e:  # noqa: BLE001
        say(error=why(e), text=f"{type(e).__name__}: {e}"[:400])
        return 1


if __name__ == "__main__":
    sys.exit(main())
