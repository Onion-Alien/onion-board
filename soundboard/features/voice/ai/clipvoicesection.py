"""The AI voices card's *Sounds in a clip's voice* section: get or remove the clip-voices add-on
(soundboard/addons/clipaddon.py), your clips (a voice each, speech/ai/clipvoices.py), and
adding one with its "I own this voice or have permission" tick.

    not set up   words + [Get voice from a clip] (+ progress while it downloads)
    set up       how fast this PC says a sound (the add-on's self-test), "for sounds
                 only"; your clips, [Add a clip], [Remove]

A clip voice is used on a sound (Edit sound → Effects → Voice: add_to_catalog puts your
clips in the picker's AI voice part). The panel (aivoicepanel.py) only places this
section and hands it the module list (set_modules).
"""
from __future__ import annotations

import html
import logging
import threading
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.addons import clipaddon
from soundboard.addons import modules as mods
from soundboard.core.diagnostics import applog, errors
from soundboard.core.upkeep import updates
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.speech.ai import clipvoices
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs import filewindow, modalframe
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import hint_label, icon_button
from soundboard.features.voice.ai.aivoicesections import (
    GetBox, SourceSection, addon_status, art_tile,
)
from soundboard.ui.kit.controls.elide import ElideLabel

log = logging.getLogger(__name__)


def add_to_catalog(cat) -> None:
    """Edit sound → Effects → Voice: your clip voices among the AI voices, once the
    add-on is set up (cat.ai_ready then also means they can be used)."""
    if clipvoices.module() is None:
        return
    mine = clipvoices.voices()
    if not mine:
        return
    if not cat.ai_ready:          # the Onion voices aren't set up: only the clips
        cat.ai = []
    cat.ai = list(cat.ai) + mine
    cat.ai_ready = True


def speed_words(test: dict) -> str:
    """What the add-on's self-test found, as one line for the section."""
    if not test:
        return _("For sounds only: a sound is said once when you save it, then kept.")
    rtf = float(test.get("sound_rtf") or 0)
    secs = max(1, round(10 * rtf))
    if test.get("gpu"):
        return _("Runs on your graphics card: a 10-second sound takes about {seconds} s. "
                 "For sounds only: said once when you save a sound, then kept.", seconds=secs)
    return _("Runs on your CPU (no DirectX 12 graphics card found): a 10-second sound "
             "takes about {seconds} s. For sounds only.", seconds=secs)


class ClipRow(QFrame):
    """One of your clips: its name, how long it is, Remove."""

    def __init__(self, clip: dict, on_remove):
        super().__init__()
        self.setObjectName("voicebox")   # an inner area, as the card's others
        self.clip = clip
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 8, 8, 8)
        h.setSpacing(10)
        pic = QLabel()
        icons.set_label_icon(pic, "mic", "accent", size=18)
        h.addWidget(pic)
        words = QVBoxLayout()
        words.setSpacing(0)
        self.name = ElideLabel()        # a long name ends in "…"
        self.name.setText(clip["name"])
        self.name.setToolTip(clip["name"])
        words.addWidget(self.name)
        words.addWidget(hint_label(_("A {seconds} s clip", seconds=f"{clip['seconds']:g}")))
        h.addLayout(words, 1)
        self.b_remove = icon_button("trash", _("Remove this clip voice"))
        self.b_remove.setFixedSize(28, 28)
        self.b_remove.clicked.connect(lambda: on_remove(clip))
        h.addWidget(self.b_remove)


