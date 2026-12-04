"""Turn an RVC voice model (.pth, or an .onnx RVC exported) into one rvc.py runs.

Run by convert.py --rvc (the app's Import a model), never by hand:

    convert.py --rvc <model.pth | model.onnx> --out <folder> [--name NAME]

writes into --out:

    rvc.onnx     the voice's generator (phone, lengths, pitch, pitchf, sid) -> audio
    voice.json   {"sr", "version", "f0", "speaker", "format": "rvc"}

A .pth is read with torch's weights-only loader (a file that holds code is refused,
never run) and exported with RVC's own model code (MIT, rvc-shared/rvc_code, fetched by
convert.py --download-rvc). An .onnx is checked (its inputs, its sample rate from a
short test run) and copied as it is. Prints one JSON object a line: {"step": "load" |
"stream" | "voices"} as it goes, then {"done": voice.json} or {"error": why, "text"},
why one of "unsafe", "not-rvc", "version", "memory", "bad-file", "setup".
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE / "rvc-shared" / "rvc_code"
RATES = {"32k": 32000, "40k": 40000, "48k": 48000}
TEST_FRAMES = 50


class NotRvc(Exception):
    pass


def say(**obj) -> None:
    print(json.dumps(obj), flush=True)


def why(e: BaseException) -> str:
    text = str(e)
    if isinstance(e, MemoryError) or "not enough memory" in text.lower():
        return "memory"
    if "Weights only load failed" in text or "UnpicklingError" in type(e).__name__:
        return "unsafe"
    if isinstance(e, NotRvc):
        return "not-rvc"
    if "size mismatch" in text or "Missing key" in text or "Unexpected key" in text:
        return "version"
    return "bad-file"


# ---------------------------------------------------------------- .pth
def _patch_attention(A) -> None:
    """RVC's relative attention turns tensor sizes into plain numbers, which an export
    freezes at the example's length: these keep them tensors (what RVC's own old ONNX
    exporter did), so the model takes any length."""
    import torch
    import torch.nn.functional as F

    def rel_emb(self, rel, length):
        w = self.window_size
        length = torch.as_tensor(length)
        pad = torch.clamp(length - (w + 1), min=0)
        start = torch.clamp((w + 1) - length, min=0)
        rel = F.pad(rel, [0, 0, pad, pad, 0, 0])
        return rel[:, start:start + 2 * length - 1]

    def rel_to_abs(self, x):
        b, h, n, _ = x.size()
        x = F.pad(x, [0, 1, 0, 0, 0, 0, 0, 0]).reshape(b, h, n * 2 * n)
        x = F.pad(x, [0, n - 1, 0, 0, 0, 0])
        return x.reshape(b, h, n + 1, 2 * n - 1)[:, :, :n, n - 1:]

    def abs_to_rel(self, x):
        b, h, n, _ = x.size()
        x = F.pad(x, [0, n - 1, 0, 0, 0, 0, 0, 0]).reshape(b, h, n * n + n * (n - 1))
        x = F.pad(x, [n, 0, 0, 0, 0, 0])
        return x.reshape(b, h, n, 2 * n)[:, :, :, 1:]

    A.MultiHeadAttention._get_relative_embeddings = rel_emb
    A.MultiHeadAttention._relative_position_to_absolute_position = rel_to_abs
    A.MultiHeadAttention._absolute_position_to_relative_position = abs_to_rel


def read_pth(path: Path) -> dict:
    """The model's numbers and settings (weights-only: a file with code is refused)."""
    import torch
    cpt = torch.load(str(path), map_location="cpu", weights_only=True)
    if not isinstance(cpt, dict):
        raise NotRvc("not a dict")
    if "weight" not in cpt and isinstance(cpt.get("model"), dict) and "config" in cpt:
        cpt = {**cpt, "weight": cpt["model"]}       # a full training save with its config
    w, cfg = cpt.get("weight"), cpt.get("config")
    if not isinstance(w, dict) or not isinstance(cfg, (list, tuple)) or len(cfg) < 17:
        raise NotRvc("no RVC weight/config")
    if "emb_g.weight" not in w or "dec.conv_pre.weight" not in w:
        raise NotRvc("not an RVC generator")
    return cpt


