# Developing, building and reinstalling

The loop for changing Onion Board, from edit to a reinstalled app. Written so an
AI agent can follow it headless; humans can too. Commands are run from the repo
root in PowerShell unless noted.

## 1. One-time setup

```powershell
py -3.13 -m venv .venv                 # Python 3.12+ works
.venv\Scripts\pip install -r tools\requirements\requirements.txt -r tools\requirements\requirements-dev.txt
git config core.hooksPath .githooks    # secrets check, commit times in UTC (required)
git config merge.langjson.driver "python tools/merge_json.py %O %A %B"   # catalogs merge by key (precommit sets it too)
```

`tools\requirements\requirements.txt` and `requirements-dev.txt` beside it list every package with its SHA-256
hashes, so pip only installs the exact files they name. Don't edit them by hand: change
the pin in `requirements.in` (the app) or `requirements-dev.in` (the tools), then
rebuild both (Dependabot does the same for its bumps):

```powershell
.venv\Scripts\pip install pip-tools
cd tools\requirements
..\..\.venv\Scripts\pip-compile --allow-unsafe --generate-hashes --strip-extras requirements.in
..\..\.venv\Scripts\pip-compile --allow-unsafe --generate-hashes --strip-extras requirements-dev.in
cd ..\..
```

`tools\pinbump\requirements.in` works the same way. The GitHub Actions the workflows
use are pinned to commit hashes, with the version in a comment; Dependabot bumps both.

Build tools: g++ for the native audio (below) and step 4, Inno Setup only for step 4:

```powershell
winget install BrechtSanders.WinLibs.POSIX.UCRT   # MinGW-w64 g++: obengine.dll, obdsp.dll, obmic.dll
winget install JRSoftware.InnoSetup    # for OnionBoardSetup.exe
```

