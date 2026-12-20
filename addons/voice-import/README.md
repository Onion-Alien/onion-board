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

Every import asks you to confirm you own the voice or have its owner's OK.

## RVC voices (for sounds only)

An RVC v1 or v2 model (`.pth`, or an `.onnx` that RVC exported) is imported as a voice
for sounds (Edit sound → Effects → Voice), not for talking live: on a CPU it is too slow
for that. Its `.index` file isn't used.

1. The first RVC import runs `pip install -r requirements.txt` again (adds ONNX Runtime
   to an older install), then `convert.py --download-rvc`: `rvc-shared.zip` (about
   230 MB) from this project's `rvc-voices` GitHub release, checked against its SHA-256
   in `convert.py`, unpacked into `rvc-shared\` (ContentVec, FCPE, RVC's model code).
2. `convert.py --rvc <file> --out <folder>` (`rvc_export.py`) reads a `.pth` with
   `torch.load(weights_only=True)` (a file that holds code is refused) and exports it to
   `rvc.onnx` with RVC's own model code; an `.onnx` is test-run and copied.
3. A sound is said with `rvc.py --say` (ONNX Runtime and numpy only): ContentVec
   features, FCPE pitch, then the voice's `rvc.onnx`. Voices live in
   `%APPDATA%\OnionBoard\ai-voice-models\rvc-…\` and `rvc-voices.json`, apart from the
   AI voices helper's list.

`scripts/buildtools/make_rvc_shared_zip.py` builds `rvc-shared.zip`.

## Licences

- Model code: [beatrice-trainer] (MIT licence, Project Beatrice), downloaded at install
  with its `LICENSE`.
- RVC's model code ([RVC-Project]), [ContentVec] and [FCPE]: MIT licences, in
  `rvc-shared\LICENSES.txt`.
- PyTorch and torchaudio: BSD-style licence. onnx: Apache 2.0. ONNX Runtime: MIT.
  numpy: BSD.

[beatrice-trainer]: https://huggingface.co/fierce-cats/beatrice-trainer
[RVC-Project]: https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI
[ContentVec]: https://github.com/auspicious3000/contentvec
[FCPE]: https://github.com/CNChTu/FCPE
