"""Train a voice: the My trained voices wizard (features/voice/ai/trainvoicesection.py opens it).

Three pages in one window (DESIGN: two steps = pages of one dialog), modeless, so the
board keeps working while it trains:

1. Your clips: drop audio files of one voice (or Add files…, or Record with the mic),
   name the voice, and say it's yours or you may use it. A bar fills towards the
   10 minutes the trainer wants.
2. Ready: the clips cleaned (soundboard.speech.ai.voicetrainer.clean: silence and noise
   between the words cut out), how much speech that left, any clip that couldn't be
   used, and Start training.
3. Training: how far it is and how long is left, Stop and Resume; then it's made into
   one of your voices (Use it). Closing the window leaves it training.
"""
from __future__ import annotations

import html
import logging
import threading
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

from soundboard.core.diagnostics import errors
from soundboard.i18n import _, ngettext
from soundboard.speech.ai import aivoiceimport as imp
from soundboard.speech.ai import voicetrainer as vt
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit import busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.visuals.meters import LoadingBar
from soundboard.ui.kit.dialogs import filewindow
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.panels.panel import Flow, hint_label, section_label

log = logging.getLogger(__name__)

AUDIO = (".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wma", ".webm", ".mp4")
PUMP_MS = 100


def clock(seconds: float) -> str:
    """12:34, or 1:02:03 past an hour."""
    s = max(0, int(round(seconds)))
    if s >= 3600:
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def minutes(seconds: float) -> str:
    """How long a stretch of speech is, in words: "9 min 40 s", "45 s"."""
    s = int(round(seconds))
    if s < 60:
        return _("{s} s", s=s)
    return _("{m} min {s} s", m=s // 60, s=s % 60) if s % 60 else _("{m} min", m=s // 60)


def time_left(seconds: float | None) -> str:
    if seconds is None:
        return _("working out how long it takes…")
    m = int(seconds // 60)
    if m < 1:
        return _("under a minute left")
    if m < 60:
        return ngettext("about {n} minute left", "about {n} minutes left", m)
    h, m = divmod(m, 60)
    return _("about {h} h {m} min left", h=h, m=m)


def decode(path: str):
    """A clip as (audio, rate) for voicetrainer.clean."""
    from engine.playback.engine import SR
    from soundboard.sounds.decode import decoding
    return decoding.decode(path), SR


class Pages(QWidget):
    """One page showing at a time, the window as tall as that page (a QStackedWidget is
    as tall as its tallest page)."""

    def __init__(self):
        super().__init__()
        self._v = QVBoxLayout(self)
        self._v.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self._now = 0

    def addWidget(self, page: QWidget):
        page.setVisible(not self._pages)
        self._pages.append(page)
        self._v.addWidget(page)

    def currentIndex(self) -> int:
        return self._now

    def setCurrentIndex(self, i: int):
        self._now = i
        for n, page in enumerate(self._pages):
            page.setVisible(n == i)


class TrainVoiceDialog(QDialog):
    """`control`: the section's TrainControl (it owns the training). `job`: the voice to
    carry on with (None: a new one)."""
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose the clips picked
    _measured = Signal(str, float)      # a clip's path, its length (-1: unreadable)
    _cleaned = Signal(list)             # the clips that couldn't be used
    _clean_note = Signal(int, int)

    def __init__(self, control, engine=None, job: vt.Job | None = None, parent=None):
        super().__init__(parent)
        self.control = control
        self.engine = engine
        self.job = job or vt.Job.new()
        self.lengths: dict[str, float] = {}
        self.take = None
        self._cleaning = False
        self.setWindowTitle(_("Train a voice"))
        self.setObjectName("trainvoice")
        self.setAcceptDrops(True)
        self.frame = ModalFrame(_("Train a voice"), _(
            "An AI voice of your own, from clips of one person talking."), mascot="bun")
        self.frame.close_btn.clicked.connect(self.close)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.frame)
        self.pages = Pages()
        self.frame.body.addWidget(self.pages)
        self._measured.connect(self._on_measured)
        self._cleaned.connect(self._on_cleaned)
        self._clean_note.connect(lambda i, n: self.clean_title.setText(
            _("Cleaning your clips: {i} of {n}…", i=i + 1, n=n)))

        self.pages.addWidget(self._clips_page())
        self.pages.addWidget(self._ready_page())
        self.pages.addWidget(self._train_page())

        self.b_back = self.frame.add_button(_("Back"), left=True)
        self.b_back.clicked.connect(lambda: self._show(0))
        self.b_next = self.frame.add_button(_("Next"), primary=True)
        self.b_next.clicked.connect(self._next)
        self.b_close = self.frame.add_button(_("Close"))
        self.b_close.clicked.connect(self.close)
        for b in (self.b_back, self.b_close):
            b.setAutoDefault(False)

        self._timer = QTimer(self, interval=PUMP_MS)
        self._timer.timeout.connect(self._tick)
        control.changed.connect(self._on_changed)
        control.voice_made.connect(self._on_made)
        self.setMinimumWidth(560)
        self.setMaximumWidth(620)
        fit.watch(self)
        for c in self.job.clips:
            self._measure(c)
        self.name.setText(self.job.name)
        self._show(2 if self.job.state not in ("clips", "ready") else
                   1 if self.job.state == "ready" else 0)

    # ------------------------------------------------------------ page 1: clips
    def _clips_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("modalpoint")
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        drop = QFrame()
        drop.setObjectName("voicebox")
        dv = QVBoxLayout(drop)
        dv.setContentsMargins(16, 14, 16, 14)
        dv.setSpacing(8)
        dv.addWidget(section_label(_("Drop clips of the voice here")))
        dv.addWidget(hint_label(_("One person talking, no music. Any audio file, or record "
                                  "it with your mic. 10 minutes or more makes a clearer "
                                  "voice.")))
        brow = QWidget()
        bf = Flow(brow, gap=8)
        self.b_add = QPushButton(_("Add files…"))
        icons.set_icon(self.b_add, "folder")
        self.b_add.clicked.connect(self._add_files)
        bf.addWidget(self.b_add)
        self.b_rec = QPushButton(_("Record"))
        self.b_rec.setCheckable(True)
        icons.set_icon(self.b_rec, "record", "danger_text")
        self.b_rec.setToolTip(_("Record yourself talking: read something out loud, the way "
                                "you'd talk in a game"))
        self.b_rec.clicked.connect(self._rec_clicked)
        bf.addWidget(self.b_rec)
        self.b_rec.setVisible(self.engine is not None)
        self.rec_time = QLabel("")
        self.rec_time.setObjectName("muted")
        self.rec_time.hide()
        bf.addWidget(self.rec_time)
        dv.addWidget(brow)
        v.addWidget(drop)

        self.clip_list = QListWidget()
        self.clip_list.setObjectName("pointlist")     # the kit's list (as restore points)
        self.clip_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.clip_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.clip_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.clip_list.hide()                         # until there's a clip
        self.clip_list.setMinimumHeight(96)
        self.clip_list.setMaximumHeight(170)
        self.clip_list.setAccessibleName(_("Your clips"))
        v.addWidget(self.clip_list)
        lrow = QHBoxLayout()
        lrow.setSpacing(8)
        self.total_words = QLabel("")
        lrow.addWidget(self.total_words, 1)
        self.b_remove_clip = QPushButton(_("Remove"))
        self.b_remove_clip.setObjectName("small")
        self.b_remove_clip.setToolTip(_("Take the picked clip off the list (the file stays)"))
        self.b_remove_clip.clicked.connect(self._remove_clip)
        lrow.addWidget(self.b_remove_clip)
        v.addLayout(lrow)
        self.goal_bar = QProgressBar()
        self.goal_bar.setObjectName("downloadprogress")
        self.goal_bar.setRange(0, vt.GOAL_S)
        self.goal_bar.setTextVisible(False)
        self.goal_bar.setFixedHeight(6)
        self.goal_bar.setAccessibleName(_("Clips so far, of the 10 minutes to aim for"))
        v.addWidget(self.goal_bar)

        nrow = QHBoxLayout()
        nrow.setSpacing(8)
        nrow.addWidget(QLabel(_("Voice name")))
        self.name = QLineEdit()
        self.name.setMaxLength(imp.MAX_NAME)
        self.name.setPlaceholderText(_("My trained voice"))
        self.name.textChanged.connect(lambda _t: self._update())
        nrow.addWidget(self.name, 1)
        v.addLayout(nrow)
        self.consent = QCheckBox(_("This is my own voice, or I have permission to use it"))
        self.consent.setToolTip(_("Never train a voice to sound like someone who hasn't said "
                                  "yes to it"))
        self.consent.toggled.connect(lambda _on: self._update())
        v.addWidget(self.consent)
        self.clip_list.itemSelectionChanged.connect(self._update)
        return page

    def _add_files(self):
        files = filewindow.open_files(
            self, _("Add clips"), "",
            _("Audio files") + " (" + " ".join("*" + e for e in AUDIO) + ")")
        self.add_clips(files)

    def add_clips(self, paths):
        added = 0
        for p in paths:
            p = str(p)
            if (Path(p).suffix.lower() in AUDIO and p not in self.job.clips
                    and len(self.job.clips) < vt.MAX_CLIPS):
                self.job.clips.append(p)
                self._measure(p)
                added += 1
        if added:
            self.job.state = "clips"
            self._update()

    def _measure(self, path: str):
        item = QListWidgetItem(Path(path).name + "  ·  …")
        item.setData(Qt.ItemDataRole.UserRole, path)
        item.setToolTip(path)
        item.setSizeHint(QSize(0, 30))
        self.clip_list.addItem(item)

        def work():
            try:
                audio, rate = decode(path)
                n = len(audio) / rate
            except Exception:  # noqa: BLE001 - shown as unreadable
                n = -1.0
            busy.emit(self._measured, path, n, owner=self)
        threading.Thread(target=work, name="train-clip-length", daemon=True).start()

    def _on_measured(self, path: str, seconds: float):
        self.lengths[path] = seconds
        for i in range(self.clip_list.count()):
            it = self.clip_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == path:
                it.setText(Path(path).name + "  ·  " +
                           (clock(seconds) if seconds >= 0 else _("can't be read")))
        self._update()

    def _remove_clip(self):
        for it in self.clip_list.selectedItems():
            path = it.data(Qt.ItemDataRole.UserRole)
            if path in self.job.clips:
                self.job.clips.remove(path)
            self.lengths.pop(path, None)
            self.clip_list.takeItem(self.clip_list.row(it))
        self._update()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if self.pages.currentIndex() != 0:
            return
        paths = []
        for u in e.mimeData().urls():
            p = Path(u.toLocalFile())
            if p.is_dir():
                paths += sorted(str(f) for f in p.rglob("*") if f.suffix.lower() in AUDIO)
            elif p.is_file():
                paths.append(str(p))
        self.add_clips(paths)
        e.acceptProposedAction()

    # recording
    def _rec_clicked(self):
        if self.take is None:
            from engine.capture.recorder import MicTake
            self.job.recordings.mkdir(parents=True, exist_ok=True)
            try:
                self.take = MicTake(self.engine, spool_path=self.job.recordings / "take.tmp.wav")
            except Exception:  # noqa: BLE001 - no mic: say so, the button comes back
                log.warning("couldn't start recording", exc_info=True)
                self.b_rec.setChecked(False)
                busy.toast(self, html.escape(_("Couldn't record: check your mic in Setup.")),
                           "warn")
                return
            self.b_rec.setText(_("Stop"))
            icons.set_icon(self.b_rec, "stop", "danger_text")
            self.rec_time.show()
            self._timer.start()
            return
        take, self.take = self.take, None
        self._timer.stop()   # (first: a full take would ask again at every tick)
        try:
            data = take.stop()
            n = 1 + sum(1 for _f in self.job.recordings.glob("recording-*.wav"))
            path = self.job.recordings / f"recording-{n}.wav"
            if len(data):
                vt.write_take(path, data)
                take.let_go()
        except Exception as e:  # noqa: BLE001 - no memory: it's all there, Stop works again
            self.take = take
            self.b_rec.setChecked(True)
            errors.warn(self, _("Couldn't save clip"), e)
            return
        self.b_rec.setChecked(False)
        self.b_rec.setText(_("Record"))
        icons.set_icon(self.b_rec, "record", "danger_text")
        self.rec_time.hide()
        if not len(data):
            busy.toast(self, html.escape(_("Nothing was recorded: your mic sent no sound. "
                                           "Check it in Setup → Your mic.")), "warn")
            return
        self.add_clips([str(path)])

    def _tick(self):
        if self.take is not None:
            self.take.pump()
            self.rec_time.setText(clock(self.take.seconds))
            if self.take.full:
                self._rec_clicked()

    # ------------------------------------------------------------ page 2: ready
    def _ready_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("modalpoint")
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        box = QFrame()
        box.setObjectName("voicebox")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(16, 14, 16, 14)
        bv.setSpacing(8)
        self.clean_title = section_label("")
        bv.addWidget(self.clean_title)
        self.clean_words = hint_label("")
        bv.addWidget(self.clean_words)
        self.clean_bar = LoadingBar()
        bv.addWidget(self.clean_bar)
        self.clean_warn = QLabel("")
        self.clean_warn.setWordWrap(True)
        self.clean_warn.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_tone(self.clean_warn, "warn")
        bv.addWidget(self.clean_warn)
        v.addWidget(box)
        self.gpu_words = hint_label("")
        v.addWidget(self.gpu_words)
        v.addStretch(1)
        return page

    def _clean(self):
        self._cleaning = True
        self.clean_title.setText(_("Cleaning your clips"))
        self.clean_words.setText(_("Cutting out silence and noise between the words…"))
        self.clean_warn.hide()
        self.clean_bar.show()
        self.clean_bar.start()
        self._update()
        job = self.job

        def work():
            bad = job.prepare(decode, lambda i, n: busy.emit(self._clean_note, i, n, owner=self))
            busy.emit(self._cleaned, bad, owner=self)
        threading.Thread(target=work, name="train-clean", daemon=True).start()

    def _on_cleaned(self, bad: list):
        self._cleaning = False
        self.clean_bar.stop()
        self.clean_bar.hide()
        job = self.job
        total = sum(s for s in self.lengths.values() if s > 0)
        self.clean_title.setText(_("{speech} of speech", speech=minutes(job.speech_s)))
        self.clean_words.setText(_("Kept from {total} of clips: the silence and noise "
                                   "between the words is cut out.", total=minutes(total)))
        warn = []
        if bad:
            warn.append(ngettext("{n} clip had no speech or couldn't be read, so it's left "
                                 "out.", "{n} clips had no speech or couldn't be read, so "
                                 "they're left out.", len(bad)))
        if job.speech_s < vt.MIN_S:
            warn.append(_("That's too little to train on: add clips until there's at least a "
                          "minute of speech."))
        elif job.speech_s < vt.GOAL_S:
            warn.append(_("It will work, but 10 minutes or more of speech makes a clearer "
                          "voice."))
        self.clean_warn.setText(" ".join(warn))
        self.clean_warn.setVisible(bool(warn))
        gpu = self.control.gpu if isinstance(self.control.gpu, vt.Gpu) else None
        self.gpu_words.setText(_(
            "It trains on your {card} at low priority, so you can keep playing: about an "
            "hour or more. Closing Onion Board stops it; Resume carries on.",
            card=gpu.name if gpu else _("graphics card")))
        self._update()

    # ------------------------------------------------------------ page 3: training
    def _train_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("modalpoint")
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        box = QFrame()
        box.setObjectName("voicebox")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(16, 14, 16, 14)
        bv.setSpacing(8)
        top = QHBoxLayout()
        self.train_title = section_label("")
        top.addWidget(self.train_title, 1)
        self.train_pct = QLabel("")
        self.train_pct.setObjectName("pickedname")
        top.addWidget(self.train_pct)
        bv.addLayout(top)
        self.train_bar = QProgressBar()
        self.train_bar.setObjectName("downloadprogress")
        self.train_bar.setTextVisible(False)
        self.train_bar.setFixedHeight(6)
        self.train_bar.setRange(0, 1000)
        self.train_bar.setAccessibleName(_("Training"))
        bv.addWidget(self.train_bar)
        self.train_words = hint_label("")
        self.train_words.setTextFormat(Qt.TextFormat.PlainText)
        bv.addWidget(self.train_words)
        self.train_error = QLabel("")
        self.train_error.setWordWrap(True)
        self.train_error.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_tone(self.train_error, "error")
        bv.addWidget(self.train_error)
        row = QWidget()
        rf = Flow(row, gap=8)
        self.b_stop = QPushButton(_("Stop"))
        icons.set_icon(self.b_stop, "stop")
        self.b_stop.setToolTip(_("Stops training. Resume carries on from the last save (every "
                                 "few minutes)."))
        self.b_stop.clicked.connect(self.control.stop)
        rf.addWidget(self.b_stop)
        self.b_resume = QPushButton(_("Resume"))
        icons.set_icon(self.b_resume, "play")
        self.b_resume.clicked.connect(lambda: self._start(resume=True))
        rf.addWidget(self.b_resume)
        self.b_make = QPushButton(_("Make the voice"))
        icons.set_icon(self.b_make, "reload")
        self.b_make.setToolTip(_("Training is done: try making it into a voice again"))
        self.b_make.clicked.connect(lambda: self.control.export(self.job))
        rf.addWidget(self.b_make)
        bv.addWidget(row)
        v.addWidget(box)
        self.keep_words = hint_label(_("You can close this window: it keeps training, and "
                                       "My trained voices shows how far it is."))
        v.addWidget(self.keep_words)
        v.addStretch(1)
        return page

    def _start(self, resume: bool = False):
        if not self.control.train(self.job, resume=resume):
            busy.toast(self, html.escape(_("Another voice is training: wait for it or stop "
                                           "it first.")), "warn")
        self._show(2)

    def _on_changed(self):
        cj = self.control.job
        if cj is not None and cj.id == self.job.id:
            self.job = cj
        self._update()

    def _on_made(self, vid: str):
        if self.job.voice_id == vid:
            self._update()

    # ------------------------------------------------------------ the pages together
    def _show(self, page: int):
        if page == 1:
            self.job.name = imp.clean_name(self.name.text()) or _("My trained voice")
            self.job.save()
            self.pages.setCurrentIndex(1)
            self._clean()
        else:
            self.pages.setCurrentIndex(page)
        self._update()
        self.adjustSize()

    def _next(self):
        page = self.pages.currentIndex()
        if page == 0:
            self._show(1)
        elif page == 1:
            self._start()
        elif self.job.state == "done":
            self.close()

    def _update(self):
        page = self.pages.currentIndex()
        job = self.job
        running = self.control.running(job)
        if page == 0:
            known = [s for s in self.lengths.values() if s > 0]
            total = sum(known)
            self.total_words.setText(
                ngettext("{n} clip, {time}", "{n} clips, {time}", len(self.job.clips),
                         time=minutes(total)) if self.job.clips else
                _("No clips yet"))
            self.goal_bar.setValue(min(int(total), vt.GOAL_S))
            self.clip_list.setVisible(bool(self.job.clips))
            self.b_remove_clip.setVisible(bool(self.job.clips))
            self.b_remove_clip.setEnabled(bool(self.clip_list.selectedItems()))
            self.b_next.setText(_("Next"))
            self.b_next.setEnabled(total >= vt.MIN_S and self.consent.isChecked()
                                   and self.take is None
                                   and len(known) == len(self.job.clips))
            self.b_next.setToolTip("" if self.b_next.isEnabled() else _(
                "Add at least a minute of clips and tick the box first"))
            self.b_back.hide()
        elif page == 1:
            self.b_back.show()
            self.b_back.setEnabled(not self._cleaning)
            self.b_next.setText(_("Start training"))
            self.b_next.setEnabled(not self._cleaning and job.speech_s >= vt.MIN_S
                                   and self.control.can_train() and not self.control.busy())
        else:
            self.b_back.setVisible(job.state in ("ready", "failed") and not running)
            self._update_training(job, running)
        self.b_next.setVisible(page < 2 or job.state == "done")

    def _update_training(self, job: vt.Job, running: bool):
        state = job.state
        self.train_bar.setRange(0, 1000)
        self.train_bar.setValue(int(job.step * 1000 / job.total) if job.total else 0)
        self.train_pct.setText(f"{job.percent()}%" if job.total else "")
        titles = {"training": _("Training “{name}”", name=job.name),
                  "exporting": _("Making “{name}” into a voice", name=job.name),
                  "done": _("“{name}” is ready", name=job.name),
                  "stopped": _("Training stopped"),
                  "failed": _("Training failed"),
                  "trained": _("Trained, but not made into a voice yet")}
        self.train_title.setText(titles.get(state, _("Training “{name}”", name=job.name)))
        if state == "training" and running:
            if job.total:
                words = _("Step {step} of {total}: {left}.", step=f"{job.step:,}",
                          total=f"{job.total:,}", left=time_left(job.seconds_left()))
            else:
                words = _("Getting ready: reading your clips and loading the trainer…")
        elif state == "exporting":
            words = _("Almost done: making it into a voice that runs on your CPU…")
        elif state == "done":
            words = _("It's on the AI voices card, under Import a model. Click it to talk in it.")
        elif state == "stopped":
            words = _("Resume carries on from the last save.")
        else:
            words = ""
        self.train_words.setText(words)
        self.train_words.setVisible(bool(words))
        self.train_error.setText(job.error if state in ("failed", "trained") else "")
        self.train_error.setVisible(bool(self.train_error.text()))
        self.b_stop.setVisible(running and state == "training")
        self.b_resume.setVisible(not running and state in ("stopped", "failed"))
        self.b_resume.setText(_("Resume") if job.can_resume() else _("Start again"))
        self.b_resume.setEnabled(not self.control.busy() and self.control.can_train())
        self.b_make.setVisible(not running and state == "trained")
        self.keep_words.setVisible(running)
        self.b_next.setText(_("Done"))
        self.b_next.setEnabled(True)
        self.b_close.setVisible(state != "done")      # (Done closes it)

    def closeEvent(self, e):
        if self.take is not None:     # a recording going: keep it, as Stop would
            tried = not self._timer.isActive()   # (Stop had no memory for it)
            self._rec_clicked()
            if self.take is not None and not tried:
                e.ignore()            # (it said why; closing again lets it go)
                return
            if self.take is not None:
                self.take.cancel()
                self.take = None
        if self.job.clips and self.job.state == "clips":
            self.job.name = imp.clean_name(self.name.text()) or self.job.name
            self.job.save()           # come back to it from its row
        super().closeEvent(e)
