# Voice from a clip (optional Onion Board add-on)

Says a sound in the voice of a short clip: give it about 10 seconds of someone
talking and any sound on your board can be said in that voice (Edit sound → Effects →
Voice). No training, nothing uploaded: the clip and your sounds stay on your PC.

It isn't part of Onion Board or its installer. The Voice tab's *Get voice from a clip*
button downloads it (`ClipVoices-module.zip` from this project's `clip-voices`
release, checked against GitHub's SHA-256), and *Remove* deletes it again. Its install
(`install.bat` does the same) makes its own `.venv` with the pinned `onnxruntime-directml`,
`numpy` and `scipy`, then fetches the voice model (about 820 MB, in 25 MB chunks from the
same release, each checked against the SHA-256 in `pack.json`), then times this PC once
(`selftest.json`).

## How it works

```
app: the sound (16-bit WAV) ─> helper.py --convert IN --voice CLIP --out OUT ─> OUT (22 kHz)
                                 seedvc_onnx.py: Whisper encoder -> DiT (10 steps) -> BigVGAN
```

- [Seed-VC](https://github.com/Plachtaa/seed-vc) does the conversion: the sound's words
  (Whisper-small's encoder) are re-spoken by a diffusion transformer that copies the
  clip's voice (its first 10 seconds and a CAMPPlus speaker fingerprint), and BigVGAN
  turns that into sound. The sound goes in 12 s pieces that overlap by half a second.
- The networks are VoxShift's ONNX export, run by ONNX Runtime: on the graphics card
  through DirectML (any DirectX 12 card), else on the CPU. On a mid-range card a 9 s
  sound takes about 4 s (plus about 10 s to load the model); on a fast 8-core CPU about
  a minute.
- It is for sounds, said once when you save and then kept with the sound's other
  effects. Live use (your mic in this voice) needs each half-second done in under
  0.4 s; `helper.py --self-test` measures that (`live_rtf`), and the Voice tab says
  "for sounds only" when this PC can't.
- Only use a clip of your own voice, or one you have permission to use. The app asks
  you to tick that for every clip.

## Licences

- Seed-VC (code and the DiT / length regulator weights): GPL-3.0, Plachtaa.
- `seedvc_onnx.py` and `features.py` come from
  [VoxShift](https://github.com/Metrix187/voxshift) (`voxshift/ai/onnx_backend.py`,
  `voxshift/ai/features.py`, GPL-3.0, Metrix187), as does the ONNX export
  (`voxshift/ai/onnx_export.py`) the model was made with.
- Whisper-small encoder (OpenAI): Apache-2.0 ([LICENSE-Apache-2.0.txt](LICENSE-Apache-2.0.txt)).
- BigVGAN v2 22 kHz vocoder (NVIDIA): MIT ([LICENSE-BigVGAN.txt](LICENSE-BigVGAN.txt)).
- CAMPPlus speaker model (FunASR / 3D-Speaker): Apache-2.0.
- ONNX Runtime and DirectML (Microsoft): MIT / the DirectML redistributable licence,
  installed from PyPI by pip.

The add-on itself is GPL-3.0 like Onion Board; the zip carries its licence.

## Rebuilding the release (developers)

Export the model with VoxShift (`python -m voxshift export-onnx`, needs PyTorch and
its pinned Seed-VC checkout), then:

```
python ..\..\scripts\buildtools\make_clip_voices_zip.py --model path\to\whisper-small-bigvgan
```

and upload everything in `dist\clip-voices\` to the `clip-voices` release.
