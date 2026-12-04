"""Pack what every imported RVC voice shares, for the "rvc-voices" GitHub release
(modules/voice-import: convert.py --download-rvc fetches it, rvc.py runs it).

    python scripts/buildtools/make_rvc_shared_zip.py --contentvec <folder> --rvc <checkout>
                                                     --licenses <file> [--out dist]

Run with a Python that has torch, transformers, torchfcpe 0.0.4 and onnx (not the
app's). <folder> is lengyue233/content-vec-best (config.json, pytorch_model.bin; MIT);
<checkout> is RVC-Project/Retrieval-based-Voice-Conversion-WebUI at RVC_COMMIT (MIT);
<licenses> holds the three MIT notices (ContentVec, FCPE, RVC), copied in as LICENSES.txt.

Makes <out>/rvc-voices/rvc-shared.zip:
- contentvec.graph.onnx + contentvec.f16.npz: ContentVec (wav 16 kHz -> v1 [T, 256]
  from layer 9 through its projection, v2 [T, 768] from the last layer), its weights
  in half precision beside the graph (half the download); convert.py puts them back
  as full-precision numbers on the PC
- fcpe.onnx + fcpe.npz: FCPE's network (mel -> latent) and what rvc.py's numpy front
  end and decoder need (mel basis, window, cent table, settings)
- rvc_code/infer/module/*.py: RVC's model code, for exporting a .pth (rvc_export.py)
- LICENSES.txt

Then put the zip's SHA-256 and size in modules/voice-import/convert.py (RVC_SHA,
RVC_BYTES) and upload it to the "rvc-voices" release.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

RVC_COMMIT = "81eed5e8f68b6bed1789f682fe78cdd324495afc"
CODE = ("models.py", "attentions.py", "commons.py", "modules.py", "transforms.py")
KEEP_IN_GRAPH = 1024        # small or fp16-unsafe numbers stay in the graph as they are


def export_contentvec(src: Path, tmp: Path) -> tuple[Path, Path]:
    import numpy as np
    import onnx
    import torch
    from onnx import numpy_helper
    from torch import nn
    from transformers import HubertModel

    class WithProj(HubertModel):
        def __init__(self, config):
            super().__init__(config)
            self.final_proj = nn.Linear(config.hidden_size, config.classifier_proj_size)

    class Both(nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m

        def forward(self, wav):
            o = self.m(input_values=wav, output_hidden_states=True, return_dict=True)
            return self.m.final_proj(o.hidden_states[9]), o.last_hidden_state

    m = WithProj.from_pretrained(str(src), attn_implementation="eager").eval()
    full = tmp / "contentvec.onnx"
    with torch.no_grad():
        torch.onnx.export(Both(m).eval(), (torch.randn(1, 32000),), str(full),
                          input_names=["wav"], output_names=["v1", "v2"],
                          dynamic_axes={"wav": {1: "n"}, "v1": {1: "t"}, "v2": {1: "t"}},
                          opset_version=17, dynamo=False)
    g = onnx.load(str(full))
    keep, half = [], {}
    for init in g.graph.initializer:
        a = numpy_helper.to_array(init)
        if (a.dtype == np.float32 and a.size >= KEEP_IN_GRAPH
                and np.abs(a).max() < 60000):
            half[init.name] = a.astype(np.float16)
        else:
            keep.append(init)
    del g.graph.initializer[:]
    g.graph.initializer.extend(keep)
    graph, weights = tmp / "contentvec.graph.onnx", tmp / "contentvec.f16.npz"
    onnx.save(g, str(graph))
    np.savez(weights, **half)
    return graph, weights


def export_fcpe(tmp: Path) -> tuple[Path, Path]:
    import numpy as np
    import torch
    from torchfcpe import spawn_bundled_infer_model
    m = spawn_bundled_infer_model("cpu")
    me = m.wav2mel.mel_extractor
    net = m.model.eval()
    onnx_path, npz = tmp / "fcpe.onnx", tmp / "fcpe.npz"
    with torch.no_grad():
        torch.onnx.export(net, (torch.randn(1, 300, me.mel_basis.shape[0]),), str(onnx_path),
                          input_names=["mel"], output_names=["latent"],
                          dynamic_axes={"mel": {1: "t"}, "latent": {1: "t"}},
                          opset_version=17, dynamo=False)
    np.savez(npz, mel_basis=me.mel_basis.numpy(), cent_table=net.cent_table.numpy(),
             window=torch.hann_window(me.win_size).numpy(),
             cfg=np.array([me.n_fft, me.win_size, me.hop_length, me.clip_val], np.float64),
             f0_min=np.float64(m.args_dict["model"]["f0_min"]))
    return onnx_path, npz


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--contentvec", type=Path, required=True)
    ap.add_argument("--rvc", type=Path, required=True)
    ap.add_argument("--licenses", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("dist"))
    a = ap.parse_args(argv)
    head = subprocess.run(["git", "-C", str(a.rvc), "rev-parse", "HEAD"], text=True,
                          capture_output=True, check=True).stdout.strip()
    if head != RVC_COMMIT:
        sys.exit(f"the RVC checkout is at {head}, not {RVC_COMMIT}")
    out = a.out / "rvc-voices"
    out.mkdir(parents=True, exist_ok=True)
    zpath = out / "rvc-shared.zip"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        graph, weights = export_contentvec(a.contentvec, tmp)
        fcpe, fnpz = export_fcpe(tmp)
        # stored, not deflated: the numbers barely shrink and unpacking stays fast
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
            for p in (graph, weights, fcpe, fnpz):
                z.write(p, p.name)
            for name in CODE:
                z.write(a.rvc / "infer" / "module" / name, f"rvc_code/infer/module/{name}")
            z.write(a.licenses, "LICENSES.txt")
    h = hashlib.sha256(zpath.read_bytes()).hexdigest()
    print(f"{zpath}  {zpath.stat().st_size} bytes  sha256 {h}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
