# Voice trainer (optional Onion Board add-on)

Train an AI voice of your own from about 10 minutes of clips of one voice, then talk
in it live like the other AI voices. Training needs an **NVIDIA graphics card** (RTX 20
series or newer, 6 GB of graphics memory or more) and a driver that supports CUDA 13.0.
The voice it makes runs on your CPU.
No NVIDIA card: the Voice tab says so and links the free community notebook that trains
the same kind of voice on Google Colab instead
([w-okada/beatrice-trainer-colab](https://github.com/w-okada/beatrice-trainer-colab)).

It isn't part of Onion Board or its installer. The Voice tab's *Get the voice trainer*
(AI voices > My trained voices) downloads it (`VoiceTrainer-module.zip` from this
project's `voice-trainer` release, checked against GitHub's SHA-256), and *Remove the
voice trainer* deletes it again; voices you trained stay. Its install (`install.bat`
does the same) makes its own `.venv` with PyTorch and TorchAudio for CUDA 13.0 from
PyTorch's own package index and the other pinned packages from PyPI (about 3 GB), then
downloads beatrice-trainer, its code and pretrained weights, from the same release
(`train.py --download`, checked against the SHA-256 in `trainer.json`). Nothing of it
runs inside the app. An update (the app installs a newer one by itself) keeps the
`.venv` and `beatrice-trainer` (module.json's `"keep"`), then runs the install again:
pip brings the `.venv` to the new pins, and the trainer is downloaded again only when
`trainer.json` names a new one (its SHA-256 is written into
`beatrice-trainer\onionboard-sha256.txt`).

## How it works

```
app: your clips ─ clean (silence and noise cut out) ─> voice-training\<id>\data\
train.py --train  ─> trainerrun.py: beatrice-trainer, 10,000 steps, a save every 500
train.py --export ─> ai-voices\tools\import_model.py ─> ai-voice-models\imp-<id>\
app: one of your imported voices ─> the AI voices helper runs it on the CPU
```

- The app cleans the clips itself (`soundboard/speech/ai/voicetrainer.py`): each is cut to
  its speech (20 ms frames 12 dB above the clip's noise floor, 0.2 s kept either side),
  evened out in level and written as mono 24 kHz pieces of up to 15 s.
- `train.py --train` runs the trainer (`trainerrun.py`) as its own process, at the
  app's below-normal priority, and prints its progress as JSON lines. Stop ends it (a
  Windows job object takes everything it started); Resume (`--resume`) carries on from
  the last save. Only the newest checkpoint is kept.
- `trainerrun.py` runs beatrice-trainer's own script unchanged except: audio is read
  with soundfile, there's no TensorBoard log, and its quality score (UTMOS, which it
  would fetch from GitHub with `torch.hub` every run) is left out, so **training never
  goes online**.
- The batch size follows the card's memory (8 clips a step from 10 GB, else 4); the
  trainer's default 8 needs about 9 GB.
- GTX 16 series cards (such as the GTX 1660) train in full precision: in half
  precision, the trainer's default, their sums come out as NaN and it stops on its
  first step. Any other card whose half-precision sums go wrong is trained once more
  in full precision, from the last save.
- `train.py --export` turns the last checkpoint into a model the same way *Import a
  model* does (the AI voices add-on's `tools/import_model.py`: `stream.onnx`,
  `stream4.onnx`, `speaker.onnx`, `voices.npz`, `voice.json`) in
  `%APPDATA%\OnionBoard\ai-voice-models\imp-<id>\`, and measures the voice's own pitch
  for *Match the voice*. The app adds it to your imported voices
  (`soundboard/speech/ai/aivoiceimport.py`), so it's listed, deleted and run like those
  (the AI voices add-on 0.6.0 and newer).

## Licences

- beatrice-trainer, its training code and pretrained weights: MIT licence, Project
  Beatrice ([LICENSE-beatrice.txt](LICENSE-beatrice.txt)). Its pretrained phone
  extractor was trained on ReazonSpeech, its base voices on LibriTTS-R (CC BY 4.0).
- PyTorch: BSD licence. pyworld (`pyworld-prebuilt`, its Windows build): MIT licence.

Only train on your own voice, or a voice whose owner said yes: the wizard asks every
time.

## Releasing it (developers)

```
python scripts\buildtools\make_voice_trainer_zip.py --trainer path\to\beatrice-trainer
```

packs `BeatriceTrainer.zip` (the trainer checkout at `trainer.json`'s commit, with its
LFS weights; written into `trainer.json` with its SHA-256) and `VoiceTrainer-module.zip`
(this folder plus the AI voices add-on's `tools/`). Upload both to the `voice-trainer`
release.