class AddClipDialog(modalframe.ModalDialog):
    """Pick a clip, name it, tick that you own the voice or may use it. After exec():
    `path`, `name`."""

    def __init__(self, parent=None):
        super().__init__(parent, _("Add a voice from a clip"))
        from soundboard.ui.kit.dialogs.modals import keep_open
        keep_open(self)   # a click outside doesn't lose what was picked
        self.path = ""
        f = self.frame
        f.add_text(_("About 10 seconds of one person talking, with no music or other "
                     "voices. It stays on your PC."))
        pick = QHBoxLayout()
        pick.setSpacing(8)
        self.b_file = QPushButton(_("Choose a file…"))
        icons.set_icon(self.b_file, "folder")
        self.b_file.clicked.connect(self._choose)
        pick.addWidget(self.b_file)
        self.lbl_file = ElideLabel()      # one line; a long file name ends in "…"
        self.lbl_file.setObjectName("hint")
        self.lbl_file.setText(_("No file chosen"))
        pick.addWidget(self.lbl_file, 1)
        row = QWidget()
        row.setLayout(pick)
        pick.setContentsMargins(0, 0, 0, 0)
        f.add_widget(row)
        self.lbl_name = f.add_text(_("Name"))
        self.edit = QLineEdit()
        self.edit.setMaxLength(clipvoices.NAME_MAX)
        self.edit.setPlaceholderText(_("My clip voice"))
        self.edit.setAccessibleName(_("Name"))
        self.lbl_name.setBuddy(self.edit)
        f.add_widget(self.edit)
        self.chk_owned = QCheckBox(_("I own this voice or have permission to use it"))
        self.chk_owned.toggled.connect(self._check)
        f.add_widget(self.chk_owned)
        self.lbl_err = hint_label("")
        self.lbl_err.setSizePolicy(QSizePolicy.Policy.Expanding,   # the dialog's width,
                                   QSizePolicy.Policy.Preferred)   # not a narrow column
        theme.set_tone(self.lbl_err, "error")
        self.lbl_err.hide()
        f.add_widget(self.lbl_err)
        self.yes_btn = f.add_button(_("Add"), primary=True)
        self.no_btn = f.add_button(_("Cancel"))
        self.yes_btn.clicked.connect(self.accept)
        self.no_btn.clicked.connect(self.reject)
        self.frame.close_btn.clicked.connect(self.reject)
        self.focus_first(self.b_file)
        self.kind = "add_clip"
        self._check()

    def _choose(self):
        from soundboard.sounds.library import AUDIO_EXTS
        f = filewindow.open_file(
            self, _("Pick a clip"), str(Path.home()),
            _("Sounds ({patterns})", patterns=" ".join(f"*{x}" for x in sorted(AUDIO_EXTS))))
        if f:
            self.set_file(f)

    def set_file(self, f: str):
        self.path = f
        self.lbl_file.setText(Path(f).name)
        self.lbl_file.setToolTip(Path(f).name)
        edit = self.edit
        assert edit is not None   # made in __init__ (typed Optional on ModalDialog)
        if not edit.text().strip():
            edit.setText(Path(f).stem[:clipvoices.NAME_MAX])
        self._check()

    def show_error(self, text: str):
        self.lbl_err.setText(text)
        self.lbl_err.setVisible(bool(text))

    def _check(self):
        if self.yes_btn is not None:
            self.yes_btn.setEnabled(bool(self.path) and self.chk_owned.isChecked())

    @property
    def name(self) -> str:
        return self.edit.text().strip() if self.edit is not None else ""


