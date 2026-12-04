"""AI voices' *Type in a clip's voice* section: computer voices made from a short clip with
the optional Pocket TTS add-on (soundboard.addons.pockettts, the voices in
soundboard.speech.pocketttsvoices).

Without the add-on it says what it is and offers *Get Pocket TTS*; while it downloads and
sets up, a bar and the stage; once it's in, a card per voice, then a + card that makes
one: pick a clip, name it, and tick *I own this voice or have permission to use it*
(never ticked for you). A voice's card works as a voice server's does: on, it reads your
typed lines (VoicePanel wires `switched` to the Speak tab's voice). Right-click a card to
hear it or remove it (with Undo).
"""
from __future__ import annotations

import html
import logging
import threading
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

from soundboard.addons import modules as mods
from soundboard.addons import pockettts
from soundboard.core import applog, errors, updates
from soundboard.i18n import _
from soundboard.online import net
from soundboard.speech import pocketttsvoices as clips
from soundboard.ui.bun.bunnywidget import BunnyWidget
from soundboard.ui.kit import busy, fit, icons, theme
from soundboard.ui.kit.glowbutton import GlowButton
from soundboard.ui.kit.modalframe import ModalFrame
from soundboard.ui.kit.panel import hint_label
from soundboard.ui.kit.widgets import LoadingBar
from soundboard.ui.voice.aivoicecards import ServerTile
from soundboard.ui.voice.aivoicesections import SourceSection
from soundboard.ui.voice.voicefxpanel import TILE_ART, TILE_GAP, VoiceTile
from soundboard.ui.voice.voicetiles import DETAIL_MIN_W, MAX_COLS

log = logging.getLogger(__name__)

SAMPLE = "Hi! This is how I sound when I read out what you type."   # the model is English
SAMPLE_ID = "__clip_voice_sample"
CLIP_FILTER = "*.wav *.mp3 *.flac *.ogg"
ICON = "wave"           # a clip of sound


class ClipTile(ServerTile):
    """A clip voice's card: its tip has the whole name (a long one is cut short on the
    card), then what a click does."""

    def __init__(self, name: str):
        super().__init__(name)
        # the card draws its "off" picture even when it's lit: switch the colour instead
        self.toggled.connect(self._paint_icon)
        self._paint_icon(False)

    def _paint_icon(self, on: bool):
        icons.set_icon(self, ICON, "on_accent" if on else "muted", size=TILE_ART, gap=False)

    def _show_tip(self, *_a):   # (VoiceTile's own __init__ calls it: `title` may be unset)
        QToolButton.setToolTip(self, _("{name}: reads your typed lines. Right-click to hear "
                                       "or remove it.", name=getattr(self, "title", "")))


