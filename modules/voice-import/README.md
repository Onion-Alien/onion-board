# Voice import (Onion Board add-on)

Turns a voice model you trained yourself with [beatrice-trainer] into AI voices you can
talk with. The Voice tab's *Import a model* sets it up the first time you import one
(about 140 MB to download, 600 MB on this PC); nothing of it runs inside the app, and
it only runs while a model is being converted.

## What it does

1. Its install makes its own `.venv` with the pinned CPU-only PyTorch, `onnx` and
   `numpy` (`requirements.txt`), then `convert.py --download` fetches beatrice-trainer's
   model code (two files, at one pinned commit, each checked against its SHA-256 in
   `convert.py`) into `trainer/`.
2. For each import the app runs
   `convert.py --ai-voices <AI voices add-on> --checkpoint <file> --out <folder>`,
   hidden and at low priority. It uses the installed AI voices add-on's own
   `tools/import_model.py`, so the model it writes is the one that add-on's version runs.
3. The checkpoint is read with `torch.load(weights_only=True)`: a file that holds code,
   not just numbers, is refused and never run.
4. The result (about 75 MB per model: `stream.onnx`, `stream4.onnx`, `speaker.onnx`,
   `voices.npz`, `voice.json`) goes to `%APPDATA%\OnionBoard\ai-voice-models\imp-…\`;
   the AI voices helper finds it through `ONIONBOARD_AI_MODELS` and
   `ONIONBOARD_IMPORTED_AI_VOICES`. Imported voices need AI voices 0.6.0 or newer.

Only Beatrice 2 checkpoints (`checkpoint_….pt.gz`) for now; RVC models are refused with
a message. Every import asks you to confirm you own the voice or have its owner's OK.

## Licences

- Model code: [beatrice-trainer] (MIT licence, Project Beatrice), downloaded at install
  with its `LICENSE`.
- PyTorch and torchaudio: BSD-style licence. onnx: Apache 2.0. numpy: BSD.

[beatrice-trainer]: https://huggingface.co/fierce-cats/beatrice-trainer
