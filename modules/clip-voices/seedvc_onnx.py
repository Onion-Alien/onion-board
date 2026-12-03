"""Seed-VC voice conversion on ONNX Runtime (numpy only, no PyTorch).

From VoxShift (github.com/Metrix187/voxshift, voxshift/ai/onnx_backend.py, GPL-3.0):
`Model` is its OnnxSeedVCModel and `Streamer` its NumpyStreamer, trimmed to what this
add-on uses (one model folder, no cache of models). `convert()` is ours: a whole sound
at once, cut into pieces the networks can take, for "say this sound in a voice".

The networks are the ones VoxShift's `onnx_export.py` makes from Seed-VC
(Plachtaa/seed-vc, GPL-3.0), Whisper-small's encoder (Apache-2.0), BigVGAN v2
(NVIDIA, MIT) and CAMPPlus (Apache-2.0). ONNX Runtime runs them on the graphics card
through DirectML (any DirectX 12 card), else on the CPU.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

import features as F

PROVIDERS = ["DmlExecutionProvider", "CPUExecutionProvider"]
NETWORKS = ("whisper_encoder", "length_regulator", "dit_step", "campplus", "vocoder")

# a sound, converted offline (convert): the voice clip's first PROMPT_S seconds are the
# prompt, the sound goes in PIECE_S pieces that overlap by OVERLAP_S (prompt + piece stay
# well under the 30 s Whisper and the DiT take)
PROMPT_S = 10.0
PIECE_S = 12.0
OVERLAP_S = 0.5
STEPS = 10                 # diffusion steps for a sound (live uses fewer)
CFG_RATE = 0.7

# live (Streamer): VoxShift's settings for this model
LIVE = dict(block_time=0.5, crossfade_time=0.04, extra_time_ce=2.5, extra_time=0.5,
            extra_time_right=0.02, max_prompt_length=3.0, silence_threshold_db=-55,
            diffusion_steps=6, inference_cfg_rate=0.7)


def make_session(path: Path, providers: list[str] | None = None):
    import onnxruntime as ort
    avail = ort.get_available_providers()
    chosen = [p for p in (providers or PROVIDERS) if p in avail] or ["CPUExecutionProvider"]
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.log_severity_level = 3
    if "DmlExecutionProvider" in chosen:  # DirectML needs these two
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(str(path), sess_options=so, providers=chosen)


class Model:
    """The five networks of one exported model folder (config.json, features.npz and
    the .onnx files)."""

    def __init__(self, folder: Path, providers: list[str] | None = None):
        d = Path(folder)
        if not (d / "config.json").is_file():
            raise FileNotFoundError(f"{d} has no voice model")
        self.dir = d
        self.cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
        self.sr, self.hop = int(self.cfg["sr"]), int(self.cfg["hop_length"])
        self.sess = {n: make_session(d / f"{n}.onnx", providers) for n in NETWORKS}
        self.providers = self.sess["dit_step"].get_providers()
        c = np.load(d / "features.npz")
        self.whisper_filters, self.mel_basis, self.kaldi_banks = (
            c["whisper_mel_filters"], c["mel_basis"], c["kaldi_mel_banks"])
        self.rng = np.random.default_rng()
        # DirectML takes one thread in Run per session; overlapping calls hang the card
        self._run_lock = threading.Lock()

    @property
    def on_gpu(self) -> bool:
        return self.providers[0] == "DmlExecutionProvider"

    def _run(self, name, **feeds):
        feeds = {k: np.ascontiguousarray(v, dtype=np.int64 if v.dtype.kind in "iu" else np.float32)
                 for k, v in feeds.items()}
        with self._run_lock:
            return self.sess[name].run(None, feeds)[0]

    def content(self, w16: np.ndarray) -> np.ndarray:
        """16 kHz audio -> Whisper encoder states [1, frames, 768] (50 frames/s)."""
        feats = F.whisper_log_mel(w16, self.whisper_filters)
        hidden = self._run("whisper_encoder", input_features=feats)
        return hidden[:, : len(w16) // 320 + 1]

    def length_regulator(self, content: np.ndarray, frames: int) -> np.ndarray:
        return self._run("length_regulator", content=content, ylens=np.array([frames]))

    def style(self, w16: np.ndarray) -> np.ndarray:
        fb = F.kaldi_fbank(w16, self.kaldi_banks)
        return self._run("campplus", fbank=(fb - fb.mean(axis=0, keepdims=True))[None])

    def mel(self, wav: np.ndarray) -> np.ndarray:
        return F.mel_spectrogram(wav, self.mel_basis, self.cfg["n_fft"], self.hop,
                                 self.cfg["win_length"])

    def vocoder(self, mel: np.ndarray) -> np.ndarray:
        return self._run("vocoder", mel=mel).reshape(-1)

    def cfm(self, mu, prompt, style, n_timesteps: int, cfg_rate: float) -> np.ndarray:
        """Seed-VC's ``BASECFM.solve_euler`` with the DiT estimator in ONNX Runtime."""
        B, T = mu.shape[0], mu.shape[1]
        x = self.rng.standard_normal((B, 80, T)).astype(np.float32)
        P = prompt.shape[-1]
        prompt_x = np.zeros_like(x)
        prompt_x[..., :P] = prompt[..., :P]
        x[..., :P] = 0
        t_span = np.linspace(0, 1, n_timesteps + 1, dtype=np.float32)
        if cfg_rate > 0:
            pz, sz, mz = (np.concatenate([a, np.zeros_like(a)]) for a in (prompt_x, style, mu))
        for step in range(1, len(t_span)):
            t, dt = t_span[step - 1], t_span[step] - t_span[step - 1]
            if cfg_rate > 0:
                d = self._run("dit_step", x=np.concatenate([x, x]), prompt_x=pz,
                              t=np.array([t, t]), style=sz, mu=mz)
                d = (1 + cfg_rate) * d[:B] - cfg_rate * d[B:]
            else:
                d = self._run("dit_step", x=x, prompt_x=prompt_x, t=np.array([t]),
                              style=style, mu=mu)
            x = x + dt * d
            x[..., :P] = 0
        return x

    def prompt(self, ref: np.ndarray, ref_rate: int, seconds: float):
        """The voice clip as the networks' prompt: (content, mel, speaker style)."""
        wav = F.resample(np.asarray(ref, np.float32), ref_rate, self.sr)[: int(self.sr * seconds)]
        w16 = F.resample(wav, self.sr, 16000)
        mel = self.mel(wav)
        cond = self.length_regulator(self.content(w16), mel.shape[2])
        return cond, mel, self.style(w16)