class MakeVoiceDialog(QDialog):
    """Make a voice from a clip: the clip, its name and the permission tick, then Make
    voice (the work runs off the UI thread; the dialog stays until it's done)."""
    _made = Signal(object, str)     # (ClipVoice or None, error)

    def __init__(self, parent: QWidget | None = None, make=clips.make):
        super().__init__(parent)
        self._make = make
        self.clip: Path | None = None
        self.voice: clips.ClipVoice | None = None
        self.setWindowTitle(_("Make a voice from a clip"))
        self.frame = ModalFrame(
            _("Make a voice from a clip"),
            _("A clear clip of one person talking, 5 to 30 seconds. It stays on your PC."),
            mascot="bun", close=True)
        self.frame.close_btn.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_pick = QPushButton(_("Choose a clip…"))
        icons.set_icon(self.b_pick, "folder")
        self.b_pick.clicked.connect(self._pick)
        row.addWidget(self.b_pick)
        self.lbl_clip = QLabel(_("No clip chosen"))
        self.lbl_clip.setObjectName("muted")
        self.lbl_clip.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_clip.setMinimumWidth(40)
        row.addWidget(self.lbl_clip, 1)
        holder = QWidget()
        holder.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        self.frame.add_widget(holder)
        self.name = QLineEdit()
        self.name.setPlaceholderText(_("Voice name"))
        self.name.setAccessibleName(_("Voice name"))
        self.name.setMaxLength(60)
        self.name.textChanged.connect(self._update)
        self.frame.add_widget(self.name)
        self.owned = QCheckBox(_("I own this voice or have permission to use it"))
        self.owned.setChecked(False)      # never ticked for them
        self.owned.toggled.connect(self._update)
        self.frame.add_widget(self.owned)
        self.err = hint_label("")
        self.err.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_tone(self.err, "error")
        self.err.setMinimumWidth(1)          # wraps across the card, not in a strip
        self.err.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.err.hide()
        self.frame.add_widget(self.err)
        self.b_make = self.frame.add_button(_("Make voice"), primary=True)
        self.b_make.clicked.connect(self._go)
        self.b_cancel = self.frame.add_button(_("Cancel"))
        self.b_cancel.clicked.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.frame)
        self.setMaximumWidth(620)
        self._made.connect(self._done)
        self._busy = False
        self._update()
        fit.watch(self)

    def _pick(self):
        path, _f = QFileDialog.getOpenFileName(
            self, _("Choose a clip"), "", _("Audio clips ({patterns})", patterns=CLIP_FILTER))
        if path:
            self.set_clip(Path(path))

    def set_clip(self, path: Path):
        self.clip = path
        self.lbl_clip.setText(path.name)
        self.lbl_clip.setToolTip(str(path))
        if not self.name.text().strip():
            self.name.setText(path.stem.replace("_", " ")[:60])
        self.err.hide()
        self._update()

    def _update(self):
        ok = (self.clip is not None and bool(self.name.text().strip())
              and self.owned.isChecked() and not self._busy)
        self.b_make.setEnabled(ok)
        self.b_make.setToolTip("" if ok else _("Choose a clip, name it and tick the box"))

    def _go(self):
        if self._busy or self.clip is None:
            return
        self._busy = True
        self.err.hide()
        for w in (self.b_pick, self.name, self.owned, self.b_cancel):
            w.setEnabled(False)
        busy.set_busy(self.b_make, True)
        self.b_make.setText(_("Making the voice…"))
        clip, name, owned = self.clip, self.name.text(), self.owned.isChecked()

        def work():
            try:
                busy.emit(self._made, self._make(name, clip, owned), "", owner=self)
            except (clips.ClipError, RuntimeError, OSError) as e:
                busy.emit(self._made, None, errors.plain(e), owner=self)
            except Exception as e:  # noqa: BLE001 - the dialog must come back
                applog.report(where="clip voice")
                busy.emit(self._made, None, errors.plain(e), owner=self)

        threading.Thread(target=work, name="clip-voice-make", daemon=True).start()

    def _done(self, voice, err: str):
        self._busy = False
        busy.set_busy(self.b_make, False)
        self.b_make.setText(_("Make voice"))
        for w in (self.b_pick, self.name, self.owned, self.b_cancel):
            w.setEnabled(True)
        if voice is None:
            self.err.setText(err[:1].upper() + err[1:] if err else _("That didn't work."))
            self.err.show()
            self._update()
            return
        self.voice = voice
        self.accept()

    def reject(self):
        if not self._busy:          # the engine is still writing the voice
            super().reject()


