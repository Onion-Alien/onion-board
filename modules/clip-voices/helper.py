"""Voice from a clip: says a sound in the voice of a short clip (Seed-VC, ONNX Runtime).

Started by the Onion Board app (never needed by hand), one job at a time:

    helper.py --download                fetch the voice model (install step)
    helper.py --self-test               how fast this PC runs it; saves selftest.json
    helper.py --convert IN --voice CLIP --out OUT [--steps N]
                                        IN said in CLIP's voice, written to OUT

IN, CLIP and OUT are 16-bit WAV files (the app writes and reads them). --convert prints
"progress 0.25" lines while it works and exits 0 when OUT is written. Nothing here goes
online but --download, and that only to the files pack.json names, each checked
against the SHA-256 written there (pack.json came in the add-on's zip, which the app
checked against GitHub's SHA-256).

The model runs on the graphics card through DirectML when the PC has a DirectX 12
card, else on the CPU (slower: about 7x the sound's length on a fast CPU).

Runs in its own Python environment (install.bat makes it): onnxruntime and the model
never touch the app itself.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import urllib.request
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = "0.1.0"
MODEL = HERE / "model"
CHUNKS = HERE / ".download"           # chunks while downloading: a retry carries on
SELFTEST = HERE / "selftest.json"
BUF = 1 << 20
LIVE_MARGIN = 0.8                     # live needs a 0.5 s block done in 0.4 s


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(BUF), b""):
            h.update(block)
    return h.hexdigest()


def load_pack() -> dict:
    return json.loads((HERE / "pack.json").read_text(encoding="utf-8"))


def model_ready() -> bool:
    try:
        files = load_pack()["files"]
    except (OSError, ValueError, KeyError):
        return False
    return all((MODEL / f["path"]).is_file()
               and (MODEL / f["path"]).stat().st_size == f["size"] for f in files)


def _fetch(url: str, path: Path, size: int, sha: str, on_bytes) -> None:
    """One chunk, carried on from where a cut-off try stopped (HTTP Range); kept only
    when its SHA-256 matches. Raises OSError / ValueError."""
    for attempt in range(1, 5):
        have = path.stat().st_size if path.exists() else 0
        if have > size:
            path.unlink()
            have = 0
        try:
            if have < size:
                req = urllib.request.Request(url, headers={"User-Agent": "OnionBoard-clip-voices",
                                                           "Range": f"bytes={have}-"})
                # https_proxy (the app's relay) is honoured by urllib
                with urllib.request.urlopen(req, timeout=30) as r, \
                        open(path, "ab" if r.status == 206 else "wb") as f:
                    if r.status != 206:
                        on_bytes(-have)        # the server sent all of it again
                    while block := r.read(BUF):
                        f.write(block)
                        on_bytes(len(block))
            if _sha256(path) == sha:
                return
            on_bytes(-path.stat().st_size)
            path.unlink()
        except OSError:
            if attempt == 4:
                raise
            time.sleep(min(2 ** attempt, 15))
    raise ValueError(f"{path.name} is damaged (its checksum is wrong)")


def _assemble(pack: dict) -> None:
    """The chunks, one after the other, cut back into the model's files; each checked
    against its SHA-256, then moved into model/ together."""
    staging = HERE / "model.new"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    chunks = iter(pack["chunks"])
    src, left = None, 0
    try:
        for f in pack["files"]:
            name = Path(f["path"]).name           # a plain file name, nothing else
            h, remaining = hashlib.sha256(), int(f["size"])
            with open(staging / name, "wb") as out:
                while remaining:
                    if left == 0:
                        if src:
                            src.close()
                        c = next(chunks)
                        src, left = open(CHUNKS / Path(c["name"]).name, "rb"), int(c["size"])
                    block = src.read(min(BUF, remaining, left))
                    if not block:
                        raise ValueError("a chunk is shorter than it should be")
                    out.write(block)
                    h.update(block)
                    remaining -= len(block)
                    left -= len(block)
            if h.hexdigest() != f["sha256"]:
                raise ValueError(f"{name} is damaged (its checksum is wrong)")
    finally:
        if src:
            src.close()
    old = MODEL.with_name(MODEL.name + ".bak")
    if old.exists() and not MODEL.exists():
        old.rename(MODEL)
    if MODEL.exists():
        if old.exists():
            shutil.rmtree(old)
        MODEL.rename(old)
    try:
        staging.rename(MODEL)
    except OSError:
        if old.exists() and not MODEL.exists():
            old.rename(MODEL)
        raise


def download(on_line=print) -> int:
    if model_ready():
        on_line("The voice model is already here.")
        return 0
    try:
        pack = load_pack()
        base = str(pack["base_url"])
    except (OSError, ValueError, KeyError):
        on_line("This copy of the add-on doesn't say where to get its model.")
        return 1
    if not base.startswith("https://github.com/"):
        on_line("This copy of the add-on names a download it can't use.")
        return 1
    total = int(pack["total_size"])
    CHUNKS.mkdir(exist_ok=True)
    done = [sum((CHUNKS / c["name"]).stat().st_size for c in pack["chunks"]
                if (CHUNKS / c["name"]).is_file())]
    shown = [0.0]

    def on_bytes(n: int):
        done[0] = max(0, done[0] + n)
        if time.monotonic() - shown[0] > 1.0:
            shown[0] = time.monotonic()
            on_line(f"Downloading the voice model: {min(done[0], total) * 100 // total} %")

    on_line(f"Downloading the voice model (about {total / 1e6:.0f} MB)…")
    try:
        for c in pack["chunks"]:
            name = Path(c["name"]).name
            _fetch(base + name, CHUNKS / name, int(c["size"]), c["sha256"], on_bytes)
        on_line("Checking the voice model…")
        _assemble(pack)
    except OSError as e:
        on_line(f"Couldn't download the voice model ({e}). If downloads are switched "
                "off in Settings > Privacy & security, switch them on and try again.")
        return 1
    except (ValueError, StopIteration) as e:
        shutil.rmtree(CHUNKS, ignore_errors=True)
        on_line(f"The download was damaged ({e}); try again.")
        return 1
    shutil.rmtree(CHUNKS, ignore_errors=True)
    on_line("Voice model ready.")
    return 0


def read_wav(path: str):
    import numpy as np
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("not a 16-bit WAV")
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
        ch, rate = w.getnchannels(), w.getframerate()
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, rate


def write_wav(path: str, x, rate: int) -> None:
    import numpy as np
    y = (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2")
    tmp = path + ".part"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(y.tobytes())
    os.replace(tmp, path)


def convert(src: str, clip: str, out: str, steps: int) -> int:
    import seedvc_onnx as S
    x, rate = read_wav(src)
    ref, ref_rate = read_wav(clip)
    print("status loading", flush=True)
    m = S.Model(MODEL)
    print(f"status running {'gpu' if m.on_gpu else 'cpu'}", flush=True)
    y = S.convert(m, x, rate, ref, ref_rate, steps,
                  progress=lambda f: print(f"progress {f:.3f}", flush=True))
    write_wav(out, y, m.sr)
    print("done", flush=True)
    return 0


def self_test() -> dict:
    """How this PC runs the model: on the graphics card or not, how long a sound takes
    for its length (convert), and whether live use (0.5 s blocks) would keep up."""
    import numpy as np
    import seedvc_onnx as S
    m = S.Model(MODEL)
    rng = np.random.default_rng(1)
    t = np.arange(16000 * 4) / 16000
    # a voice-like test signal: a buzz moving between 110 and 220 Hz, with noise
    f0 = 165 + 55 * np.sin(2 * np.pi * 0.7 * t)
    x = (0.3 * np.sign(np.sin(2 * np.pi * np.cumsum(f0) / 16000))
         + 0.02 * rng.standard_normal(len(t))).astype(np.float32)
    S.convert(m, x[:16000], 16000, x, 16000, 2)                      # warm up
    t0 = time.perf_counter()
    S.convert(m, x, 16000, x, 16000)
    sound_rtf = (time.perf_counter() - t0) / 4.0
    st = S.Streamer(m, 16000, S.live_config())
    st.set_reference(x, 16000)
    n = st.block_frame
    times = []
    for i in range(4):
        st.process_block(x[(i % 4) * n // 2: (i % 4) * n // 2 + n])
        times.append(st.last_infer_ms / 1000.0)
    live_rtf = min(times[1:]) / S.LIVE["block_time"]
    res = {"version": VERSION, "gpu": m.on_gpu, "sound_rtf": round(sound_rtf, 3),
           "live_rtf": round(live_rtf, 3), "live": bool(m.on_gpu and live_rtf < LIVE_MARGIN)}
    tmp = SELFTEST.with_suffix(".part")
    tmp.write_text(json.dumps(res), encoding="utf-8")
    os.replace(tmp, SELFTEST)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", action="store_true", help="fetch the model and exit")
    ap.add_argument("--self-test", action="store_true", help="time this PC, save selftest.json")
    ap.add_argument("--convert", metavar="IN")
    ap.add_argument("--voice", metavar="CLIP")
    ap.add_argument("--out", metavar="OUT")
    ap.add_argument("--steps", type=int, default=0)
    args = ap.parse_args(argv)
    if args.download:
        return download(lambda s: print(s, flush=True))
    if not model_ready():
        print("error the voice model isn't downloaded: press Install again", flush=True)
        return 2
    if args.self_test:
        try:
            print(json.dumps(self_test()), flush=True)
        except Exception as e:  # noqa: BLE001 - a failed test only means "no speed known"
            print(f"self-test failed: {e}", flush=True)
        return 0                     # (an install step: never fails the install)
    if args.convert and args.voice and args.out:
        import seedvc_onnx as S
        try:
            return convert(args.convert, args.voice, args.out, args.steps or S.STEPS)
        except MemoryError:
            print("error not enough free memory: close a big program and try again", flush=True)
            return 3
        except Exception as e:  # noqa: BLE001 - the app shows this line
            print(f"error {e}", flush=True)
            return 1
    ap.error("nothing to do (Onion Board starts this with --convert)")
    return 2


if __name__ == "__main__":
    sys.exit(main())