def convert(model: Model, x: np.ndarray, rate: int, ref: np.ndarray, ref_rate: int,
            steps: int = STEPS, progress=None, cancel=lambda: False) -> np.ndarray:
    """`x` (mono float32 at `rate`) said in the voice of `ref`: the model's rate
    (model.sr), about the same length. progress(frac) after each piece; cancel() true
    stops between pieces (raises InterruptedError)."""
    cond_p, mel_p, style = model.prompt(ref, ref_rate, PROMPT_S)
    sr, hop = model.sr, model.hop
    wav = F.resample(np.asarray(x, np.float32), rate, sr)
    piece, lap = int(PIECE_S * sr), int(OVERLAP_S * sr)
    out = np.zeros(0, np.float32)
    starts = list(range(0, max(1, len(wav) - lap), piece - lap)) or [0]
    for i, s in enumerate(starts):
        if cancel():
            raise InterruptedError("stopped")
        seg = wav[s:s + piece]
        if len(seg) < hop * 4:                    # a few ms left over: silence
            seg = np.pad(seg, (0, hop * 4 - len(seg)))
        w16 = F.resample(seg, sr, 16000)
        frames = model.mel(seg).shape[2]
        cat = np.concatenate([cond_p, model.length_regulator(model.content(w16), frames)], axis=1)
        mel = model.cfm(cat, mel_p, style, steps, CFG_RATE)[:, :, mel_p.shape[-1]:]
        y = model.vocoder(mel)[: len(seg)]
        y = np.pad(y, (0, max(0, len(seg) - len(y)))).astype(np.float32)
        if len(out) and lap:
            k = min(lap, len(y), len(out))
            fade = np.linspace(0.0, 1.0, k, dtype=np.float32)
            out[-k:] = out[-k:] * (1 - fade) + y[:k] * fade
            y = y[k:]
        out = np.concatenate([out, y])
        if progress is not None:
            progress((i + 1) / len(starts))
    return out[: len(wav)]


def live_config(**over) -> SimpleNamespace:
    return SimpleNamespace(**{**LIVE, **over})