class ClipVoicesSection(SourceSection):
    """The section: Get Pocket TTS, then your clip voices as cards."""
    switched = Signal(str, bool)       # a voice's card: on (it reads typed lines) or off
    voices_changed = Signal()          # one made or removed: the voice lists reload
    _install_line = Signal(str)
    _install_note = Signal(str)
    _install_done = Signal(bool, str)
    _sampled = Signal(object, int, str)   # (audio or None, its rate, error)

    def __init__(self, engine=None, folder: Path | None = None):
        super().__init__(
            _("Type in a clip's voice"), ICON,
            _("Type a line and hear it in a voice made from a short clip. Runs on your PC; "
              "your clip never leaves it."))
        self.engine = engine            # for Hear it (None: no samples)
        self.folder = folder            # the voices' folder (tests); None: the real one
        self.module: mods.ModuleInfo | None = None
        self.voices: list[clips.ClipVoice] = []
        self.current = ""               # the voice the Speak tab reads with
        self._installing = False
        self._last_line = ""
        self._install_line.connect(self._on_install_line)
        self._install_note.connect(lambda t: self.lbl_install.setText(t))
        self._install_done.connect(self._on_install_done)
        self._sampled.connect(self._on_sample)

        # ---- not installed: Robo-Bun, what it is, and Get (as AI voices' own box)
        self.missing = QFrame()
        self.missing.setObjectName("voicebox")
        row = QHBoxLayout(self.missing)
        row.setContentsMargins(8, 8, 16, 8)
        row.setSpacing(16)
        self.bun_robot = BunnyWidget(height=88, pad=14, robot=True)
        row.addWidget(self.bun_robot, 0, Qt.AlignmentFlag.AlignVCenter)
        info = QVBoxLayout()
        info.setSpacing(10)
        info.addStretch(1)
        self.lbl_missing = hint_label("")
        info.addWidget(self.lbl_missing)
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.b_get = GlowButton(_("Get Pocket TTS"))
        icons.set_icon(self.b_get, "plus")
        self.b_get.setToolTip(_("An optional add-on: about 120 MB, from this project's "
                                "GitHub page."))
        self.b_get.clicked.connect(self._get)
        brow.addWidget(self.b_get)
        self.b_install = GlowButton(_("Repair"))
        icons.set_icon(self.b_install, "reload")
        self.b_install.clicked.connect(self._repair)
        brow.addWidget(self.b_install)
        brow.addStretch(1)
        info.addLayout(brow)
        self.lbl_install = hint_label("")
        self.lbl_install.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_install.hide()
        info.addWidget(self.lbl_install)
        self.loading_bar = LoadingBar()
        self.loading_bar.hide()
        info.addWidget(self.loading_bar)
        info.addStretch(1)
        row.addLayout(info, 1)
        self.body.addWidget(self.missing)

        # ---- installed: a card per voice, then the + card
        self.ready = QWidget()
        rv = QVBoxLayout(self.ready)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(12)
        self._grid = QGridLayout()
        self._grid.setSpacing(TILE_GAP)
        rv.addLayout(self._grid)
        self._tiles: dict[str, VoiceTile] = {}
        mt = self.make_tile = VoiceTile(_("Make a voice"))
        mt.setCheckable(False)
        mt.star.hide()
        mt.set_detailed(True)
        icons.set_icon(mt, "plus", "muted", size=TILE_ART, gap=False)
        mt.set_detail(_("From a short clip"))
        mt.setIconSize(QSize(TILE_ART, TILE_ART))
        mt.setCursor(Qt.CursorShape.PointingHandCursor)
        mt.clicked.connect(self.make_voice)
        self.lbl_sample = hint_label("")
        self.lbl_sample.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_sample.hide()
        rv.addWidget(self.lbl_sample)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.lbl_credits = hint_label(_("Speech model: Pocket TTS by Kyutai (CC BY 4.0). "
                                        "English only."))
        foot.addWidget(self.lbl_credits, 1)
        self.b_remove = QPushButton(_("Remove Pocket TTS"))
        self.b_remove.setObjectName("danger")
        self.b_remove.setProperty("quiet", True)
        self.b_remove.setToolTip(_("Deletes the add-on (about 300 MB on your PC). Your "
                                   "voices stay."))
        self.b_remove.clicked.connect(self._remove_addon)
        foot.addWidget(self.b_remove, 0, Qt.AlignmentFlag.AlignTop)
        rv.addLayout(foot)
        self.body.addWidget(self.ready)
        self._cols = 0
        self.refresh()

    # ------------------------------------------------------------ state
    def refresh(self):
        """Look for the add-on and the voices again (a quick look at two folders)."""
        self.module = pockettts.installed()
        try:
            self.voices = clips.voices(self.folder)
        except OSError:
            log.exception("couldn't list the clip voices")
            self.voices = []
        self._fill()
        self._show()

    def _ok(self) -> bool:
        m = self.module
        return m is not None and m.installed and not m.broken

    def _show(self):
        m, ok = self.module, self._ok()
        self.ready.setVisible(ok and not self._installing)
        self.missing.setVisible(not ok or self._installing)
        offline = net.offline()
        self.b_get.setVisible(m is None and not offline or self._installing)
        self.b_install.setVisible(m is not None and not ok and not self._installing)
        self.lbl_missing.setVisible(not self._installing)
        if self._installing:
            return
        if m is None:
            self.lbl_missing.setText(
                _("Pocket TTS is an optional add-on: about 120 MB to download (the speech "
                  "model and its runtime). Nothing is downloaded until you press Get Pocket "
                  "TTS.")
                if not offline else
                _("Pocket TTS needs a download, and Offline mode is on."))
        elif m.broken:
            self.lbl_missing.setText(_("Pocket TTS stopped working: the Python it was set up "
                                       "with is gone from this PC. Press Repair to set it up "
                                       "again."))
        elif not ok:
            self.lbl_missing.setText(_("Pocket TTS didn't finish setting up. Press Repair to "
                                       "finish it."))

    def _fill(self):
        """A card per voice (remade when the list changed), then Make a voice."""
        if [v.id for v in self.voices] != list(self._tiles) or any(
                self._tiles[v.id].title != v.name for v in self.voices):
            for b in self._tiles.values():
                self._grid.removeWidget(b)
                b.hide()
                b.deleteLater()
            self._tiles = {}
            for v in self.voices:
                b = ClipTile(v.name)
                b.set_detailed(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setIconSize(QSize(TILE_ART, TILE_ART))
                b.set_detail(_("Clip voice"))
                b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                b.customContextMenuRequested.connect(
                    lambda pos, b=b, v=v: self._menu(b, v, pos))
                b.clicked.connect(lambda on, i=v.id: self.switched.emit(i, on))
                self._tiles[v.id] = b
        self._place()
        self.sync(self.current)

    def _place(self):
        g = self._grid
        cols = max(1, self._cols or 3)
        cards = [*self._tiles.values(), self.make_tile]
        for i, b in enumerate(cards):
            g.removeWidget(b)
            g.addWidget(b, i // cols, i % cols)
        for c in range(MAX_COLS + 1):   # spare width after the last card
            g.setColumnStretch(c, 1 if c == min(cols, len(cards)) else 0)
        w = (self.width() - (cols - 1) * TILE_GAP) // cols
        for b in cards:
            b.setFixedWidth(max(w, DETAIL_MIN_W))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            cols = max(1, min(MAX_COLS, (self.width() + TILE_GAP) // (DETAIL_MIN_W + TILE_GAP)))
            self._cols = cols
            self._place()

    def sync(self, voice: str):
        """Light the card of the voice the Speak tab reads with ("": none of these)."""
        self.current = voice
        for i, b in self._tiles.items():
            b.setChecked(i == voice)

    # ------------------------------------------------------------ voices
    def make_voice(self, _checked=False, clip: Path | None = None) -> MakeVoiceDialog:
        dlg = MakeVoiceDialog(self.window(), lambda n, c, o: clips.make(n, c, o, self.folder))
        if clip is not None:
            dlg.set_clip(clip)

        def done(code):
            if code and dlg.voice is not None:
                self.refresh()
                self.voices_changed.emit()
                busy.toast(self.window(), html.escape(_(
                    "{name} is ready. Click its card to read your typed lines with it.",
                    name=dlg.voice.name)), "ok")
        dlg.finished.connect(done)
        dlg.open()
        return dlg

    def _menu(self, b: VoiceTile, v: clips.ClipVoice, pos):
        m = QMenu(b)
        if self.engine is not None:
            m.addAction(icons.icon("play"), _("Hear it"), lambda: self.hear(v))
        m.addAction(icons.icon("trash"), _("Remove"), lambda: self.remove_voice(v))
        m.popup(b.mapToGlobal(pos))

    def hear(self, v: clips.ClipVoice):
        self.lbl_sample.setText(_("Making a sample of {name}…", name=v.name))
        self.lbl_sample.show()

        def work():
            try:
                data, sr = clips.reader().synth(SAMPLE, v.path)
                busy.emit(self._sampled, data, sr, "", owner=self)
            except Exception as e:  # noqa: BLE001 - said on the card
                busy.emit(self._sampled, None, 0, errors.plain(e), owner=self)

        threading.Thread(target=work, name="clip-voice-sample", daemon=True).start()

    def _on_sample(self, data, sr: int, err: str):
        if data is None:
            self.lbl_sample.setText(_("Couldn't play a sample: {error}", error=err))
            return
        self.lbl_sample.hide()
        if self.engine is not None:
            self.engine.play(SAMPLE_ID, data, 1.0, preview=True, src_rate=sr)

    def remove_voice(self, v: clips.ClipVoice):
        """Remove at once; Undo puts it back (DESIGN: no "Are you sure?")."""
        try:
            kept = clips.remove(v)
        except OSError as e:
            busy.toast(self.window(), html.escape(_("Couldn't remove it: {error}",
                                                    error=errors.plain(e))), "error")
            return
        self.refresh()
        self.voices_changed.emit()

        def undo():
            try:
                clips.restore(kept)
            except OSError as e:
                busy.toast(self.window(), html.escape(_("Couldn't bring it back: {error}",
                                                        error=errors.plain(e))), "error")
                return
            self.refresh()
            self.voices_changed.emit()
        busy.toast(self.window(), html.escape(_("{name} is removed.", name=v.name)), "ok",
                   action=(_("Undo"), undo))

    # ------------------------------------------------------------ the add-on
    def installing(self) -> bool:
        return self._installing

    def _start(self, text: str):
        self._installing = True
        self._last_line = ""
        self._show()
        busy.set_busy(self.b_get, True)
        self.b_get.setText(text)
        self.bun_robot.build()
        self.lbl_install.show()
        self.lbl_install.setText(_("asking GitHub for the add-on…"))
        self.loading_bar.show()
        self.loading_bar.start()

    def _progress(self, done: int, total: int):
        if total:
            busy.emit(self._install_note, _("downloading: {percent}% of {size} MB",
                                            percent=done * 100 // total,
                                            size=f"{total / 1e6:.0f}"), owner=self)

    def _setup(self, info: mods.ModuleInfo) -> bool:
        busy.emit(self._install_note, _("setting up its Python environment (a few minutes)…"),
                  owner=self)
        return mods.install(info, lambda line: busy.emit(self._install_line, line, owner=self),
                            on_note=lambda t: busy.emit(self._install_note, t, owner=self))

    def _get(self):
        if self._installing:
            return
        self._start(_("Getting Pocket TTS…"))

        def work():
            try:
                offer = pockettts.latest()
                if offer is None:
                    raise mods.ModuleError(_("there's no Pocket TTS add-on to download yet"))
                info = pockettts.install(pockettts.fetch(offer, self._progress))
                busy.emit(self._install_done, self._setup(info), "", owner=self)
            except Exception as e:  # noqa: BLE001 - the button must come back
                if not isinstance(e, (mods.ModuleError, OSError, updates.UpdateError)):
                    applog.report(where="Pocket TTS download")
                busy.emit(self._install_done, False, pockettts.friendly(e), owner=self)

        threading.Thread(target=work, name="pocket-tts-get", daemon=True).start()

    def _repair(self):
        m = self.module
        if m is None or self._installing:
            return
        self._start(_("Getting Pocket TTS…"))
        busy.set_busy(self.b_install, True)
        self.lbl_install.setText(_("starting…"))

        def work():
            try:
                busy.emit(self._install_done, self._setup(m), "", owner=self)
            except Exception as e:  # noqa: BLE001 - the button must come back
                if not isinstance(e, (mods.ModuleError, OSError)):
                    applog.report(where="Pocket TTS install")
                busy.emit(self._install_done, False, errors.plain(e), owner=self)

        threading.Thread(target=work, name="pocket-tts-install", daemon=True).start()

    def _on_install_line(self, t: str):
        self._last_line = t

    def _on_install_done(self, ok: bool, err: str = ""):
        self._installing = False
        for b in (self.b_get, self.b_install):
            busy.set_busy(b, False)
        self.b_get.setText(_("Get Pocket TTS"))
        self.loading_bar.stop()
        self.loading_bar.hide()
        self.lbl_install.hide()
        self.bun_robot.stop_building(ok)
        self.refresh()
        if ok:
            busy.toast(self.window(), _("Pocket TTS is installed. Press Make a voice to "
                                        "make one from a clip."), "ok")
            if self.voices:
                self.voices_changed.emit()
        else:
            busy.toast(self.window(), html.escape(_(
                "Install failed: {error}. Press it again to retry.",
                error=err or self._last_line[-160:] or _("it stopped")).strip()), "error")

    def _remove_addon(self):
        if self._installing or self.module is None:
            return

        def go():
            clips.reader().close()      # its engine runs from the add-on's folder
            pockettts.remove()

        def done(_r=None):
            self.refresh()
            busy.toast(self.window(), _("Pocket TTS is removed. Your clip voices are kept "
                                        "for when you get it again."), "ok")

        busy.run_busy(self.b_remove, _("Removing…"), go, done)
