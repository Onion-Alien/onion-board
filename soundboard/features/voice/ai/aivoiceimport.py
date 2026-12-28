"""The AI voices card's Import a model section: voices you trained yourself, brought in.

    + card (or a file dropped on the section) ─ ImportDialog: its name, and "I own this
    voice or have permission" (never ticked for you, asked every time) ─ a worker:
    the voice-import add-on installed the first time, then aivoiceimport.run_import ─
    the new voice's card here, picked and talked with like any AI voice

The section's cards are the AI voices card's own (AiVoicePanel._tile, made by
_fill_tiles from read_voices): this places them in its own grid (place()), so picking,
hotkeys, Edit voice and sounds said in a voice all work the same.

An RVC model (.pth or .onnx, speech/ai/rvcvoices.py) is for sounds only: its card is made
here (rvc tiles: no live voice to pick), it's on Edit sound → Advanced → Effects → Voice
(add_rvc_to_catalog), and its first import also fetches the RVC files (~230 MB).
"""
from __future__ import annotations

import html
import logging
import threading
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from soundboard.addons import modules as mods
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.speech.ai import aivoiceimport as imp
from soundboard.speech.ai import rvcvoices
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.dialogs import filewindow
from soundboard.ui.kit.dialogs.modalframe import ModalDialog
from soundboard.ui.kit.dialogs.modals import keep_open
from soundboard.ui.kit.visuals.meters import LoadingBar
from soundboard.ui.kit.panels.panel import UndoBar, hint_label
from soundboard.features.voice.ai.aivoicesections import SourceSection
from soundboard.features.voice.effects.voicefxpanel import (
    DETAIL_MIN_W, MAX_COLS, TILE_ART, TILE_GAP,
                                              TILE_MIN_W, VoiceTile)

log = logging.getLogger(__name__)

FILE_TYPES = "checkpoint_*.pt.gz beatrice_paraphernalia_*.toml *.pt.gz *.pt *.pth *.onnx"


def add_rvc_to_catalog(cat) -> None:
    """Edit sound → Effects → Voice: your RVC voices among the AI voices, once the
    converter has the RVC files (cat.ai_ready then also means they can be used)."""
    if rvcvoices.converter() is None:
        return
    mine = rvcvoices.voices()
    if not mine:
        return
    if not cat.ai_ready:          # the Onion voices aren't set up: only these
        cat.ai = []
    cat.ai = list(cat.ai) + mine
    cat.ai_ready = True


def step_text(step: str) -> str:
    """What the section says while an import is at `step` (aivoiceimport.STEPS)."""
    return {
        "install": _("Setting up the converter (a few minutes, only the first time)…"),
        "rvc-install": _("Getting the converter ready for RVC (only the first time)…"),
        "rvc-download": _("Downloading the RVC files (about {size} MB, only the first "
                          "time)…", size=rvcvoices.SHARED_MB),
        "load": _("Reading the model…"),
        "stream": _("Converting the voice (1 of 3)…"),
        "light": _("Converting the voice (2 of 3)…"),
        "voices": _("Converting the voice (3 of 3)…"),
        "test": _("Trying it on this PC…"),
    }.get(step, _("Converting the voice…"))


def refused_text(why: str) -> str:
    """Why a dropped or picked file can't be imported (aivoiceimport.Refused)."""
    return {
        "index": _("That's an RVC model's search index. Pick the .pth file beside it "
                   "instead."),
        "vst": _("That's a voice for the Beatrice VST. Pick the checkpoint_….pt.gz file "
                 "beside its folder instead."),
        "missing": _("That's the voice's folder, but its checkpoint_….pt.gz file isn't "
                     "beside it."),
        "size": _("That file is too small or too big to be a voice model."),
    }.get(why, _("That isn't a voice model. Pick a .pth (RVC) or the checkpoint_….pt.gz "
                 "file beatrice-trainer made."))


