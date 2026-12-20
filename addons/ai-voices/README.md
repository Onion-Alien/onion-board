# AI voices (optional Onion Board add-on)

Talk, and others hear a different person: your words, timing and tone in another
voice, live, on your PC's CPU. It isn't part of Onion Board or its installer; the
Voice tab's *Get AI voices* button downloads it (`AiVoices-module.zip` from this
project's `ai-voices` release, checked against GitHub's SHA-256) and
*Remove AI voices* deletes it again. Its install (`install.bat` does the same) uses
the PC's own Python 3.12, 3.13 or 3.14, or one the app downloads into the add-on's `.python`
folder (`soundboard/online/tools/pyget.py`), and makes its own `.venv` with the pinned
`onnxruntime` and `numpy`; nothing of it runs inside the app.

## How it works

```
app: mic -> talk gate -> 16 kHz -> 127.0.0.1 ──> helper.py (its own Python)
                                                   converter.py: onnxruntime, 1 thread
app: voice chain <- jitter buffer <- 24 kHz  <───  b"B" frames, 20 ms each
```

- `converter.py` runs a streaming export of a **Beatrice 2** voice conversion model:
  every causal convolution keeps its last frames as state, so each 20 ms costs only
  20 ms of new work (about 4 ms on one core of a fast desktop CPU; real-time factor
  ~0.2). Its phone extractor reads the last 16 s of your speech as context, which adds
  no wait at the start: a frame only ever looks at every 4th frame before it, so the
  graph is given just those, and costs about what 4 s of context used to. Most of a call's
  cost was onnxruntime's few microseconds per graph step, not the sums, so the export keeps
  the steps few: each convolution reads all its frames' windows in one go, and each
  attention layer has its own history input (one shared tensor had onnxruntime copy
  all of them on every call). Pitch features and the vocoder's pulse train, noise and post filter are
  numpy.
- The helper uses no CPU while you're quiet: the app sends nothing, so it sleeps.
- About 75 ms behind you: 20 ms chunks, ~32 ms of model look-ahead, a 20 ms buffer.
- With the app's *Use less CPU* (on in lite mode) the helper gets
  `ONIONBOARD_LESS_CPU=1` and uses `model/stream4.onnx`: the same weights exported to
  take 40 ms a call. The model's cost is mostly per call, so it uses about half the
  CPU of the normal model, and you're ~40 ms further behind. It keeps 4 s of context, not
  16 s. A PC whose start-up test is above 0.5 gets this model
  by itself, because the normal one can fall behind there. A download without that file
  carries on at 20 ms. The converter reads the history length and layout from the model it
  loads, so models from older downloads keep working.
- If the helper stops, the app covers you with a built-in voice preset (or your
  own voice / silence: *More options*).
- `helper.py --self-test` prints this PC's real-time factor; above 0.5 the Voice tab
  warns that games may stutter.

## The voices

`voices.json` lists them. Each is a **blend of 2–3 speakers** from the pretrained
200-speaker model, plus a formant and pitch setting, so no voice is any one real
person. Never add a voice made to sound like a real, identifiable person.

The app carries the same list (`soundboard/speech/ai/aivoicelist.py`, a test keeps them
equal) and writes it into the installed copy's `voices.json`, with the user's own
voices, so a new blend of speakers the model already has reaches old downloads
without a new release. A voice needing a speaker the model lacks is left out.
`about` and `tags` are for the app's *All voices* window.

## Reading text out loud (reader.py)

`reader.py` reads the app's typed lines with a computer voice: a translation add-on's
language voice or a Piper voice from the app's *Download voices* list (a `.onnx`, run
by `piper-tts`), or a Kokoro voice from that list (a `.bin`: the Kokoro-82M model,
int8, run by onnxruntime). Kokoro's words are turned into sounds by the espeak-ng
that comes with `piper-tts`, so it needs no package of its own; Japanese and Chinese
Kokoro voices would (misaki's), so the list doesn't have them. The app keeps one
reader running and closes it after 10 minutes unused. 0.6.0 is the first that reads
Kokoro voices.

## Licences

- Model design, training code and pretrained weights: [beatrice-trainer]
  (MIT licence, Project Beatrice). Its pretrained phone extractor was trained on
  ReazonSpeech, its base voices on LibriTTS-R (CC BY 4.0: the readers of LibriVox
  recordings, via OpenSLR), plus VocalSet and DNS-Challenge data.
- The Beatrice VST's own runtime is closed source and is **not** used here; this
  runtime is our own ONNX export (`tools/stream_model.py`).
- onnxruntime: MIT licence.
- Kokoro-82M and its voices (downloaded by the app, never in this zip): Apache 2.0;
  its French voice ff_siwis was trained on the SIWIS database (CC BY 4.0).

The model in `model/` (in the released zip; never committed) isn't this project's own
work: it's converted from Project Beatrice's pretrained models, which their repository releases under the MIT
licence (code *and* pretrained models). Their licence travels with it:
[LICENSE-beatrice.txt](LICENSE-beatrice.txt).

## Rebuilding the model (developers)

Needs torch + torchaudio and a [beatrice-trainer] checkout (with its LFS weights):

```
set BEATRICE_TRAINER=path\to\beatrice-trainer
python tools\export_model.py --out path\to\model          # stream.onnx (16 s), speaker.onnx, voices.npz
python tools\export_model.py --out path\to\model --frames 4   # stream4.onnx (4 s, Use less CPU)
python ..\..\scripts\buildtools\make_ai_voices_zip.py --model path\to\model
```

`export_model.py --checkpoint my.pt.gz` exports a model you trained yourself with
beatrice-trainer (e.g. on a free Colab GPU); point `voices.json`'s `mix` at its
speaker numbers.

The app's *Import a model* does this for users without touching `voices.json`:
the `voice-import` add-on (PyTorch) runs `tools/import_model.py`, which writes each
checkpoint into its own folder. The helper (0.6.0 and newer) lists those voices from
`ONIONBOARD_IMPORTED_AI_VOICES`, finds their folders under `ONIONBOARD_AI_MODELS`, and
loads that folder's model when such a voice is picked.

[beatrice-trainer]: https://huggingface.co/fierce-cats/beatrice-trainer