def export_pth(path: Path, out: Path) -> dict:
    import torch
    if not (CODE / "infer" / "module" / "models.py").is_file():
        raise FileNotFoundError("the RVC model code is missing")
    sys.path.insert(0, str(CODE))
    if "scipy" not in sys.modules:                   # imported by RVC's modules.py, unused
        try:
            import scipy  # noqa: F401
        except ImportError:
            sys.modules["scipy"] = types.ModuleType("scipy")
    from infer.module import attentions, models
    _patch_attention(attentions)
    cpt = read_pth(path)
    w = cpt["weight"]
    cfg = list(cpt["config"])
    version = str(cpt.get("version") or ("v2" if w["enc_p.emb_phone.weight"].shape[1] == 768
                                         else "v1"))
    f0 = int(cpt.get("f0", 1))
    dim = int(w["enc_p.emb_phone.weight"].shape[1])
    if (version, dim) not in (("v1", 256), ("v2", 768)):
        raise NotRvc(f"{version} with {dim}-wide features")
    cfg[-3] = int(w["emb_g.weight"].shape[0])        # speakers, from the weights themselves
    sr = cfg[-1]
    sr = RATES.get(sr, sr) if isinstance(sr, str) else int(sr)
    cfg[-1] = sr
    cls = {("v1", 1): models.SynthesizerTrnMs256NSFsid,
           ("v1", 0): models.SynthesizerTrnMs256NSFsid_nono,
           ("v2", 1): models.SynthesizerTrnMs768NSFsid,
           ("v2", 0): models.SynthesizerTrnMs768NSFsid_nono}[(version, 1 if f0 else 0)]
    say(step="stream")
    net = cls(*cfg, is_half=False)
    if hasattr(net, "enc_q"):
        del net.enc_q                               # (only used in training)
    net.load_state_dict({k: v.float() for k, v in w.items() if "enc_q" not in k},
                        strict=True)
    net.eval()
    net.remove_weight_norm()

    class Infer(torch.nn.Module):
        def __init__(self, n):
            super().__init__()
            self.n = n

        def forward(self, phone, lengths, pitch, pitchf, sid):
            return self.n.infer(phone, lengths, pitch, pitchf, sid)[0]

    class InferNoPitch(torch.nn.Module):
        def __init__(self, n):
            super().__init__()
            self.n = n

        def forward(self, phone, lengths, sid):
            return self.n.infer(phone, lengths, sid)[0]

    t = 200
    phone = torch.randn(1, t, dim)
    lengths = torch.tensor([t])
    sid = torch.tensor([0])
    if f0:
        mod, args = Infer(net), (phone, lengths, torch.randint(1, 255, (1, t)),
                                 torch.rand(1, t) * 300 + 100, sid)
        names = ["phone", "lengths", "pitch", "pitchf", "sid"]
        axes = {"phone": {1: "t"}, "pitch": {1: "t"}, "pitchf": {1: "t"}, "audio": {2: "n"}}
    else:
        mod, args = InferNoPitch(net), (phone, lengths, sid)
        names = ["phone", "lengths", "sid"]
        axes = {"phone": {1: "t"}, "audio": {2: "n"}}
    import warnings
    with warnings.catch_warnings(), torch.no_grad():
        warnings.simplefilter("ignore")
        torch.onnx.export(mod, args, str(out / "rvc.onnx"), input_names=names,
                          output_names=["audio"], dynamic_axes=axes, opset_version=17,
                          dynamo=False)
    return {"sr": sr, "version": version, "f0": 1 if f0 else 0, "speaker": 0,
            "speakers": cfg[-3]}


# ---------------------------------------------------------------- .onnx
def check_onnx(path: Path, out: Path) -> dict:
    """An RVC generator someone exported: its inputs say its kind; a short run says its
    sample rate. Copied as it is (rvc.py feeds it by its own input names)."""
    import numpy as np
    import onnxruntime as ort
    s = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    ins = {i.name: i for i in s.get_inputs()}
    phone = next((n for n in ("phone", "feats") if n in ins), None)
    if phone is None or not ({"sid", "ds"} & set(ins)):
        raise NotRvc(f"inputs {sorted(ins)}")
    dim = ins[phone].shape[-1]
    if dim not in (256, 768):
        raise NotRvc(f"{dim}-wide features")
    f0 = "pitchf" in ins
    feed = {phone: np.zeros((1, TEST_FRAMES, dim), np.float32)}
    for n in ins:
        if n in ("lengths", "phone_lengths", "p_len"):
            feed[n] = np.array([TEST_FRAMES], np.int64)
        elif n == "pitch":
            feed[n] = np.full((1, TEST_FRAMES), 60, np.int64)
        elif n == "pitchf":
            feed[n] = np.full((1, TEST_FRAMES), 150.0, np.float32)
        elif n in ("sid", "ds"):
            feed[n] = np.array([0], np.int64)
        elif n == "rnd":
            feed[n] = np.random.RandomState(0).randn(1, 192, TEST_FRAMES).astype(np.float32)
        elif n not in feed:
            raise NotRvc(f"unknown input {n}")
    if "float16" in str(ins[phone].type):
        feed = {k: (v.astype(np.float16) if v.dtype == np.float32 else v)
                for k, v in feed.items()}
    y = s.run(None, feed)[0]
    sr = int(round(y.size / TEST_FRAMES * 100))
    if sr not in RATES.values():
        raise NotRvc(f"sample rate {sr}")
    shutil.copyfile(path, out / "rvc.onnx")
    return {"sr": sr, "version": "v2" if dim == 768 else "v1", "f0": 1 if f0 else 0,
            "speaker": 0, "speakers": 1}


def main(model: Path, out: Path, name: str) -> int:
    say(step="load")
    try:
        import torch
        torch.set_num_threads(max(1, min(4, (os.cpu_count() or 2) // 2)))
        out.mkdir(parents=True, exist_ok=True)
        if model.suffix.lower() == ".onnx":
            meta = check_onnx(model, out)
        else:
            meta = export_pth(model, out)
        say(step="voices")
        meta = {**meta, "format": "rvc", "name": name}
        (out / "voice.json").write_text(json.dumps(meta), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        say(error=why(e), text=f"{type(e).__name__}: {e}"[:400])
        return 1
    say(done={"speakers": [{"index": 0, "name": name, "pitch_hz": 0.0}], **meta})
    return 0