**Every sound plays in the native engine**, so a source run needs it built once (and again
after a change under `engine\native\engine\` or `engine\native\dsp\`):
`.venv\Scripts\python tools\buildtools\build_engine.py` writes `build\engine\obengine.dll`.
Without it the app still opens, says the playback engine is missing, and plays nothing.
`.venv\Scripts\python tools\buildtools\build_dsp.py` writes `build\dsp\obdsp.dll`, the
audio maths every filter and effect runs on (the app needs it: there's no Python stand-in;
the tests build it themselves when it's missing or older than its C++).

*Straight into my mic* runs from source too once the effect is built:
`.venv\Scripts\python tools\directmic\build_directmic.py` writes `build\directmic\obmic.dll`
(g++ on `PATH`, winget's WinLibs folder, or `MINGW_GXX`); `--testhost` also builds
`testhost.exe` for the tests.

YouTube's player challenge uses Deno, Node or Bun if one is installed; otherwise a
source run uses the QuickJS the build ships once `.venv\Scripts\python tools\buildtools\fetch_qjs.py`
has put it in `build\qjs\` (pinned release, SHA-256-checked). Without either, yt-dlp
goes without (fewer YouTube formats).

Clean mic (Settings → Audio) needs RNNoise: a source run finds it once
`.venv\Scripts\python tools\buildtools\fetch_rnnoise.py` has put `rnnoise.dll` in
`build\rnnoise\` (built with MinGW-w64's gcc from Xiph's pinned source and model, both
SHA-256-checked; about 30 s the first time). Without it
its card says Clean mic isn't in this copy, and its tests on the real library are skipped.

A `.venv` can't be moved or copied to another folder (its launchers hard-code the
path). If the repo moves, delete `.venv` and recreate it. The same goes for a
module's own `.venv` (e.g. `addons\live-voice\.venv`: recreate it with that
module's `install.bat` or `pip install -r requirements.txt`).

## 2. Change the code

- Layout: [CODE.md](CODE.md) → *Code layout*. Rules: [CONTRIBUTING.md](../.github/CONTRIBUTING.md)
  (audio callbacks, UI thread, tests).
- Anything user-visible gets a changelog line: [docs/changelog.d/README.md](changelog.d/README.md).

### The Triggers tab (Onion Watch)

The Triggers tab is the [Onion Watch](https://github.com/Onion-Alien/onion-watch)
add-on, a separate project. Onion Board's side is `features/triggers/triggerstab.py` (the tab, Hoot
and the download), `features/triggers/triggershost.py` (the host interface the add-on talks to;
`modules.TRIGGERS_API` is the version of it this app can host) and `watchaddon.py`
(its releases).

- **Try an unreleased build:** build its zip (`scripts\build_module.py` in that repo)
  and start Onion Board with `ONIONBOARD_ONION_WATCH_ZIP` set to it. *Add Onion Watch to this tab*
  and the update check then use that file instead of GitHub.
- **It can only import what the built app ships** (it has no pip): the standard
  library, numpy, soxr, PySide6's QtCore / QtGui / QtWidgets, and of scipy only
  `scipy.fft` and `scipy.ndimage` (why: the comment above the PyInstaller call in
  `tools\build.ps1`; `scipy.special`, which both import, is a four-function stand-in,
  `tools/buildtools/rthook_scipy.py`). The app itself never imports scipy; its filters are
  `engine/dsp/dsp.py`.
- **Never drop a part a released Onion Watch lists in its `imports`**: everyone still
  on that version would lose the tab. `RELEASED_WATCH_IMPORTS` in
  `tests/addons/test_triggers_module.py` fails if `tools\build.ps1` stops shipping one; add each
  new release's list there.
- **Check a build runs it:** `OnionBoard.exe --selftest-addon <zip>` (`tools\build.ps1` does
  it when `ONIONBOARD_ONION_WATCH_ZIP` is set). Before a release, run it on the newest
  *released* Onion Watch zip too, not only one built from its main.

## 3. Check it (headless)

```powershell
.venv\Scripts\ruff check .
.venv\Scripts\python -m pytest -q tests\<area>\test_<module>.py
.venv\Scripts\python tools\check_sensitive.py
```

Or the quick checks (ruff, the sensitive scan, translations, CODE.md) in one go,
`tools\precommit.ps1`, before every commit. It runs no tests: push, and CI runs the
test files your change needs. `precommit.ps1 -Tests` runs those same files here, for
when you need the answer before pushing. Don't run the whole suite (`-All`) locally:
CI runs it on main after every merge and every night.

The tests sit in a folder for the part of the app they check (`tests/engine/`, `tests/ui/`,
`tests/core/`, `tests/online/`, `tests/library/`, `tests/voice/`, ... one `test_<module>.py`
per module or feature, file names unique across the folders). A new test goes in the folder
of the part it checks. What the tests share stays at the top of `tests/`: `conftest.py`, the
helper modules (`enginemix.py`, `offwindows.py`, ...) and `golden/`. `conftest.py` puts each
of those folders on `sys.path` after the repo root, so a test can still `import` another
test or helper by its bare name, and a folder named like a real package (`tests/engine/`,
`tests/site/`) never stands in for it. A test file dropped straight into `tests/` runs too.

The tests are fully headless: `tests/conftest.py` forces Qt's `offscreen`
platform and a separate single-instance name, and never touches the real
`%APPDATA%\OnionBoard`. No window appears and no global hotkey is registered.
`sounddevice.OutputStream` is swapped for a silent stand-in that runs the
callback at the device's pace but plays nothing, so no test is ever heard on
the speakers or headphones (set `ONIONBOARD_TEST_REAL_AUDIO=1` to
opt out).
They're safe to run while someone is using the PC.
Every `Engine` in the suite plays on the native playback engine (`tests/enginemix.py` reads
its blocks with no device). The audio maths lives only in C++ (`engine/native/`): there is no Python
copy to compare against, so the tests check what comes out (finite, no clicks, level,
length) and `tests/engine/test_no_python_dsp.py` keeps Python DSP from coming back.

Every `Engine` a test makes plays on the real native playback engine
(`build\engine\obengine.dll`, with the audio maths' `build\dsp\obdsp.dll`): the first
test run builds them when they're missing (about 25 s, `tools\buildtools\build_engine.py`
and `build_dsp.py`, needs MinGW-w64's g++). Its lanes never open
a real device: a test reads what a lane mixes with `tests/enginemix.py`'s `mix()`.

**The mic effect** (`engine/native/directmic/`, `engine/mic/directmic.py`) has checks of its
own. CI's `mic-effect` job runs the first three on a PR that touches the effect:

| Command | What it checks |
|---|---|
| `tools\directmic\build_directmic.py --testhost`, then `pytest tests\engine\test_directmic.py` | the real DLL in `testhost.exe`, loaded the way Windows does; never a real mic or the registry (the DLL tests are skipped until it's built) |
| `tools\directmic\check_directmic.py` | the C++ without running it: g++ warnings as errors, GCC's static analyzer, cppcheck (WinLibs ships it). Run it before pushing C++ changes |
| `tools\directmic\build_directmic.py --fuzz`, then `tools\directmic\fuzz_directmic.py [seconds] [workers]` | `fuzzhost.exe` (sanitizer traps on) throws hostile and half-written ring files at the effect; `fuzzhost --lead` replays a late board block by block and checks the effect's lead grows just enough and comes back |
| `tools\directmic\sim_directmic.py` | the admin install / uninstall against a fake registry, killed at every write (and the mic helper at every step): the mic must always end up as it started. **Run it after changing the install / uninstall or the ring layout** |

**Not on Windows?** The suite also runs on Linux and macOS: `tests/offwindows.py`
stands in for Windows' registry (every key missing) and DLLs (every call fails), so the
app imports, and tests marked `@pytest.mark.windows` (or a file's `pytestmark`) are
skipped. Everything else (mixing, effects, config, the windows on Qt's offscreen
platform) runs as on Windows. CI runs the Linux tests only when asked:
`gh workflow run checks.yml -f linux=true`. On Debian / Ubuntu:

```sh
sudo apt-get install libportaudio2 libsndfile1 libegl1 libxkbcommon0 libgl1 libfontconfig1 libdbus-1-3 \
  libpulse0 libx11-xcb1 libxrandr2
python3 -m venv .venv
.venv/bin/pip install -r tools/requirements/requirements-dev.txt
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest
```

`-m windows` or `-m "not windows"` picks either set on any system. Mark a test
`windows` only when it fails off Windows because of Windows itself (its registry, a
DLL, a Windows-only process or file), never to hide a real failure; anything that
changes Windows (the mic effect, the registry) is still checked only on Windows.

To iterate faster, run just the file you touched, e.g.
`.venv\Scripts\python -m pytest -q tests\engine\test_engine.py`; CI runs the rest.
`python tools\pick_tests.py` lists the test files your branch's
changes need (what a PR runs on CI). The full suite runs on 4 workers (pytest-xdist,
about 10 minutes on a fast PC); one or two files run in a single process. `-n 2` caps the workers (say, while a
game is running) and `-n 0` turns them off. You don't need to rebuild to see a change: `tools\run.bat` runs
from source.

Keeping it fast: Windows takes ~2 s to refuse a connection to a closed port, even
on 127.0.0.1, and `localhost` tries `::1` first (hence the tests' `closed_port()` /
`ipv4_only()` helpers in `tests/conftest.py`). `--durations=20` shows what's slow (CI lists them on every run).

Hangs and flakes: a test still running after 2 minutes is hung; every thread's stack
is printed and its worker stopped (`faulthandler_timeout` in `pyproject.toml`, and
`tests/hardexit.py`, which ends one that can't exit by itself), and the run goes on.
Python's collector stays off in the tests (`gc.disable` in `conftest.py`): one that needs
it puts it back as it was, or a later collection on some thread can lock up with Qt. Wall-clock audio timing tests carry `conftest.real_pc_timing`: CI's
shared runners stall a thread as long as the hitch they measure, so they run on a
real PC only. Something a test makes that a thread of its own (or Qt's) calls back
into is stopped after the test (`_STOP_AFTER_TEST` in `conftest.py`), as the app
stops it when its tab goes. A test that needs `time.sleep`, `threading.Thread` and
the like faked gives only the module under test a fake one (`conftest.own_module`,
`own_time`): patched on the real module, every leftover thread in the worker spins
or never starts. A wait on another thread polls until done (with a generous limit)
instead of sleeping a fixed time. `PYTEST_XDIST_AUTO_NUM_WORKERS=N` sets the workers
for the whole suite (8 on CI's 4 cores measured no faster than 4: runners differ by
up to 2x from run to run, so compare runs started at the same time).

Boxes in tests: `QMessageBox.question` / `warning` / … answer Cancel (or OK) by
themselves. The shared small modals (`modalframe.confirm`, `ask_text`, `ask_choice`,
`notice`) don't: one a test didn't answer fails it at once, naming the box and its title
(it used to wait in `exec()` forever and take its worker down). Answer them in order with
the `modal_answers` fixture: `modal_answers.add("confirm", True).add("ask_text", "Boom")`
(None is Cancel); `modal_answers.seen` lists what opened as (kind, title, words).

### How heavy is it (the performance suite)

`.venv\Scripts\python -m tools.perf --tier quick` (~1.5 min) runs the real app in a child
process on a throwaway profile, offscreen with fake audio devices, steps it through
idle, tray, imports, plays, previews, tabs, dialogs, the voice changer and a leak
loop, and writes `report.md`: CPU, RAM, threads, handles, disk writes and audio
callback lateness per step. `--tier full` is longer, `--watch-src <onion-watch
checkout>` adds the Triggers add-on and standalone Onion Watch, `--compare
old\report.json` shows before → after, and over `tools\perf\budgets.json` it exits 1. It
isn't part of pytest. Tiers, scenarios and how to read it:
[tools/perf/README.md](../tools/perf/README.md).

### What voice chat does to the sounds (the bench)

`tools\voicetests\codec_bench.py` runs sounds through each voice chat's codec, and with
`--defaults` through its own mic cleanup and voice gate as the game ships it
(`--list` shows every profile: the games it covers, its settings and whether
they're measured, sourced or estimated). `tools\voicetests\dest_fit.py` ranks the
*Who's listening* modes for each game. The cleanup is the real WebRTC / RNNoise
code, which lives in a separate environment so the app's stays lean:

```powershell
py -3.13 -m venv .venv-bench
.venv-bench\Scripts\pip install -r tools\requirements\requirements-bench.txt
.venv-bench\Scripts\python tools\voicetests\codec_bench.py --library --defaults
```

The real-world checks play test signals into the virtual cable (they need it
installed, even if you normally send your sounds elsewhere), so they aren't
headless: mute your mic in the app and stay out of calls that use the cable.
`tools\voicetests\game_capture.py` (which device Windows gives a game, its resampling, ducking;
with no flags it only reports), `tools\voicetests\steam_voice_roundtrip.py` (Steam's own voice
codec, one PC, one account), `tools\voicetests\discord_roundtrip.py` and `tools\voicetests\game_roundtrip.py` (a
friend records the game on their end). The stacks, their sources and what the
bench found: [GAME-VOICE.md](GAME-VOICE.md).

**Launching the real app is not headless.** It opens a window, grabs global
hotkeys and opens audio devices: `tools\run.bat`, `python -m soundboard`,
`OnionBoard.exe` and the installer all do (agents: ask first, CLAUDE.md).

## 4. Build the app and the installer

```powershell
powershell -ExecutionPolicy Bypass -File tools\build.ps1
```

This produces:

| output | what |
|---|---|
| `dist\OnionBoard\OnionBoard.exe` | the one-folder app (PyInstaller), with `LICENSE.txt` and `THIRD-PARTY-NOTICES.txt` beside it |
| `dist\OnionBoardSetup.exe` | the installer (Inno Setup). Skipped with a warning if Inno Setup isn't installed |
| `dist\com.onionalien.onionboard.streamDeckPlugin` | the Stream Deck plugin (`addons/streamdeck/`), packed by Elgato's CLI through `npx` (`tools\buildtools\pack_streamdeck.py`, after the installer). Skipped with a warning without Node.js |

`-AppDir <dir>` and `-InstallerDir <dir>` also copy those results elsewhere,
e.g. `tools\build.ps1 -AppDir ..\App -InstallerDir ..\Installer`.

Rebuilds are incremental: PyInstaller reuses its analysis cache in `build\`.
`-Clean` starts from scratch (do this for a release, or if a build misbehaves).
`-NoInstaller` stops after the app folder and skips the Inno Setup compression.

Tor isn't part of the build: the app downloads it when asked (`soundboard\online\tools\torget.py`,
which pins the version and SHA-256 and says how to move to a newer Tor; the
installer's *Private connection (Tor)* box runs `OnionBoard.exe --get-tor`). To try
Tor mode from source without pressing *Get Tor*, `tools\buildtools\fetch_tor.py` unpacks the
same files into the gitignored `vendor\tor`.

Build steps, in order: `tools\buildtools\build_bootloader.ps1` (only when `.venv` has
PyInstaller's stock bootloader: rebuilds PyInstaller with one compiled here by
MinGW-w64's gcc, as virus scanners flag the stock one, which is in thousands of
programs, some of them malware; that build is then `-Clean`. Without gcc this step
warns and the build falls back to the stock bootloader, so a dev build still works —
install gcc for a clean release build),
`tools\buildtools\version_info.py` (the .exe's version resource),
`tools\directmic\build_directmic.py` (the mic effect; the build stops
if g++ is missing), `tools\buildtools\build_dsp.py` and `tools\buildtools\build_engine.py`
(the audio maths and the playback engine), `tools\buildtools\fetch_qjs.py` (QuickJS for YouTube, bundled in
`_internal\qjs\`), `tools\buildtools\fetch_rnnoise.py` (RNNoise for Clean mic, bundled
in `_internal\rnnoise\`), `tools\buildtools\build_michelper.py` (the mic helper `obmichelper.exe`,
a `--console` build whose Python archive sits beside the .exe rather than appended to
it — both to avoid antivirus false positives; it warns, but still builds, on the stock
bootloader), PyInstaller (bundles `tools\packaging\installer\install-vbcable.ps1` and
`assets\onionboard.ico` as data, both at the root of `_internal\`, `obmic.dll` in
`_internal\directmic\`, `obdsp.dll` in `_internal\dsp\` and `obengine.dll` in `_internal\engine\`),
`tools\buildtools\vc_runtime.py` (overwrites any older copy of the C++ runtime, `msvcp140.dll`
and the rest, with the newest, PySide6's own: an older one from the build PC stops the
app at start with "The specified procedure could not be found"; it also adds two runtime
DLLs from the build PC's Windows that only the voice add-ons' PyTorch needs, and deletes any
ICU DLL another program on PATH slipped in, as Qt uses Windows' own; PyInstaller
itself runs with only Windows' folders on PATH),
`tools\buildtools\prune_build.py` (removes the parts of Qt the app never loads — QML, 3D,
charts, the web engine, unused image formats, translations — by walking the DLL import tables,
sounddevice's PortAudio builds for other systems, and scipy's own OpenBLAS, which the two parts
of scipy that ship don't use; the build fails if a kept file would lose an import), `OnionBoard.exe --selftest` (the
trimmed app loads Qt, Multimedia and the audio stack headless, no window
or device), licence files,
the add-ons in `addons\` copied into `dist\OnionBoard\modules\` (all but
`ai-voices`, which has its own release), `tools\pictures\make_bunny.py` (renders the installer artwork
`tools\packaging\installer\wizard*.bmp`, gitignored), `tools\buildtools\installer_dupes.py` (files with the
same bytes as another, mostly the mic helper's own Python, go into the installer once;
every copy still installs where it was), then `ISCC` with `/DAppVersion` taken from
`soundboard/__init__.py`. Bump `__version__` there for a release.

**When to build.** Not to try a change: `tools\run.bat` runs from source. Build for a
release, or to check something only the built app shows: `tools\build.ps1`, `tools\packaging\installer\`
(including `install-vbcable.ps1`), PyInstaller hooks, `tools\buildtools\prune_build.py`,
`tools\buildtools\vc_runtime.py`, `tools\pictures\make_bunny.py` or bundled data (then
`tools\build.ps1 -NoInstaller` and start it once). An existing `dist\` or install is out of
date after any change under `soundboard\`, `engine\`, `main.py`, `assets\`,
`tools\packaging\installer\` or `addons\` (the build copies the add-ons from there); docs, tests and
other `tools\` never need one.

## 5. Install / reinstall / uninstall

The installer is per-user (no admin for the app itself) and installs to
`%LOCALAPPDATA%\Programs\OnionBoard`. Settings and sounds live in
`%APPDATA%\OnionBoard` and survive reinstalls and uninstalls.

Headless reinstall over an existing install:

```powershell
dist\OnionBoardSetup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS
```

- `/CLOSEAPPLICATIONS` closes a running Onion Board first (it's also the
  installer's default).
- Silent installs don't launch the app afterwards (`skipifsilent`).
- `/OFFLINE=1` ticks the privacy page's *Offline mode* box: the installer runs
  `OnionBoard.exe --set-offline` first (`net_offline: true` in
  `%APPDATA%\OnionBoard\config.json`, other settings kept) and skips VB-Cable,
  FFmpeg, live voice and Tor unless `/TASKS=` or `/MERGETASKS=` names them (Tor
  never: the app doesn't start it while offline). It never switches Offline mode off.
- Sounds go straight into the mic by default, so the installer's cable box is
  unticked (a silent install keeps what the last install chose). Only when it's
  ticked (`/MERGETASKS=vbcable`) does the installer run `install-vbcable.ps1 -Silent`
  (bundled as `_internal\install-vbcable.ps1`). It exits straight away if a virtual cable is
  already present. If none is, VB-Cable is downloaded and Windows shows a **UAC prompt** — that part can't be headless, so tell the user
  to expect it.
- Restart handling: after setup the script waits for the CABLE devices. If Windows
  reports they need a restart it exits **3010** and writes
  `%APPDATA%\OnionBoard\cable-restart-pending`; the installer then offers
  "Restart now / later" (suppressed by `/NORESTART`), and the setup guide shows a
  Restart button instead of reinstalling until the PC has restarted. Check the
  state without installing: `powershell -File tools\packaging\installer\install-vbcable.ps1 -Check`
  (0 working, 3010 restart needed, 2 not installed).

Headless uninstall. It first runs `OnionBoard.exe --direct-mic remove`, which puts
every mic back as it was; if the mic effect is on a mic, Windows shows a **UAC
prompt** even for a silent uninstall (none otherwise). A silent uninstall never
removes the cable; an interactive one asks, defaulting to Yes only if this installer
put the cable there:

```powershell
& "$env:LOCALAPPDATA\Programs\OnionBoard\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```

Check what's installed without launching anything:

```powershell
Get-Item "$env:LOCALAPPDATA\Programs\OnionBoard\OnionBoard.exe" | Select-Object LastWriteTime, Length
Get-Process OnionBoard -ErrorAction SilentlyContinue      # is it running?
```

## 6. Debugging a user's problem

- Log: `%APPDATA%\OnionBoard\onionboard.log` (rotating, 3 × 1 MB). Module logs:
  `module-<id>.log` beside it.
- A debug run: start a source copy with `ONIONBOARD_DEBUG=1` and it also writes
  `onionboard-debug.log` beside the normal log (3 × 20 MB): the app's own lines at DEBUG,
  every click, key, slider press / release and tab switch, every play / stop / pause /
  seek, and a second after each seek where the sound really is (did the audio thread take
  it). The normal log stays as it is; without the variable nothing extra runs. An
  installed copy ignores it unless `ONIONBOARD_DEBUG_FROZEN=1` is set too. Never set it
  for tests, perf runs or release checks (`tools/perf/runner.py` clears it).
  Code: `soundboard/core/diagnostics/debugrun.py`.
- Config: `%APPDATA%\OnionBoard\config.json`, with backups `config.json.1`–`.3`.
- Decoded-audio cache: `%APPDATA%\OnionBoard\cache\` (safe to delete).
- A source copy run from inside the temp folder (a throwaway git worktree) uses
  `%APPDATA%\OnionBoard-dev` instead, so a branch under test can't touch the real
  settings, sounds or cache. `ONIONBOARD_PROFILE_DIR` names the folder outright
  (`soundboard/core/profile.py`).
- Themed app icons: `%APPDATA%\OnionBoard\icons\` (the shortcuts point at one;
  deleting it leaves them blank until the next start writes it again).
- Straight into my mic: the admin step logs to
  `%ProgramData%\OnionBoard\directmic-admin.log` when Windows' prompt (or the
  uninstaller, or a `--direct-mic` command by hand) ran it, setting up the helper
  included; to `michelper.log` beside it when the mic helper ran it (a fix by itself, a
  click with no prompt), so that file only appears once the helper has done something
  (helper: `%ProgramFiles%\Onion Board Mic Helper\`, task `\Onion Board\Mic helper`,
  `schtasks /query /tn "\Onion Board\Mic helper"`; from source it's built by
  `tools\buildtools\build_michelper.py` after `build_directmic.py`); the ring shared with the effect is
  `%ProgramData%\OnionBoard\MicPlugin\ring2.bin`, and what the set-up changed is noted
  under `HKLM\SOFTWARE\OnionBoard\MicPlugin`. `directmic.status()` says where it
  stands on a mic (missing / other / wiped / outdated / ready).
- Never copy any of these into the repo. The log contains the user's paths, and
  `config.json` can hold a proxy password and the remote control key.

## 7. Commit and release

### Commit and merge

1. Section 3 passes. The pre-commit hook re-runs the secrets scan.
2. Commit, push and open a pull request (main takes changes by PR only). Merge it with
   `sh tools/merge_pr.sh N` (why: CLAUDE.md, *Commit times and merging*).

CI (`.github/workflows/checks.yml`) runs the secrets scan over the full history,
gitleaks, ruff and pytest:

- **On a PR**, pytest runs only the test files the change needs
  (`tools/pick_tests.py`: tests that import a changed module or name a changed file;
  all of them when `conftest.py`, `pyproject.toml`, the requirements, the workflow or a
  hub (`ui/window/mainwindow.py`, `engine.py`, `library.py`, `settings.py`) changes; none for
  a change no test is about, like the changelog), without the slow ones: each test that
  took a second or more in a full run, listed in `tools/slow_tests.json`
  (`pytest --quick` leaves them out). They're a quarter of the tests but over 90% of
  the time, so a PR's run takes minutes instead of a quarter of an hour. Label a PR
  `full-tests` to run them on it too. A newer push cancels the unfinished run.
  `python tools/pick_tests.py --refresh-times DIR...` remakes the list (and the job
  split) from a few full runs' `times-*` reports.
- **On main after a merge**, and when the workflow is run by hand on a branch: the
  whole suite, slow tests included.
- **Every night** the whole suite runs on main, and its `flaky-trend` job fails when a
  test needed a rerun that didn't the night before (the run's summary lists them).

### Release

1. **main's full run must have passed.** `release.py` refuses to start unless the
   checkout is exactly `origin/main` (it fetches first) and main's `checks` run passed
   on that commit (`gh run list --workflow checks.yml --branch main --commit <sha>`): a
   PR only runs the tests its change imports, so that run is the first time the whole
   suite sees the change. Still going: wait. Failed or cancelled: fix main, or rerun it
   (`gh run rerun <id>`). `--skip-ci-check` releases anyway with a loud warning: only
   for an urgent fix when CI itself is broken.
2. **Bump:** `.venv\Scripts\python tools\release.py X.Y.Z` (bumps `__version__`,
   moves the `docs/changelog.d/` entries into the CHANGELOG under the version, checks the
   translations, refreshes the README's release line, sets the Stream Deck plugin's
   manifest `Version` to `X.Y.Z.0`; `--dry-run` checks only).
3. **Build** (`tools\build.ps1 -Clean`, section 4) and **install the built installer over
   your own copy** first: a broken installer reaches everyone who clicks *Update now*.
4. **Publish** a GitHub Release `vX.Y.Z`, not marked pre-release, with three assets:
   - `OnionBoardSetup.exe`, named exactly that. The README's download button links to
     `releases/latest/download/OnionBoardSetup.exe`, and installed copies update from
     it (`soundboard/core/upkeep/updates.py` installs it only when GitHub lists its SHA-256, and
     runs it with `/RELAUNCH=1`, see `tools/packaging/installer/OnionBoard.iss`).
   - The same file again as `OnionBoardSetup-update.exe` (copy it to that name first:
     `gh release upload` with `#name` doesn't rename the file). *Update now* fetches
     this one when a release has it, so the download counts tell updates apart from
     new downloads.
   - `com.onionalien.onionboard.streamDeckPlugin`, named exactly that: the app's
     Streamer guide and the README link to
     `releases/latest/download/com.onionalien.onionboard.streamDeckPlugin`.
     Double-clicking it installs the plugin; Stream Deck offers an update only when its
     version goes up, which `release.py` sees to.
5. Run `python tools/check_sensitive.py --history` once more before pushing the
   release. Never commit build output.

**Or let GitHub build it:** after the bump is merged, `git tag vX.Y.Z <main's sha>` and
`git push origin vX.Y.Z`. The `release` workflow builds the installer from the tag
(`tools\build.ps1 -Clean`), scans it and the mic helper on VirusTotal (when the `VT_API_KEY`
secret is set) and makes a **draft** release with all three assets, the SHA-256 and the scan
line. Write the headline, install the draft's installer over your own copy, then
publish. A tag that already has a release is left alone. To try the build without
releasing, run it by hand with no tag (`gh workflow run release.yml --ref <branch>`):
it builds, runs the self-test and checks the version info, and keeps the files as the
run's `release-files` artifact for 3 days.

**Code signing** (SignPath Foundation, free for open-source projects; see the
[code signing policy](https://onionalien.com/onionboard/code-signing/)): the workflow
builds the app (`tools\build.ps1 -NoInstaller`), sends Onion Board's own programs
(`tools/buildtools/codesign.py collect`: the exe, its named helpers, the mic helper,
`obmic.dll`, `obdsp.dll`, `obengine.dll`) to SignPath, puts the signed ones back (`codesign.py restore`
also redoes the helpers' `.pkg` copies and the mic helper's manifest), builds the
installer from them (`tools\build.ps1 -InstallerOnly`) and sends that too. Each request waits
for an approver to approve it on signpath.io. It signs only for a tag and only once the
`SIGNPATH_API_TOKEN` secret and the `SIGNPATH_ORGANIZATION_ID` and `SIGNPATH_PROJECT_SLUG`
variables are set (`SIGNPATH_SIGNING_POLICY_SLUG`, default `release-signing`); SignPath's
artifact configurations are named `app` and `installer`. Without them the same steps
run and the release is unsigned. Remove the `SIGNPATH_PROJECT_SLUG` variable to release
unsigned if SignPath is down.

**Other scheduled workflows:** `security` (weekly CodeQL + pip-audit), `links` (weekly
dead-link check of the README, docs and website) and `packages` (each Monday, bumps
winget and Chocolatey to the newest release once it is 2 days old; needs the
`WINGET_TOKEN` and `CHOCO_API_KEY` secrets).

**The release notes** start with a headline paragraph, then this download line
(GitHub adds two *Source code* files that people mistake for the app):

```
**[⬇ Download OnionBoardSetup.exe](https://github.com/Onion-Alien/onion-board/releases/download/vX.Y.Z/OnionBoardSetup.exe)**: the one file you need (Windows 10 / 11). Already have Onion Board? The *Update* button at the top of the app offers this version. (The *Source code* files are for developers.)
```

Keep it second, and make the headline paragraph at least ~220 characters: the app's
*Update* dialog shows the start of the notes, and copies before 1.6.5 show whole
paragraphs up to 420 characters without skipping the ⬇ line (`updates.summary` skips
it now), so a long headline stops them before it.

**An urgent fix** (a crash, sounds cutting out, a security problem): add a line
`Urgent: <what it fixes, in a few plain words>` to the notes. Copies that check (every
hour) show a banner with that reason and *Update now*, and don't offer *Skip this
version*. The same line works in Onion Watch's notes. Only the newest release is read,
so keep the line in a normal release that follows soon after while the fix still matters.