def failed_text(why: str) -> str:
    """Why an import didn't work (aivoiceimport.Failed, or "install")."""
    if why == "full":
        return ngettext("You have {n} imported model already: delete it to import another.",
                        "You have {n} imported models already: delete one to import another.",
                        imp.MAX_IMPORTS)
    return {
        "install": _("Couldn't set up the converter. Check your connection and try again."),
        "unsafe": _("That file holds code, not just a voice, so it wasn't opened. Only "
                    "import models from people you trust."),
        "not-beatrice": _("That isn't a Beatrice voice model. Pick the checkpoint_….pt.gz "
                          "file beatrice-trainer made."),
        "version": _("That model was made with a beatrice-trainer this can't read yet."),
        "not-rvc": _("That isn't an RVC voice model. Pick the .pth file of an RVC voice."),
        "rvc-version": _("That RVC model is a kind this can't read yet (only RVC v1 and "
                         "v2 voices)."),
        "memory": _("Not enough free memory to convert it: close a big program and try "
                    "again."),
        "setup": _("The converter isn't set up right. Press Try again to set it up again."),
        "wont-run": _("It converted, but the AI voice couldn't run it. Update AI voices "
                      "and try again."),
        "rvc-wont-run": _("It converted, but it couldn't say a test line on this PC. "
                          "Try again, or pick another model."),
        "timeout": _("Converting took far too long, so it was stopped."),
        "disk": _("Not enough free space: each model needs about 80 MB."),
        "rvc-disk": _("Not enough free space: each RVC model needs about {size} MB.",
                      size=rvcvoices.MODEL_MB),
    }.get(why, _("That file couldn't be read. It may be damaged, or still downloading."))


def _wide_hint(text: str) -> QLabel:
    """A hint line as wide as the card (on the frame, one at its own width wraps early)."""
    lbl = hint_label(text)
    lbl.setMinimumWidth(1)
    lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return lbl


class ImportDialog(ModalDialog):
    """The name and the permission tick, for one file, on the shared modal frame. The
    tick is never set for you and Import can't be pressed without it."""

    def __init__(self, found: imp.Found, first: bool, parent: QWidget,
                 rvc_first: bool = False):
        super().__init__(parent, _("Import a voice model"))
        keep_open(self)   # (a typed name isn't lost to a click outside)
        f = self.frame
        f.subtitle.setTextFormat(Qt.TextFormat.PlainText)
        f.subtitle.setText(found.checkpoint.name)
        f.subtitle.show()
        lbl = f.add_text(_("Name"))
        self.name = QLineEdit(found.name)
        self.name.setMaxLength(imp.MAX_NAME)
        self.name.setAccessibleName(_("Name"))
        lbl.setBuddy(self.name)
        f.add_widget(self.name)
        self.ok = QCheckBox(_("I own this voice, or its owner said I can use it"))
        f.add_widget(self.ok)
        f.add_widget(_wide_hint(_("Never import a voice made to sound like a real person "
                                  "without their OK.")))
        if found.kind == "rvc":
            f.add_widget(_wide_hint(_("RVC voices are for sounds only (Edit sound → "
                                      "Advanced → Effects → Voice): too slow to talk "
                                      "through live.")))
        if first:
            f.add_widget(_wide_hint(_("The first import sets up the converter: about 140 MB "
                                      "to download, 600 MB on this PC.")))
        if found.kind == "rvc" and (first or rvc_first):
            f.add_widget(_wide_hint(_("The first RVC import also downloads about {size} MB "
                                      "of RVC files.", size=rvcvoices.SHARED_MB)))
        self.go = f.add_button(_("Import"), primary=True)
        cancel = f.add_button(_("Cancel"))
        self.go.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.yes_btn, self.no_btn, self.edit = self.go, cancel, self.name
        self.ok.toggled.connect(self._can_go)
        self.name.textChanged.connect(self._can_go)
        self._can_go()
        self.focus_first(self.name)

    def _can_go(self, *_a):
        self.go.setEnabled(self.ok.isChecked() and bool(imp.clean_name(self.name.text())))

    def result_name(self) -> str:
        return imp.clean_name(self.name.text())


