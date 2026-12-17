"""What stands in for a tab switched off in Settings > Tabs (Config.tabs_off).

The tab is hidden and its real page (the Apps, Triggers or Voice tab) is never built,
so nothing of it loads or runs: no program scanning, no Onion Watch, no voice chain or
voice add-ons. The window still calls the methods it calls on the real page, and these
answer as an idle one would. (The Radio tab's stand-in is radiopanel.RadioOff.)
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from soundboard.i18n import _
from soundboard.mic import savedvoices

# the tabs that can be switched off, by key (the main window's attribute for each);
# Sounds and Setup always stay. (Store is last in TAB_KEYS, so older
# configs' saved tab numbers still point at the same tabs, but the rail shows it
# before Setup: windowbuild)
KEYS = ("radio", "apps", "triggers", "voice", "store", "pocket", "autoplay")


class TabOff(QWidget):
    """A switched-off tab: hidden, empty, never live."""
    clip_ready = Signal(object, str)
    active_changed = Signal(bool)
    loaded = Signal()
    pending = False   # Triggers: nothing waiting to load
    info = None       # Apps: no ⓘ text; Triggers: no add-on

    def start(self):
        pass

    def stop(self):
        pass

    def stop_all(self):
        pass

    def shutdown(self):
        pass

    def retheme(self):
        pass

    def cancel_pending(self):
        pass

    def sounds_changed(self):
        pass

    def import_done(self):
        pass

    def offer_update(self, _offer):
        pass

    def auto_update(self, _offer):
        pass   # (Triggers off: Onion Watch never runs; the next start's check has it)

    def needs_nudge(self) -> bool:
        return False

    def nudged(self):
        pass

    def poll(self):
        pass

    def is_active(self) -> bool:
        return False

    def live_tip(self) -> str:
        return ""

    def tab_icon(self) -> str:
        return "voice"

    def fit_steps(self):
        return []

    def stack_steps(self):
        return []


class _FxOff(QObject):
    """The voice changer's part of VoiceOff: a power switch that stays off."""

    def __init__(self, parent):
        super().__init__(parent)
        self.btn_power = QPushButton(parent)
        self.btn_power.setCheckable(True)
        self.btn_power.setEnabled(False)
        self.btn_power.hide()

    @staticmethod
    def merge_saved(raw) -> int:
        """A backup's saved voices still go into their file, for when the tab's back."""
        return savedvoices.Store().merge(raw)


class TabLoading(TabOff):
    """A tab not made yet (TabControl.LAZY): an empty page with a circle going round,
    swapped for the real tab the first time it's opened (TabControl.load_tab). A board
    that never opens the tab never builds it, so it costs no memory. Until then it
    answers the window as an idle tab would."""
    painted = Signal()   # its first frame is drawn: the tab can be begun

    def __init__(self, key: str):
        super().__init__()
        from soundboard.ui.kit.toast import _Spinner
        self.key = key
        self.drawn = False
        v = QVBoxLayout(self)
        v.addStretch(1)
        self.spinner = _Spinner(self, ring=36, always=True)
        self.spinner.setAccessibleName(_("Loading…"))
        v.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignCenter)
        v.addStretch(1)

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.drawn:
            self.drawn = True
            self.painted.emit()


class VoiceLoading(TabLoading):
    """Report idle state to the remote and overlay without building Voice."""

    def __init__(self, key: str):
        super().__init__(key)
        self.fx = _FxOff(self)

    def voices_on(self):
        return False

    def back_keys(self):
        return []

    def on_keys(self):
        return []


def require_voice(mw):
    """A voice action from outside the tab needs the panel immediately."""
    if isinstance(mw.voice, VoiceLoading):
        return mw.tabctl.load_tab("voice")
    return mw.voice


class VoiceOff(TabOff):
    """The Voice tab switched off: the mic goes out unchanged."""

    def __init__(self):
        super().__init__()
        self.fx = _FxOff(self)
        self.speech = None


class RadioOff(QWidget):
    """The Radio tab while Radio is switched off in Settings > Privacy & security: a
    short note and a way there. Nothing here goes online (no directory, player or
    QtMultimedia is imported). It answers the main window like RadioTab, with nothing playing."""
    clip_ready = Signal(object, str)
    active_changed = Signal(bool)
    open_settings = Signal()

    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        v.addStretch(1)
        title = QLabel(_("Radio is off"))
        title.setObjectName("section")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(title)
        note = QLabel(_("It's switched off in Settings > Privacy & security, so the radio "
                        "contacts nobody: no station directory, no stations."))
        note.setObjectName("hint")
        note.setWordWrap(True)
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(note)
        go = QPushButton(_("Privacy && security settings"))
        go.clicked.connect(self.open_settings)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(go)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(2)

    def start(self):
        pass

    def stop(self):
        pass

    def shutdown(self):
        pass

    def retheme(self):
        pass

    def is_active(self) -> bool:
        return False

    def live_tip(self) -> str:
        return ""

    def fit_steps(self):
        return []
