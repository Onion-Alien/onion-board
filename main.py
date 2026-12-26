"""Launcher kept at the repo root so tools/run.bat, the Desktop / Start-menu
shortcuts and PyInstaller all have one obvious entry point. The app lives in the `soundboard`
package; `python -m soundboard` works too."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from soundboard.win import systools  # noqa: E402  (os and ctypes only)
systools.no_current_folder_lookup()   # before any worker below looks a program up
systools.no_error_boxes()   # before anything loads a DLL

if __name__ == "__main__" and sys.argv[1:2] == ["--firewall-rule"]:
    # the admin copy a remote add-on asks for (soundboard.online.network.firewall): adds its
    # rule, no app
    from soundboard.online.network.firewall import cli
    sys.exit(cli(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["--uninstall-cleanup"]:
    # the uninstaller's tidy-up of what's outside the app's folder
    # (soundboard.core.upkeep.uninstallclean)
    from soundboard.core.upkeep.uninstallclean import cli as uninstall_cleanup_cli
    sys.exit(uninstall_cleanup_cli(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["--direct-mic"]:
    # the admin copy that installs / removes the mic effect (engine.mic.directmic), no app
    from engine.mic.directmic import cli as direct_mic_cli
    sys.exit(direct_mic_cli(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["--ytdl-worker"]:
    # the app's helper that runs yt-dlp's searches and downloads
    # (soundboard.online.youtube.ytworker)
    from soundboard.online.youtube.ytworker import child_main
    sys.exit(child_main())

if __name__ == "__main__" and sys.argv[1:2] == ["--render-worker"]:
    # the app's helper that renders a slow sound's effects (engine.dsp.renderworker)
    from engine.dsp.renderworker import child_main as render_main
    sys.exit(render_main())

if __name__ == "__main__" and sys.argv[1:2] == ["--line-helper"]:
    # the app's helper that puts the computer voice's lines through the voice changer
    # (engine.dsp.voicefx.linehelper)
    from engine.dsp.voicefx.linehelper import child_main as line_main
    sys.exit(line_main())

if __name__ == "__main__" and sys.argv[1:2] == ["--speech-helper"]:
    # the app's helper that reads lines in Windows' voices where PowerShell can't
    # (soundboard.speech.voices.sapidirect)
    from soundboard.speech.voices.sapidirect import child_main as speech_main
    sys.exit(speech_main())

if __name__ == "__main__" and sys.argv[1:2] == ["--midi-helper"]:
    # the app's helper that opens MIDI pads once Windows' MIDI service has restarted
    # (soundboard.control.hotkeys.winmidi)
    from soundboard.control.hotkeys.winmidi import child_main as midi_main
    sys.exit(midi_main())

if __name__ == "__main__" and sys.argv[1:2] == ["--discord-restore"]:
    # the helper that waits, for hours, to put Discord back once it closes
    # (soundboard.features.setup.discordtalk): only what that needs, no Qt and no sound library
    from soundboard.features.setup.discordtalk import cli as discord_restore_cli
    sys.exit(discord_restore_cli(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["--warm-install"]:
    # the installer's post-extract pre-read of the startup DLLs (soundboard.core.startup.prewarm):
    # lets antivirus scan and cache them in parallel before the first launch takes the loader lock
    from soundboard.core.startup.prewarm import cli as prewarm_cli
    sys.exit(prewarm_cli(sys.argv[2:]))

from soundboard.core.upkeep import installmark  # noqa: E402  (os, sys and time only)

# the installer is replacing these files: it opens the app once it's done. First, before
# anything that a half-copied install could fail to import
if __name__ == "__main__" and installmark.step_aside(sys.argv[1:]):
    sys.exit(0)

if (__name__ == "__main__" and getattr(sys, "frozen", False)
        and not (set(sys.argv[1:]) & set(installmark.ONE_OFF))):
    # the app's files into Windows' cache in one go, ahead of the imports that need them
    from soundboard.core.startup import prewarm
    prewarm.start_background()

from soundboard.core.startup import bootmark  # noqa: E402  (small: no Qt, no sound library)

try:
    if __name__ == "__main__" and not (set(sys.argv[1:]) & set(bootmark.ONE_OFF)):
        # a breadcrumb before the heavy import below, so a crash while it loads is counted
        from soundboard import __version__  # noqa: E402
        bootmark.start(__version__)
        if getattr(sys, "frozen", False):
            directory = bootmark.app_dir()
            if bootmark.update_started(__version__, directory) and "--tray" not in sys.argv:
                sys.argv.append("--tray")   # updated while hidden in the tray: back there
            bootmark.show_update_recovery(directory,
                                         "https://github.com/Onion-Alien/onion-board/releases")
        # Bun on screen now, not after the heavy import below: the copy that runs only
        from soundboard.core.startup import earlystart  # noqa: E402
        earlystart.show(sys.argv, bootmark.app_dir())
        if getattr(sys, "frozen", False) and earlystart.wait_for_setup(__version__, directory):
            bootmark.clear()   # stepped aside on purpose: not a start that failed
            sys.exit(0)

    from soundboard.core.app import main  # noqa: E402
except Exception as exc:
    # the installer started replacing the files while this loaded (installmark)
    if __name__ == "__main__" and installmark.installing():
        bootmark.clear()   # stepped aside on purpose: not a start that failed
        sys.exit(0)
    from soundboard.core.startup import brokenstart
    if (__name__ == "__main__" and brokenstart.ours(exc)
            and set(sys.argv) & set(installmark.ONE_OFF)):
        sys.exit(1)   # the (un)installer waits for this one: a box would hold it up

    def load():
        from soundboard.core.app import main
        return main
    # a file of the app missing or held, by a virus scanner say: it may be back in a moment
    main = (brokenstart.try_again(exc, load, installmark.installing)
            if __name__ == "__main__" else None)
    if main is None:
        if __name__ == "__main__" and installmark.installing():
            bootmark.clear()
            sys.exit(0)
        bootmark.failed(exc)   # the next start says what ended this one
        if __name__ == "__main__" and brokenstart.explain(exc, bootmark.app_dir()):
            sys.exit(1)
        raise

if __name__ == "__main__":
    try:
        main()
    except BaseException as exc:
        from soundboard.core.startup import brokenstart
        starting = bootmark.starting()
        bootmark.failed(exc)   # one before the crash reporter is in leaves no report
        if starting and brokenstart.explain(exc, bootmark.app_dir()):
            sys.exit(1)
        raise