class Streamer:
    """VoxShift's NumpyStreamer: Seed-VC's real-time context windows, skip head/tail and
    SOLA crossfade, one `block_time` block at a time at `device_sr`."""

    def __init__(self, model: Model, device_sr: int, cfg: SimpleNamespace):
        if cfg.extra_time_ce < cfg.extra_time:
            raise ValueError("extra_time_ce must be >= extra_time")
        self.m, self.cfg, self.sr = model, cfg, device_sr
        zc = self.zc = device_sr // 50
        q = lambda s: int(round(s * device_sr / zc)) * zc  # noqa: E731
        self.block_frame = q(cfg.block_time)
        self.block_frame_16k = 320 * self.block_frame // zc
        crossfade = q(cfg.crossfade_time)
        self.sola_buffer_frame = min(crossfade, 4 * zc)
        self.sola_search_frame = zc
        self.extra_frame = q(cfg.extra_time_ce)
        self.extra_frame_right = max(zc, q(cfg.extra_time_right))
        total = (self.extra_frame + crossfade + self.sola_search_frame + self.block_frame
                 + self.extra_frame_right)
        self.input_wav = np.zeros(total, np.float32)
        self.input_wav_res = np.zeros(320 * total // zc, np.float32)
        self.sola_buffer = np.zeros(self.sola_buffer_frame, np.float32)
        self.skip_head = self.extra_frame // zc
        self.skip_tail = self.extra_frame_right // zc
        self.return_length = (self.block_frame + self.sola_buffer_frame
                              + self.sola_search_frame) // zc
        ramp = np.linspace(0, 1, self.sola_buffer_frame)
        self.fade_in = (np.sin(0.5 * np.pi * ramp) ** 2).astype(np.float32)
        self.fade_out = 1 - self.fade_in
        self.prompt = None
        self._prev_loud = False
        self.last_infer_ms = 0.0

    def set_reference(self, ref: np.ndarray, ref_rate: int) -> None:
        self.prompt = self.m.prompt(ref, ref_rate, self.cfg.max_prompt_length)

    def _infer(self) -> np.ndarray:
        m, cfg = self.m, self.cfg
        cond_p, mel_p, style = self.prompt
        ce_dit = int((cfg.extra_time_ce - cfg.extra_time) * 50)   # content encoder vs DiT gap
        s_alt = m.content(self.input_wav_res)[:, ce_dit:]
        frames = int((self.skip_head + self.return_length + self.skip_tail - ce_dit)
                     / 50 * m.sr // m.hop)
        cat = np.concatenate([cond_p, m.length_regulator(s_alt, frames)], axis=1)
        mel = m.cfm(cat, mel_p, style, cfg.diffusion_steps,
                    cfg.inference_cfg_rate)[:, :, mel_p.shape[-1]:]
        wave = m.vocoder(mel)
        out_len, tail = self.return_length * m.sr // 50, self.skip_tail * m.sr // 50
        wave = F.resample(wave[-out_len - tail: -tail], m.sr, self.sr)
        need = self.return_length * self.zc
        return np.pad(wave, (0, max(0, need - len(wave))))[:need]

    def process_block(self, block: np.ndarray) -> np.ndarray:
        if self.prompt is None:
            raise RuntimeError("no voice clip set")
        n = self.block_frame
        assert len(block) == n, (len(block), n)
        self.input_wav = np.roll(self.input_wav, -n)
        self.input_wav[-n:] = block
        self.input_wav_res = np.roll(self.input_wav_res, -self.block_frame_16k)
        self.input_wav_res[-320 * (n // self.zc + 1):] = F.resample(
            self.input_wav[-n - 2 * self.zc:], self.sr, 16000)[320:]
        db = 20 * np.log10(float(np.sqrt(np.mean(block**2))) + 1e-9)
        loud = db > self.cfg.silence_threshold_db
        t0 = time.perf_counter()
        infer = (self._infer() if (loud or self._prev_loud)
                 else np.zeros(self.return_length * self.zc, np.float32))
        self._prev_loud = loud
        self.last_infer_ms = (time.perf_counter() - t0) * 1000
        # SOLA: best-aligned offset by normalised cross-correlation, then crossfade
        sb, ss = self.sola_buffer_frame, self.sola_search_frame
        conv_in = infer[: sb + ss]
        num = np.correlate(conv_in, self.sola_buffer, "valid")
        den = np.sqrt(np.convolve(conv_in**2, np.ones(sb), "valid") + 1e-8)
        off = int(np.argmax(num / den))
        infer = infer[off:].copy()
        infer[:sb] = infer[:sb] * self.fade_in + self.sola_buffer * self.fade_out
        self.sola_buffer[:] = infer[n: n + sb]
        return infer[:n].astype(np.float32)
