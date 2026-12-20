# Pocket TTS (optional Onion Board add-on)

A computer voice that sounds like a short clip you give it: type a line and it's read
out in that voice, on your PC's CPU. It isn't part of Onion Board or its installer;
the *Get Pocket TTS* button under AI voices → Computer voices downloads it
(`PocketTts-module.zip` from this project's `pocket-tts` release, checked against
GitHub's SHA-256) and *Remove* deletes it again. Its install uses the PC's own Python
3.12-3.14 (or one the app downloads, like the AI voices add-on) and makes its own
`.venv` with the pinned `onnxruntime`, `numpy` and `sentencepiece`.

## How it works

- `engine.py` runs in the add-on's own Python. The app sends it one JSON line at a
  time: make a voice from a clip, or read a line in a voice (see its docstring).
- **Making a voice:** the app reads your clip (WAV, MP3, FLAC or OGG), makes it
  24 kHz mono, keeps at most 30 s of it and hands that to the model's audio
  encoder. What comes out (a `.npy` of numbers, not audio) is the voice; the copy of
  the clip is deleted. Your clip is never uploaded anywhere.
- **Reading a line:** the text goes through the model's text side, then its
  language model makes the speech a frame (80 ms) at a time, and its decoder turns
  that into sound. About 6x faster than real time on 2 cores of a fast desktop CPU.
- Every clip needs the box *I own this voice or have permission to use it* ticked.
  Kyutai's terms forbid cloning a voice without the person's explicit consent.
- English only for now.

## Licences

- Model: [Pocket TTS](https://huggingface.co/kyutai/pocket-tts) by Kyutai, weights
  licensed CC BY 4.0. Its ONNX export with int8 weights:
  [KevinAHM/pocket-tts-onnx](https://huggingface.co/KevinAHM/pocket-tts-onnx)
  (CC BY 4.0), the `english_2026-04` files. Changes: none (the files are as
  published, re-hosted on this project's release).
- `engine.py`: this project's own code (GPL-3.0, like Onion Board), written from
  how the export's files fit together.
- onnxruntime: MIT. numpy: BSD-3-Clause. sentencepiece: Apache-2.0.

The model in `model/` (in the released zip; never committed) isn't this project's
work. [LICENSE-pocket-tts.txt](LICENSE-pocket-tts.txt) says where it comes from and
under which licence.

## Packing it (developers)

`python scripts/buildtools/make_pocket_tts_zip.py` downloads the pinned model files
from Hugging Face, checks each one's SHA-256 and writes `dist/PocketTts-module.zip`.