class ImportSection(SourceSection):
    """Import a model: its voices' cards, a + card to import one, and how an import
    is going. `panel` is the AI voices card (AiVoicePanel)."""

    _stepped = Signal(str)
    _finished = Signal(bool, object, str)      # ok, the new voices, why it failed

    def __init__(self, panel):
        super().__init__(_("Import a model"), "folder",
                         _("Voices you trained yourself: Beatrice ones to talk with, RVC "
                           "ones (.pth) for sounds."))
        self.panel = panel
        self.store = imp.Store()
        self.rvc = rvcvoices.Store()
        self._rvc_tiles: dict[str, VoiceTile] = {}
        self.converter: mods.ModuleInfo | None = None
        self._busy = False
        self._cancel = threading.Event()
        self._last: tuple[imp.Found, str] | None = None   # for Try again
        self._dialog: ImportDialog | None = None
        self._cards: list[VoiceTile] = []
        self._can = False      # AI voices and the converter are here: + imports
        self._cols = 3
        # its cards' fixed widths mustn't hold the panel wide: the panel's width picks
        # the columns (_fit_width), then place() sizes the cards to them
        pol = self.sizePolicy()
        pol.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.setSizePolicy(pol)
        self.setAcceptDrops(True)
        imp.prune()

        self.grid = QGridLayout()
        self.grid.setSpacing(TILE_GAP)
        self.body.addLayout(self.grid)
        t = self.add_tile = VoiceTile(_("Import a model"))
        t.setCheckable(False)
        t.star.hide()
        icons.set_icon(t, "plus", "muted", size=TILE_ART, gap=False)
        t.set_detail(_("Drop a file or choose one"))
        t.setIconSize(QSize(TILE_ART, TILE_ART))
        t.setCursor(Qt.CursorShape.PointingHandCursor)
        t.clicked.connect(self.choose)
        self.grid.addWidget(t, 0, 0)

        # a file that can't be imported, or why AI voices must come first
        self.note = hint_label("")
        self.note.hide()
        self.body.addWidget(self.note)
        self.b_update = QPushButton(_("Update AI voices"))
        icons.set_icon(self.b_update, "reload")
        self.b_update.clicked.connect(lambda: self.panel._install(update=True))
        self.b_update.hide()
        self.body.addWidget(self.b_update, 0, Qt.AlignmentFlag.AlignLeft)

        # an import at work: what it's doing, a bar, Stop
        self.work = QWidget()
        wv = QVBoxLayout(self.work)
        wv.setContentsMargins(0, 0, 0, 0)
        wv.setSpacing(8)
        wrow = QHBoxLayout()
        wrow.setSpacing(8)
        self.lbl_work = QLabel("")
        self.lbl_work.setWordWrap(True)
        self.lbl_work.setTextFormat(Qt.TextFormat.PlainText)
        wrow.addWidget(self.lbl_work, 1)
        self.b_stop = QPushButton(_("Stop"))
        self.b_stop.clicked.connect(self.stop)
        wrow.addWidget(self.b_stop)
        wv.addLayout(wrow)
        self.bar = LoadingBar()
        wv.addWidget(self.bar)
        self.work.hide()
        self.body.addWidget(self.work)

        # an import that failed: why, and Try again
        self.fail = QWidget()
        fv = QHBoxLayout(self.fail)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(8)
        self.lbl_fail = hint_label("")
        self.lbl_fail.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_tone(self.lbl_fail, "error")
        fv.addWidget(self.lbl_fail, 1)
        self.b_retry = QPushButton(_("Try again"))
        self.b_retry.clicked.connect(self.retry)
        fv.addWidget(self.b_retry, 0, Qt.AlignmentFlag.AlignTop)
        self.fail.hide()
        self.body.addWidget(self.fail)

        self.undo_bar = UndoBar(_("Bring the voice back"))
        self.body.addWidget(self.undo_bar)

        # bound methods, not lambdas holding self: those kept a closed Voice tab alive
        self._stepped.connect(self._show_step)
        self._finished.connect(self._done)

    def _show_step(self, step: str):
        self.lbl_work.setText(step_text(step))

    # ------------------------------------------------------------ state
    def set_modules(self, module_list: list[mods.ModuleInfo]):
        self.converter = next((m for m in module_list
                               if m.id == imp.ADDON_ID and not m.error), None)
        self.refresh()

    def _ai(self):
        m = self.panel.module
        return m if m is not None and m.installed and not getattr(m, "broken", False) else None

    def refresh(self):
        """What can be done now: nothing without AI voices, Update with an old one."""
        ai = self._ai()
        old = ai is not None and not imp.version_ok(ai)
        can = ai is not None and not old and self.converter is not None
        self._can = can
        # (a + card that does nothing is a dead button: gone till it works)
        self.add_tile.setVisible(can and not self._busy)
        why = ("" if can else
               _("Imported voices run on AI voices: get them above first.") if ai is None
               else _("Imported voices need a newer AI voices add-on.") if old
               else _("The converter that comes with Onion Board is missing: reinstall the "
                      "app to import models."))
        self.add_tile.setToolTip(why)
        if why or self.note.property("refused"):
            self._note(why or self.note.text(), refused=bool(self.note.property("refused")
                                                            and not why))
        else:
            self.note.hide()
        self.b_update.setVisible(old and not self.panel.installing())
        self.set_status(*(("", "") if can else
                          (_("Needs AI voices"), "muted") if ai is None else
                          (_("Needs an update"), "warn") if old else
                          (_("Needs repair"), "warn")))

    def _note(self, text: str, refused: bool = False):
        self.note.setText(text)
        self.note.setProperty("refused", refused)
        theme.set_tone(self.note, "error" if refused else "")
        self.note.setVisible(bool(text))

    def place(self, tiles: dict[str, VoiceTile], cols: int):
        """The imported voices' cards (made by the panel), then the + card, in the
        Onion voices' columns."""
        g = self.grid
        self._cols = max(1, cols)
        self.add_tile.set_detailed(self.panel._detailed)
        for w in (*self._cards, self.add_tile):
            g.removeWidget(w)
        order = [v["id"] for v in self.store.voices if v["id"] in tiles]
        self._cards = [tiles[i] for i in order] + self._make_rvc_tiles()
        for i, w in enumerate([*self._cards, self.add_tile]):
            g.addWidget(w, i // self._cols, i % self._cols)
            if w is not self.add_tile:
                w.star.hide()   # (Favorites would pull it out of this section)
                w.show()
        self.add_tile.setVisible(self._can and not self._busy)
        n = len(self._cards) + 1
        for c in range(MAX_COLS + 1):   # spare width after the last card, not between
            g.setColumnStretch(c, 1 if c == min(self._cols, n) else 0)
        self._size_cards()

    def _make_rvc_tiles(self) -> list[VoiceTile]:
        """A card for each RVC voice: not one to pick (no live voice), it says where to
        use it; right-click deletes it."""
        from soundboard.features.voice.ai.aivoicecards import voice_icon
        have = {v["id"] for v in self.rvc.voices
                if (imp.models_dir() / v["model"]).is_dir()}
        for vid in [i for i in self._rvc_tiles if i not in have]:
            t = self._rvc_tiles.pop(vid)
            self.grid.removeWidget(t)
            t.hide()
            t.deleteLater()
        out = []
        for v in self.rvc.voices:
            if v["id"] not in have:
                continue
            t = self._rvc_tiles.get(v["id"])
            if t is None:
                t = self._rvc_tiles[v["id"]] = VoiceTile(v["name"])
                t.setCheckable(False)
                t.setIcon(voice_icon({"id": v["id"], "name": v["name"], "emoji": "🎙️"}))
                t.setIconSize(QSize(TILE_ART, TILE_ART))
                t.set_detail(_("For sounds only"))
                t.setToolTip(_("RVC voice, for sounds only: pick it in Edit sound → "
                               "Advanced → Effects → Voice. Right-click to delete it."))
                t.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                t.customContextMenuRequested.connect(
                    lambda pos, i=v["id"], w=t: self._rvc_menu(i, w.mapToGlobal(pos)))
                t.clicked.connect(self._rvc_clicked)
            else:
                self.grid.removeWidget(t)
            t.set_detailed(self.panel._detailed)
            out.append(t)
        return out

    def _rvc_clicked(self):
        self._note(_("RVC voices are for sounds: open a sound's Edit sound → Advanced → "
                     "Effects → Voice and pick it there."))

    def _rvc_menu(self, vid: str, pos: QPoint):
        m = QMenu(self)
        m.addAction(icons.icon("trash", "danger_text"), _("Delete"),
                    lambda: self.delete_rvc(vid))
        m.exec(pos)

    def _size_cards(self):
        """As wide as the Onion voices' cards (as the panel's _size_servers)."""
        w = (self.width() - (self._cols - 1) * TILE_GAP) // self._cols
        least = DETAIL_MIN_W if self.panel._detailed else TILE_MIN_W
        for b in (*self._cards, self.add_tile):
            b.setMinimumWidth(least)
            b.setMaximumWidth(max(w, least))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self._size_cards()

    # ------------------------------------------------------------ importing
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and self._can and not self._busy:
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = [u for u in e.mimeData().urls() if u.isLocalFile()]
        if urls:
            e.acceptProposedAction()
            self.start(Path(urls[0].toLocalFile()))

    def choose(self):
        f = filewindow.open_file(
            self.window(), _("Import a voice model"), "",
            _("Voice models ({patterns})", patterns=FILE_TYPES))
        if f:
            self.start(Path(f))

    def start(self, path: Path):
        """A dropped or picked file: check it, ask its name and the tick, import it."""
        if self._busy or not self._can:
            return
        self.fail.hide()
        try:
            found = imp.inspect(path)
        except imp.Refused as e:
            usage.used("voice-import-refused")
            log.info("import a model: %s refused (%s)", path.suffix, e.why)
            self._note(refused_text(e.why), refused=True)
            return
        self._note("")
        log.info("import a model: a %s model picked", found.kind)
        if (self.rvc if found.kind == "rvc" else self.store).full():
            log.info("import a model: the %s voices are full", found.kind)
            self._show_failed("full")
            return
        conv = self.converter
        d = self._dialog = ImportDialog(
            found, not (conv and conv.installed), self.window(),
            rvc_first=found.kind == "rvc" and not (conv and rvcvoices.ready(conv)))
        d.finished.connect(lambda code: self._answered(d, found, code))
        d.open()

    def _answered(self, d: ImportDialog, found: imp.Found, code: int):
        self._dialog = None
        if code == QDialog.DialogCode.Accepted and not self._busy:
            self._go(found, d.result_name())
        d.deleteLater()

    def retry(self):
        if self._last is not None and not self._busy:
            self.fail.hide()
            self._go(*self._last)

    def stop(self):
        log.info("import a model: stop pressed")
        self._cancel.set()
        self.b_stop.setEnabled(False)

    def _go(self, found: imp.Found, name: str):
        conv = self.converter
        if conv is None:        # (refresh() says why and offers no import without it)
            self.refresh()
            return
        self._last = (found, name)
        usage.used("voice-import-started")
        self._busy = True
        self._cancel.clear()
        self.b_stop.setEnabled(True)
        self.lbl_work.setText(step_text("load"))
        self.work.show()
        self.bar.start()
        self.refresh()
        ai = self._ai()

        def work():
            try:
                if not conv.installed or conv.broken:
                    self._stepped.emit("install")
                    if not mods.install(conv, lambda _l: None):
                        self._finished.emit(False, [], "install")
                        return
                if found.kind == "rvc":
                    voices = rvcvoices.run_import(conv, found, name, self._stepped.emit,
                                                  self._cancel.is_set, self.rvc)
                else:
                    voices = imp.run_import(conv, ai, found, name, self._stepped.emit,
                                            self._cancel.is_set, self.store)
                self._finished.emit(True, voices, "")
            except imp.Failed as e:
                log.warning("import failed (%s): %s", e.why, e.text)
                if e.why != "stopped":
                    usage.failed("voice-import", found.kind, *e.words())
                why = e.why
                if found.kind == "rvc" and why in ("version", "disk", "wont-run"):
                    why = "rvc-" + why
                self._finished.emit(False, [], why)
            except Exception as e:  # noqa: BLE001
                log.exception("import failed")
                usage.failed("voice-import", found.kind, *usage.error_detail(e))
                self._finished.emit(False, [], "bad-file")
        threading.Thread(target=work, daemon=True, name="voice-import").start()

    def _done(self, ok: bool, voices: list, why: str):
        self._busy = False
        self.bar.stop()
        self.work.hide()
        log.info("import a model: %s", "done: " + ", ".join(v["id"] for v in voices) if ok
                 else why)
        if ok:
            usage.used("voice-import-done")
            kind = "rvc" if (voices and rvcvoices.is_rvc(voices[0]["id"])) else "beatrice"
            if kind in usage.VOICE_IMPORT_KINDS:
                usage.used(f"voice-import-done-{kind}")
            self.store.reload()
            self.rvc.reload()
            self.panel._resync()
            names = ", ".join(v["name"] for v in voices)
            if voices and rvcvoices.is_rvc(voices[0]["id"]):
                text = _("✓ “{name}” is ready: use it on a sound (Edit sound → Advanced → "
                         "Effects → Voice).", name=names)
            else:
                text = _("✓ “{name}” is ready: click it to talk in it.", name=names)
            busy.toast(self.window(), html.escape(text), "ok")
        elif why == "stopped":
            usage.used("voice-import-stopped")
        else:
            usage.used("voice-import-failed")
            self._show_failed(why)
        self.refresh()

    def _show_failed(self, why: str):
        self.lbl_fail.setText(failed_text(why))
        self.b_retry.setVisible(why not in ("full", "unsafe", "not-beatrice", "version",
                                            "not-rvc", "rvc-version"))
        self.fail.show()

    # ------------------------------------------------------------ deleting
    def delete(self, vid: str):
        gone = self.store.remove(vid)
        if not gone:
            return
        log.info("import a model: deleted voice %s", vid)
        self.panel._resync()
        self.undo_bar.show_for(_("Deleted “{name}”", name=gone[0]["name"]),
                               lambda: self._undo(gone))

    def _undo(self, gone: list[dict]):
        log.info("import a model: delete undone")
        if self.store.restore(gone):
            self.panel._resync()

    def delete_rvc(self, vid: str):
        gone = self.rvc.remove(vid)
        if not gone:
            return
        log.info("import a model: deleted RVC voice %s", vid)
        self.panel._resync()
        self.undo_bar.show_for(_("Deleted “{name}”", name=gone[0]["name"]),
                               lambda: self._undo_rvc(gone))

    def _undo_rvc(self, gone: list[dict]):
        log.info("import a model: RVC delete undone")
        if self.rvc.restore(gone):
            self.panel._resync()

    def busy(self) -> bool:
        return self._busy