class ClipVoiceSection(SourceSection):
    """Sounds in a clip's voice (the Voice from a clip add-on), on the AI voices card.
    `panel` is the AiVoicePanel: its modules_changed tells the Voice tab to look for
    add-ons again after a get / remove."""

    _done = Signal(bool, str)          # (from the get worker) it ended: worked?, error
    _note = Signal(str)                # (from the get worker) how far it is
    _added = Signal(object, str)       # (from the add worker) the clip, or an error

    def __init__(self, panel=None):
        super().__init__(_("Sounds in a clip's voice"), "mic",
                         _("Give it about 10 seconds of someone talking, and your sounds "
                           "can be said in that voice. Runs on your PC."))
        self._remove_btn = self.add_action(
            "trash", _("Remove add-on"), self._remove,
            _("Deletes the add-on and its voice model (about 820 MB) from this PC. Your "
              "clips stay."))
        self.panel = panel
        self.module: mods.ModuleInfo | None = None
        self._getting = False
        self._last_line = ""

        # ---- not set up: what it is, Get, then the download's progress
        self.missing = GetBox(art_tile("mic"))
        self.lbl_missing = self.missing.words
        self.b_get = self.missing.add_button(QPushButton(_("Get voice from a clip")))
        icons.set_icon(self.b_get, "download")
        self.b_get.setToolTip(_("An optional add-on: about 820 MB, from this project's GitHub "
                                "page."))
        self.b_get.clicked.connect(self._get)
        self.lbl_progress = self.missing.note
        self.loading_bar = self.missing.bar
        self.body.addWidget(self.missing)

        # ---- set up: how fast, your clips, Add a clip
        self.ready = QWidget()
        rv = QVBoxLayout(self.ready)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(8)
        self.lbl_speed = hint_label("")
        rv.addWidget(self.lbl_speed)
        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(8)
        rv.addLayout(self.list_box)
        self.lbl_empty = hint_label(_("No clip voices yet. Add a clip of someone talking, "
                                      "then pick it on a sound: Edit sound → Advanced → "
                                      "Effects → Voice."))
        rv.addWidget(self.lbl_empty)
        self.lbl_use = hint_label(_("Use one on a sound: Edit sound → Advanced → Effects → "
                                    "Voice."))
        rv.addWidget(self.lbl_use)
        arow = QHBoxLayout()
        arow.setSpacing(8)
        self.b_add = QPushButton(_("Add a clip"))
        icons.set_icon(self.b_add, "plus")
        self.b_add.clicked.connect(self.add_clip)
        arow.addWidget(self.b_add)
        arow.addStretch(1)
        rv.addLayout(arow)
        self.body.addWidget(self.ready)
        self.rows: list[ClipRow] = []

        self._done.connect(self._get_done)
        self._note.connect(self._on_note)
        self._added.connect(self._add_done)
        self.set_modules([])

    # ------------------------------------------------------------ state
    def set_modules(self, module_list: list[mods.ModuleInfo]):
        self.module = next((m for m in module_list
                            if m.id == clipaddon.MODULE_ID and not m.error), None)
        self.refresh()

    def is_ready(self) -> bool:
        m = self.module
        return m is not None and clipvoices.module([m.path.parent]) is not None

    def refresh(self):
        ok = self.is_ready() and not self._getting
        m = self.module
        self.missing.setVisible(not ok)
        self.ready.setVisible(ok)
        self._remove_btn.setVisible(m is not None and not self._getting
                                    and clipaddon.can_remove(m))
        self.set_status(*addon_status(m, ok, self._getting))
        if not self._getting:
            self.b_get.setText(_("Repair") if (m is not None and m.broken) else
                               _("Get voice from a clip") if m is None else
                               _("Install voice from a clip"))
        self.b_get.setVisible(not net.offline() or self._getting)
        if m is None:
            self.lbl_missing.setText(_(
                "An optional add-on (about 820 MB: the voice model and its runtime). "
                "Nothing is downloaded until you press Get voice from a clip."))
        elif m.broken:
            self.lbl_missing.setText(_("Voice from a clip stopped working: the Python it was "
                                       "set up with is gone from this PC. Press Repair to "
                                       "set it up again."))
        else:
            self.lbl_missing.setText(_("Voice from a clip needs a one-time install first: "
                                       "about 820 MB (the voice model and its runtime)."))
        if ok:
            self.lbl_speed.setText(speed_words(clipvoices.speed(m)))
            self._fill()

    def _fill(self):
        for r in self.rows:
            self.list_box.removeWidget(r)
            r.hide()                # gone now, not when the delete is processed
            r.deleteLater()
        self.rows = [ClipRow(c, self._remove_clip) for c in clipvoices.clips()]
        for r in self.rows:
            self.list_box.addWidget(r)
        self.lbl_empty.setVisible(not self.rows)
        self.lbl_use.setVisible(bool(self.rows))

    def _changed(self):
        if self.panel is not None and hasattr(self.panel, "modules_changed"):
            self.panel.modules_changed.emit()

    # ------------------------------------------------------------ get / remove
    def _get(self):
        if self._getting:
            return
        m = self.module
        self._getting = True
        log.info("Voice from a clip: %s", "downloading the add-on" if m is None
                 else f"setting up {m.version}")
        self._last_line = ""
        busy.set_busy(self.b_get, True)
        self.b_get.setText(_("Getting voice from a clip…"))
        self._remove_btn.setVisible(False)
        self.set_status(*addon_status(m, False, True))
        self.missing.start(_("asking GitHub for the add-on…") if m is None
                           else _("starting…"))

        def progress(done: int, total: int):
            if total:
                busy.emit(self._note, _("downloading: {percent}% of {size} MB",
                                        percent=done * 100 // total,
                                        size=f"{total / 1e6:.0f}"), owner=self)

        def line(t: str):
            self._last_line = t
            if t.startswith("Downloading the voice model:"):
                pct = t.rsplit(":", 1)[1].strip().rstrip("%").strip()
                busy.emit(self._note, _("downloading the voice model: {percent}% of about "
                                        "820 MB", percent=pct), owner=self)
            elif t.startswith("Checking the voice model"):
                busy.emit(self._note, _("checking the voice model…"), owner=self)
            elif "--self-test" in t:
                busy.emit(self._note, _("timing your PC (about a minute)…"), owner=self)

        def work():
            try:
                info = m
                if info is None:
                    offer = clipaddon.latest()
                    if offer is None:
                        raise mods.ModuleError(_("there's no Voice from a clip add-on to "
                                                 "download yet"))
                    info = clipaddon.install(clipaddon.fetch(offer, progress))
                busy.emit(self._note, _("setting up its Python environment (a few minutes)…"),
                          owner=self)
                ok = mods.install(info, line, on_note=lambda t: busy.emit(self._note, t,
                                                                          owner=self))
                busy.emit(self._done, ok, "", owner=self)
            except Exception as e:  # noqa: BLE001 - the button must come back
                if not isinstance(e, (mods.ModuleError, OSError, updates.UpdateError)):
                    applog.report(where="Voice from a clip download")
                busy.emit(self._done, False, clipaddon.friendly(e), owner=self)

        threading.Thread(target=work, name="clip-voices-get", daemon=True).start()

    def _on_note(self, t: str):
        self.lbl_progress.setText(t)

    def _get_done(self, ok: bool, err: str):
        self._getting = False
        busy.set_busy(self.b_get, False)
        self.missing.stop()
        self._changed()     # a fresh download is a new module folder
        self.refresh()
        if ok:
            log.info("Voice from a clip: set up")
            busy.toast(self, _("Voice from a clip is set up. Add a clip to make a voice."), "ok")
        else:
            why = errors.inside(err or self._last_line[-160:])
            log.warning("Voice from a clip: install failed: %s", why)
            # nothing downloaded yet (offline, GitHub down): no add-on folder to point at
            text = (_("⚠ Install failed: {error}. Press it again to retry.", error=why)
                    if self.module is None else
                    _("⚠ Install failed: {error}. Press it again to retry; if it keeps "
                      "failing, run install.bat in the add-on's folder to see why.",
                      error=why))
            busy.toast(self, html.escape(text.removeprefix("⚠ ")), "error")

    def _remove(self):
        m = self.module
        if m is None or self._getting:
            return
        if not modalframe.confirm(self, _("Remove Voice from a clip?"),
                                  _("The add-on and its voice model (about 820 MB) are "
                                    "deleted from this PC. Your clips stay, and sounds "
                                    "already said in them keep how they sound."),
                                  _("Remove"), danger=True):
            return
        log.info("Voice from a clip: removing the add-on")

        def go():
            clipaddon.remove(m)

        def done(_r=None):
            self._changed()
            busy.toast(self, _("Voice from a clip is removed."), "ok")

        self.removing(go, done, self.refresh)

    # ------------------------------------------------------------ your clips
    def add_clip(self, path: str = ""):
        d = AddClipDialog(self)
        if path:
            d.set_file(path)
        self._dialog = d
        modalframe._opened(d)   # (tests answer it)
        try:
            if d.exec():
                self._adding(d.path, d.name)
        finally:
            self._dialog = None
            d.deleteLater()

    def _adding(self, path: str, name: str):
        busy.set_busy(self.b_add, True)
        self.b_add.setText(_("Adding…"))

        def work():
            try:
                busy.emit(self._added, clipvoices.add(path, name, True), "", owner=self)
            except ValueError as e:
                log.info("clip not added: %s", e)
                busy.emit(self._added, None, str(e), owner=self)
            except Exception as e:  # noqa: BLE001 - a file it can't read: say so
                log.info("clip %s not added: %s", path, e)
                busy.emit(self._added, None, _("{name} isn't a sound this app can read.",
                                               name=Path(path).name), owner=self)

        threading.Thread(target=work, name="clip-voice-add", daemon=True).start()

    def _add_done(self, clip, err: str):
        busy.set_busy(self.b_add, False)
        self.b_add.setText(_("Add a clip"))
        if clip is None:
            usage.used("clip-voice-add-failed")
            busy.toast(self, html.escape(err), "error")
            return
        usage.used("clip-voice-added")
        self._fill()
        busy.toast(self, _("✓ Added “{name}”. Pick it on a sound: Edit sound → Advanced → "
                           "Effects → Voice.", name=html.escape(clip["name"])), "ok")

    def _remove_clip(self, clip: dict):
        usage.used("clip-voice-removed")
        data = clipvoices.clip_bytes(clip["id"])
        try:
            clipvoices.remove(clip["id"])
        except OSError as e:
            log.warning("couldn't remove clip %s: %s", clip["id"], e)
            busy.toast(self, html.escape(errors.plain(e)), "error")
            self._fill()
            return
        self._fill()

        def undo():
            if not data:
                return
            try:
                clipvoices.restore(clip, data)
            except OSError as e:
                log.warning("couldn't put back clip %s: %s", clip["id"], e)
                busy.toast(self, html.escape(errors.plain(e)), "error")
            self._fill()

        busy.toast(self, _("Removed “{name}”.", name=html.escape(clip["name"])), "ok",
                   action=(_("Undo"), undo))
