"""What one of Qt's own messages was about, as one fixed word (the log's `qt` lines).

Qt's text can hold a window's title, a monitor's or font's name or a path, so the usage count
never sends it: only which of these words it is (usagelog.py), `other` for a message that
isn't known here. The texts are Qt 6.11's own, matched by a part that never changes."""
from __future__ import annotations

import sys

from soundboard.core.reports.usagereports import _OUR_FILE

OTHER = "other"
# (a part of Qt's text, the word): the first that fits
_KNOWN = (
    # a character no font on this PC has: Qt tries every installed font for it, and Windows'
    # old bitmap fonts (Fixedsys, MS Serif...) can't be loaded. The text shows a box there
    ("CreateFontFaceFromHDC() failed", "font-old"),
    ("CreateFontFaceFromLOGFONT() failed", "font-old"),
    ("OpenType support missing for", "font"),
    ("QFontDatabase:", "font"),
    ("QFont::", "font"),
    ("QFontEngine", "font"),
    # radio: a station switched off or changed while it was still connecting
    ("FFmpeg error description: Immediate exit requested", "media-stopped"),
    ("Could not open media.", "media-open"),   # the station didn't answer (radio-failed)
    ("Cannot set loops for non-seekable source", "media-loops"),   # any live stream
    ("FFmpeg", "media"),
    # what this Linux desktop can't do (Wayland), or the platform without a screen
    ("does not support setting window opacity", "no-opacity"),
    ("does not support raise()", "no-raise"),
    ("Failed to create grabbing popup", "popup-grab"),
    ("mouse grab for invisible window", "popup-grab"),
    ("grabbing the mouse only for popup", "popup-grab"),
    ("This plugin ", "no-support"),
    ("StatusNotifierItem", "tray"),
    ("QSystemTrayIcon", "tray"),
    # left over as the app closes
    ("QWaitCondition", "exit"),
    ("QThreadStorage", "exit"),
    ("not destroyed in time", "exit"),
    # windows and screens
    ("Unable to set geometry", "window-size"),
    ("UpdateLayeredWindowIndirect failed", "window-layered"),
    ("device pixel ratio value was stale", "screen-scale"),
    ("Unable to obtain handle for monitor", "screen"),
    ("no screens available", "screen"),
    ("Negative sizes", "negative-size"),   # a width of ours worked out below 0
    ("BitBlt failed", "window-draw"),
    ("GetDC failed", "window-draw"),
    ("CreateWindowEx failed", "window-create"),
    ("The foreground window hangs", "front-hangs"),
    ("SetProcessDpiAwarenessContext", "dpi"),
    ("QRhi", "graphics"),
    ("D3D", "graphics"),
    ("DXGI", "graphics"),
    ("VSync", "graphics"),
    # the clipboard and dragging
    ("OleSetClipboard", "clipboard-set"),
    ("clipboard", "clipboard"),
    ("QDrag", "drag"),
    ("DoDragDrop", "drag"),
    # bugs of ours: a timer, socket or child on the wrong thread, a painter left open
    ("from another thread", "wrong-thread"),
    ("in a different thread", "wrong-thread"),
    ("from a different thread", "wrong-thread"),
    ("outside the GUI thread", "wrong-thread"),
    ("Destroyed while thread", "thread-freed"),
    ("QThread", "thread"),
    ("event dispatcher has already been destroyed", "late-timer"),
    ("QObject::killTimer", "timer"),
    ("QObject::startTimer", "timer"),
    ("QBasicTimer", "timer"),
    ("paint device that is being painted", "painter-device"),
    ("leave painters active", "painter-device"),
    ("while pixmap is being painted", "painter-device"),
    ("during painting", "painter-device"),
    # ...one put on what another is painting already (an effect inside an effect that's at
    # full opacity: ui/kit/toast.py dismiss)
    ("painted by one painter at a time", "painter-nested"),
    # ...or on something with no size or memory: a picture (Qt's type 2), or an image, which
    # a window is drawn on too (3)
    ("engine == 0, type: 2", "painter-no-pixmap"),
    ("engine == 0, type: 3", "painter-no-image"),
    ("engine == 0", "painter-no-device"),
    # ...and each thing then asked of a painter that never began (one of the above came
    # first, or it was never put on anything)
    ("Painter not active", "painter-not-begun"),
    # (its saves and restores don't match: after those too, or a bug of its own)
    ("Unbalanced save/restore", "painter-unbalanced"),
    ("saved states", "painter-unbalanced"),
    ("QPaint", "painter"),
    ("QPixmap", "picture"),
    ("QImage", "picture"),
    ("libpng", "picture"),
    ("SVG", "picture"),
    ("stylesheet", "stylesheet"),
    ("QCss", "stylesheet"),
    ("QLayout", "layout"),
    ("QGridLayout", "layout"),
    ("QWidget::", "widget"),
    ("QObject::", "object"),
    ("QMetaObject", "object"),
    ("Animation", "animation"),
    ("QEventLoop", "event-loop"),
    ("QCoreApplication", "event-loop"),
    ("QProcess", "process"),
    ("QLocalS", "network"),
    ("Socket", "network"),
    ("QNetwork", "network"),
    ("qt.network", "network"),
    ("TLS", "network"),
    ("QAccessible", "accessibility"),
    ("QAbstractItemModel", "list"),
    ("QAbstractItemView", "list"),
)
WORDS = frozenset(w for _part, w in _KNOWN) | {OTHER}
# known to be harmless, and nothing the app can change: a line in the log, not a warning
FINE = frozenset(("font-old", "media-stopped", "media-loops"))


# Qt can use a custom object name here. Only recognise our own dialog classes.
WINDOWS = frozenset("""
    AddServerDialog AiVoiceEditor CatalogWindow CombineDialog CustomDestDialog
    CustomVoices DeleteAllDialog DeletedDialog DiscordFixed DiscordGuide EditDialog
    EffectsPopup GameGuide HistoryDialog MakeVoiceDialog MeetingGuide ModalDialog
    PacksDialog PicturePicker PreviewDialog RecordDialog ResetGuide RestorePoints
    SetupWizard ShareDialog ShareLayoutDialog ShareVoiceDialog SkippedDialog
    SourceDialog SteamGuide StreamerGuide TrainVoiceDialog TweakPopup TwitchGuide
    VoiceDesignDialog VoicePicker WhatsNewDialog
""".split())


def geometry_window(text: str) -> str:
    """A known window in a Windows geometry warning. Never its title or monitor."""
    name, end, _ = text.partition('QWidgetWindow/"')[2].partition('ClassWindow"')
    return name if end and name in WINDOWS else ""


def word(text: str) -> str:
    return next((w for part, w in _KNOWN if part in text), OTHER)


def our_line() -> tuple[str, int, str] | None:
    """The line of ours that was running as Qt spoke: file, line and function. None on a
    thread of Qt's own, with nothing of ours below it."""
    f = sys._getframe().f_back
    while f is not None:
        found = _OUR_FILE.search(f.f_code.co_filename.replace(chr(92), "/"))
        if found and "/core/diagnostics/" not in found.group(0):
            return found.group(0), f.f_lineno, f.f_code.co_name
        f = f.f_back
    return None
