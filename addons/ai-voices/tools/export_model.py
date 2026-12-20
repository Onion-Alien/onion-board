"""Export the AI voices model for the add-on (dev tool: needs torch + a trainer checkout).

    set BEATRICE_TRAINER=path\\to\\beatrice-trainer
    python export_model.py [--checkpoint my_voices.pt.gz] [--out model] [--frames 4]

Writes into --out:
    stream.onnx   the streaming converter (fp32, ~38 MB), 2 frames (20 ms) a call, with
                  16 s of phone-extractor history; with --frames 4, stream4.onnx instead:
                  the lighter model (40 ms a call, the same weights, 4 s of history) the
                  helper uses with Use less CPU. --history changes how many frames it keeps
    speaker.onnx  speaker embedding -> the vocoder's attention keys/values
    voices.npz    all speakers in the checkpoint (or only voices.json's with --only-used),
                  plus the formant table
and model.zip of all three, printing its size and SHA-256 for voices.json's "model".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

import numpy as np
import torch

import stream_model
from beatrice import load
from stream_model import SpeakerNet, StreamNet

HERE = Path(__file__).resolve().parent
HISTORY = {2: 1600, 4: 400}   # frames per call -> frames of self-attention history


def prepare(checkpoint: Path | None):
    """The checkpoint's networks, weight norm folded in, ready to export."""
    net, pe, pi = load(checkpoint)
    net.merge_weights()
    pe.merge_weights()
    pi.merge_weights()
    stream_model.MERGED = True
    return net


def export_stream(net, out: Path, frames: int = 2, history: int | None = None) -> Path:
    """stream.onnx (2 frames a call) or stream{frames}.onnx, plus speaker.onnx, into `out`."""
    history = history or HISTORY[frames]
    if history % 4:
        raise ValueError("history must be a multiple of 4: each of the 4 phases keeps a quarter")
    T = frames
    sn, spkn = StreamNet(net, history, T).eval(), SpeakerNet(net).eval()
    states = sn.state_names()
    with torch.inference_mode():
        kv = spkn(net.key_value_speaker_embedding.weight[0].view(384, 128))
    args = (torch.zeros(1, 1, 240 + 160 * (T - 1)), torch.zeros(T, 449),
            torch.zeros(T, history // 4 + 1), torch.zeros(256), kv, net.vq.codebooks[0].float(),
            torch.tensor(0.0), *sn.zero_states())
    path = out / ("stream.onnx" if T == 2 else f"stream{T}.onnx")
    with torch.no_grad():
        torch.onnx.export(sn, args, str(path),
                          input_names=["wav", "pfeat", "mask", "spk", "spk_kv", "codebook",
                                       "shift"] + states,
                          output_names=["ir_amp", "ir_phase", "aper", "post", "hz", "uv"]
                          + ["n" + s for s in states],
                          opset_version=20, dynamic_axes={"codebook": {0: "K"}}, dynamo=False)
        torch.onnx.export(spkn, (torch.zeros(384, 128),), str(out / "speaker.onnx"),
                          input_names=["kv"], output_names=["spk_kv"], opset_version=17,
                          dynamo=False)
    return path


def write_voices(net, out: Path, ids: list[int] | None = None) -> None:
    """voices.npz: the speakers `ids` (all of them by default) and the formant table."""
    if ids is None:
        ids = list(range(net.embed_speaker.weight.shape[0]))
    idx = torch.tensor(ids)
    np.savez_compressed(
        out / "voices.npz", ids=np.array(ids),
        embed=net.embed_speaker.weight[idx].detach().numpy().astype(np.float16),
        formant=net.embed_formant_shift.weight.detach().numpy().astype(np.float16),
        kv=net.key_value_speaker_embedding.weight[idx].detach().numpy().astype(np.float16),
        codebooks=net.vq.codebooks[idx].numpy().astype(np.float16),
        ir_window=net.vocoder.ir_window.detach().numpy().astype(np.float32))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", type=Path)
    ap.add_argument("--out", type=Path, default=HERE / "model")
    ap.add_argument("--voices", type=Path, default=HERE.parent / "voices.json")
    ap.add_argument("--frames", type=int, default=2, choices=(2, 4),
                    help="10 ms frames per call: 2 (stream.onnx) or 4 (stream4.onnx)")
    ap.add_argument("--history", type=int,
                    help="10 ms frames of self-attention history (default: 1600 with "
                         "--frames 2, 400 with --frames 4)")
    ap.add_argument("--only-used", action="store_true",
                    help="write only the speakers listed in --voices into voices.npz")
    a = ap.parse_args()
    if (a.history or HISTORY[a.frames]) % 4:
        ap.error("--history must be a multiple of 4: each of the 4 phases keeps a quarter")
    a.out.mkdir(parents=True, exist_ok=True)
    net = prepare(a.checkpoint)
    export_stream(net, a.out, a.frames, a.history)
    ids = None
    if a.only_used:
        voices = json.loads(a.voices.read_text(encoding="utf-8"))["voices"]
        ids = sorted({int(s) for v in voices for s, _w in v["mix"]})
    write_voices(net, a.out, ids)
    z = a.out / "model.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in ("stream.onnx", "speaker.onnx", "voices.npz"):
            zf.write(a.out / name, name)
    data = z.read_bytes()
    print(json.dumps({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}))


if __name__ == "__main__":
    main()
