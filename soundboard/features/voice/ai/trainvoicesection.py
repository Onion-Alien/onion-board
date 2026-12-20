"""The AI voices card's My trained voices section: train an AI voice of your own from your
clips (soundboard.speech.ai.voicetrainer, the voice-trainer add-on), then it's one of your
voices under Onion voices, live on the CPU.

What it shows, top to bottom (one at a time where they exclude each other):
- this PC can't train (no NVIDIA card, too old, too little memory): why, in one plain
  sentence, and *Train on Google Colab* (the community notebook, free GPUs);
- the add-on isn't here: what it does, its size, *Get the voice trainer* (and its
  install's progress, Robo-Bun style: a stage and a moving bar);
- it's here: *Train a voice* (the wizard, features/voice/ai/trainvoicewizard.py), a row for each
  voice being trained (how far it got, Open, Delete) and *Remove the voice trainer*.

`TrainControl` owns the training that's running, apart from any window, so closing the
wizard leaves it going; the app closing ends it (Resume carries on). One at a time.
"""
from __future__ import annotations

import html
import logging
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from soundboard.addons import traineraddon
from soundboard.addons import modules as mods
from soundboard.core.diagnostics import applog, errors
from soundboard.core.upkeep import updates
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.speech.ai import voicetrainer as vt
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import hint_label, icon_button
from soundboard.features.voice.ai.aivoicesections import (
    GetBox, SourceSection, addon_status, art_tile,
)

log = logging.getLogger(__name__)

CHECKING = object()     # the graphics card hasn't been asked yet


def install_step(line: str) -> str | None:
    """What the section says for a line of the add-on's install output (None: keep the
    stage that's up)."""
    s = line.strip()
    if s.startswith("> "):
        if " venv " in s + " ":
            return _("Getting Python ready…")
        if " pip " in s:
            return _("Installing PyTorch for your graphics card (about 3 GB, this takes a "
                     "while)…")
        if "--download" in s:
            return _("Downloading the trainer…")
        return _("Setting up…")
    if s.startswith("trainer download:"):
        digits = "".join(ch for ch in s.split(":", 1)[1] if ch.isdigit())
        if digits:
            return _("Downloading the trainer: {percent}%", percent=int(digits))
    return None


def status_text(job: vt.Job, running: bool) -> str:
    """One voice being trained, in a few words for its row."""
    if running and job.state == "training":
        return _("Training: {percent}%", percent=job.percent())
    if job.state == "exporting":
        return _("Making it into a voice…")
    if job.state == "stopped" and job.total:
        return _("Stopped at {percent}%", percent=job.percent())
    if job.state == "failed":
        return _("Training failed")
    if job.state == "trained":
        return _("Trained: making it into a voice failed")
    if job.state == "ready":
        return _("Ready to train")
    return _("Picking clips")


class TrainControl(QObject):
    """The training that's running (at most one): its train.py, its job, its events on
    the UI thread. The wizard and the section's rows only watch it."""
    changed = Signal()             # a job's state or progress changed
    voice_made = Signal(str)       # a trained voice is in your voices: its id
    failed = Signal(str)           # training or making the voice failed: why
    _event = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.module: mods.ModuleInfo | None = None
        self.gpu: vt.Gpu | None | object = CHECKING
        self.job: vt.Job | None = None     # the one running
        self.run: vt.Run | None = None
        self._last_save = 0
        self._last_err_kind = ""
        self._event.connect(self._on_event)

    def can_train(self) -> bool:
        m = self.module
        return (m is not None and m.installed and self.gpu is not CHECKING
                and not vt.gpu_problem(self.gpu))   # type: ignore[arg-type]

    def busy(self) -> bool:
        return self.run is not None and self.run.running

    def running(self, job: vt.Job) -> bool:
        return self.busy() and self.job is not None and self.job.id == job.id

    def train(self, job: vt.Job, resume: bool = False) -> bool:
        """Start (or Resume) training `job`. False when it can't now."""
        if self.busy() or self.module is None or not self.can_train():
            return False
        resume = resume and job.can_resume()
        gpu = self.gpu if isinstance(self.gpu, vt.Gpu) else None
        args = ["--train", str(job.data), str(job.out), "--steps", str(vt.STEPS),
                "--batch", str(vt.batch_for(gpu))] + (["--resume"] if resume else [])
        ok = self._start(job, "training", args)
        if ok:
            usage.used("voice-train-resumed" if resume else "voice-train-started")
        return ok

    def export(self, job: vt.Job) -> bool:
        if self.busy() or self.module is None or not job.can_resume():
            return False
        job.model, folder = vt.new_model()
        return self._start(job, "exporting",
                           ["--export", str(job.out), str(folder), "--clips", str(job.data)])

    def _start(self, job: vt.Job, state: str, args: list[str]) -> bool:
        assert self.module is not None
        self.job = job
        self._last_err_kind = ""
        job.state, job.error = state, ""
        if state == "training":
            job.started, job.started_step = 0.0, job.step
        job.save()
        log.info("voice trainer: %s %s (step %d, args %s)", state, job.id, job.step,
                 " ".join(a for a in args if a.startswith("--")))
        self.run = vt.Run(self.module, args, lambda ev: busy.emit(self._event, ev, owner=self))
        try:
            self.run.start()
        except OSError as e:
            log.warning("voice trainer: couldn't start %s: %s", job.id, e)
            self.run = None
            job.state, job.error = "failed", errors.plain(e)
            job.save()
            usage.used("voice-train-failed")
            usage.used("voice-train-failed-start")
            self.failed.emit(job.error)
            self.changed.emit()
            return False
        self.changed.emit()
        return True

    def stop(self):
        if self.run is not None:
            log.info("voice trainer: stopping")
            self.run.stop()

    def _on_event(self, ev: dict):
        job = self.job
        if job is None:
            return
        t = ev.get("type")
        if t == "progress":
            import time
            if not job.started:
                job.started, job.started_step = time.time(), int(ev.get("step", 0))
            job.step, job.total = int(ev.get("step", 0)), int(ev.get("total", 0))
            if time.monotonic() - self._last_save > 10:
                self._last_save = time.monotonic()
                job.save()
            self.changed.emit()
        elif t == "error":
            kind = str(ev.get("kind", ""))
            self._last_err_kind = kind
            log.warning("voice trainer: %s error %s: %s", job.id, kind,
                        str(ev.get("text", ""))[:300])
            job.error = self.error_words(kind, str(ev.get("text", "")))
        elif t == "exported":
            voice = vt.add_voice(job, job.model, int(ev.get("pitch_hz", 150) or 150))
            log.info("voice trainer: %s exported, voice %s", job.id,
                     voice["id"] if voice else "not kept (voices full)")
            if voice is None:
                job.error = _("Your voices are full: delete one, then press Make the voice "
                              "again.")
            else:
                job.voice_id = voice["id"]
        elif t == "ended":
            self._ended(job, int(ev.get("code", 1)), bool(ev.get("stopped")))

    @staticmethod
    def error_words(kind: str, text: str) -> str:
        if kind == "memory":
            return _("Your graphics card ran out of memory. Close games and other big "
                     "programs, then press Resume.")
        if kind == "gpu":
            return _("Training needs an NVIDIA graphics card.")
        if kind == "trainer":
            return _("The voice trainer isn't fully installed: press Repair.")
        if kind == "numbers":
            return _("Your graphics card's sums went wrong while training. Press Resume to "
                     "try again, or train it for free on Google Colab instead.")
        return text or _("Something went wrong.")

    def _ended(self, job: vt.Job, code: int, stopped: bool):
        self.run = None
        was = job.state
        if was == "training":
            if stopped:
                job.state = "stopped"
            elif code == 0:
                job.state = "trained"
            else:
                job.state = "failed"
        elif was == "exporting":
            job.state = "done" if code == 0 and job.voice_id else "trained"
        job.save()
        log.info("voice trainer: %s %s ended (exit code %s, stopped %s): now %s", was, job.id,
                 code, stopped, job.state)
        if job.state == "failed" or (was == "exporting" and job.state != "done"):
            usage.used("voice-train-failed")
            kind = "export" if was == "exporting" else (
                self._last_err_kind if self._last_err_kind in usage.VOICE_TRAIN_FAILS else "other")
            usage.used(f"voice-train-failed-{kind}")
            self.failed.emit(job.error or _("Something went wrong."))
        elif was == "training" and stopped:
            usage.used("voice-train-stopped")
        self.changed.emit()
        if job.state == "trained" and was == "training":
            self.export(job)                     # straight on: make it into a voice
        elif job.state == "done":
            usage.used("voice-train-made")
            job.tidy()
            self.voice_made.emit(job.voice_id)

    def shutdown(self):
        """The app is closing: training ends (Resume carries on next time)."""
        if self.job is not None and self.busy():
            self.job.state = "stopped"
            self.job.save()
        self.stop()


class TrainSection(SourceSection):
    """My trained voices on the AI voices card. `engine`: for recording clips (None:
    files only). `ai_ready()`: the AI voices add-on is there to run what it makes."""
    voice_made = Signal(str)
    modules_changed = Signal()
    _gpu_found = Signal(object)
    _install_line = Signal(str)
    _install_note = Signal(str)
    _install_done = Signal(bool, str)

    def __init__(self, engine=None, ai_ready=lambda: True):
        super().__init__(_("My trained voices"), "sliders",
                         _("Train an AI voice from 10 minutes of clips of one voice. Needs "
                           "an NVIDIA graphics card."))
        self.engine = engine
        self._ai_ready = ai_ready
        self.control = TrainControl(self)
        self.control.changed.connect(self._refresh)
        self.control.voice_made.connect(self._made)
        self.control.failed.connect(lambda why: busy.toast(
            self, html.escape(_("⚠ Training stopped: {error}", error=why).removeprefix("⚠ ")),
            "error"))
        self._installing = False
        self._update = False
        self._last_line = ""
        self.wizard = None
        self._gpu_found.connect(self._on_gpu)
        self._install_line.connect(self._on_install_line)
        self._install_note.connect(lambda t: self.lbl_install.setText(t))
        self._install_done.connect(self._on_install_done)

        # not set up (or this PC can't train): why, Get or the free way round it, and
        # the install as it goes, in the same box as every add-on's
        self.box = GetBox(art_tile("sliders"))
        self.lbl_state = self.box.words
        self.lbl_state.setTextFormat(Qt.TextFormat.PlainText)
        self.b_colab = self.box.add_button(QPushButton(_("Train on Google Colab")))
        icons.set_icon(self.b_colab, "link")
        self.b_colab.setToolTip(_("A free notebook that trains the same kind of voice on "
                                  "Google's graphics cards, in your browser"))
        self.b_colab.clicked.connect(lambda: busy.open_url(vt.COLAB, self.b_colab, self.window()))
        self.b_get = self.box.add_button(QPushButton(_("Get the voice trainer")))
        icons.set_icon(self.b_get, "download")
        self.b_get.setToolTip(_("An optional add-on: about 3 GB with PyTorch for your graphics "
                                "card, from this project's GitHub page and PyTorch's."))
        self.b_get.clicked.connect(lambda: self._get())
        self.lbl_install = self.box.note
        self.loading_bar = self.box.bar
        self.body.addWidget(self.box)

        # set up: what's still missing to use it, then Train a voice
        self.lbl_note = hint_label("")
        self.lbl_note.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_note.hide()
        self.body.addWidget(self.lbl_note)
        self.b_train = QPushButton(_("Train a voice"))
        icons.set_icon(self.b_train, "plus")
        self.b_train.clicked.connect(lambda: self.open_wizard(None))
        self.body.addWidget(self.b_train, 0, Qt.AlignmentFlag.AlignLeft)

        # the voices being trained, a row each
        self.jobs_box = QVBoxLayout()
        self.jobs_box.setContentsMargins(0, 0, 0, 0)
        self.jobs_box.setSpacing(8)
        self.body.addLayout(self.jobs_box)
        self._rows: list[QWidget] = []

        self.b_remove = self.add_action(
            "trash", _("Remove the voice trainer"), self._remove,
            _("Deletes the add-on and its 3 GB of PyTorch from this PC. Voices you trained "
              "stay."))
        self._refresh()
        threading.Thread(target=lambda: busy.emit(self._gpu_found, vt.nvidia(), owner=self),
                         name="voice-trainer-gpu", daemon=True).start()

    # ------------------------------------------------------------ state
    def set_modules(self, module_list: list[mods.ModuleInfo]):
        self.control.module = next((m for m in module_list
                                    if m.id == vt.MODULE_ID and not m.error), None)
        self._refresh()

    def _on_gpu(self, gpu):
        self.control.gpu = gpu
        self._refresh()

    def _refresh(self):
        c = self.control
        m = c.module
        checking = c.gpu is CHECKING
        problem = "" if checking else vt.gpu_problem(c.gpu)   # type: ignore[arg-type]
        ready = m is not None and m.installed and not m.broken
        if checking:
            text = _("Checking your graphics card…")
        elif problem:
            text = problem
        elif self._installing:
            text = ""
        elif m is None:
            text = _("Trains on your {card}, then the voice runs on your CPU like the others. "
                     "The trainer is an optional add-on: about 3 GB, downloaded only when you "
                     "press Get the voice trainer.", card=c.gpu.name)   # type: ignore[union-attr]
        elif not ready:
            text = (_("The voice trainer stopped working: the Python it was set up with is "
                      "gone from this PC. Press Repair to set it up again.") if m.broken else
                    _("The voice trainer needs its one-time install first (about 3 GB)."))
        elif not self._ai_ready():
            text = _("Get AI voices above too: they're what runs the voices you train.")
        else:
            text = ""
        set_up = ready and not problem and not checking and not self._installing
        self.box.setVisible(not set_up)
        self.lbl_state.setText("" if set_up else text)
        self.lbl_state.setVisible(bool(text) and not set_up)
        self.lbl_note.setText(text if set_up else "")
        self.lbl_note.setVisible(bool(text) and set_up)
        if checking:
            self.set_status()
        elif problem:
            self.set_status(_("Can't train here"), "muted")
        else:
            self.set_status(*addon_status(m, ready, self._installing))
        offline = net.offline()
        self.b_colab.setVisible(bool(problem))
        self.b_get.setVisible(not checking and not problem and not ready and not offline)
        self.b_get.setText(_("Get the voice trainer") if m is None else
                           _("Repair") if m.broken else _("Install the voice trainer"))
        self.b_get.setEnabled(not self._installing)
        # one voice trains at a time: while one does, its row is the way in
        self.b_train.setVisible(ready and not problem and not checking and not c.busy())
        self.b_remove.setVisible(m is not None and not self._installing
                                 and traineraddon.installed() is not None)
        self.b_remove.setEnabled(not c.busy())
        self._fill_jobs()

    def _fill_jobs(self):
        for r in self._rows:
            r.setParent(None)
            r.deleteLater()
        self._rows = []
        if self.control.module is None:
            return
        for job in vt.Job.all():
            if job.state == "done":
                continue
            if self.control.job is not None and self.control.job.id == job.id:
                job = self.control.job          # the live one: its progress
            row = self._job_row(job)
            self.jobs_box.addWidget(row)
            self._rows.append(row)

    def _job_row(self, job: vt.Job) -> QWidget:
        box = QFrame()
        box.setObjectName("voicebox")
        h = QHBoxLayout(box)
        h.setContentsMargins(12, 8, 8, 8)
        h.setSpacing(8)
        name = QLabel(job.name or _("My trained voice"))
        name.setTextFormat(Qt.TextFormat.PlainText)
        h.addWidget(name)
        state = hint_label(status_text(job, self.control.running(job)))
        state.setTextFormat(Qt.TextFormat.PlainText)
        if job.state == "failed":
            from soundboard.ui.kit.appearance import theme
            theme.set_tone(state, "error")
        h.addWidget(state, 1)
        b_open = QPushButton(_("Open"))
        b_open.setObjectName("small")
        b_open.clicked.connect(lambda: self.open_wizard(job))
        h.addWidget(b_open)
        b_del = icon_button("trash", _("Delete this training (its clips and progress)"),
                            size=16)
        b_del.setFixedSize(24, 24)
        b_del.setEnabled(not self.control.running(job))
        b_del.clicked.connect(lambda: self._delete(job))
        h.addWidget(b_del)
        return box

    # ------------------------------------------------------------ actions
    def open_wizard(self, job: vt.Job | None):
        from soundboard.features.voice.ai.trainvoicewizard import TrainVoiceDialog
        usage.used("voice-train-opened")
        if self.wizard is not None:
            try:
                self.wizard.close()
            except RuntimeError:
                pass
        self.wizard = TrainVoiceDialog(self.control, self.engine, job, self.window())
        self.wizard.show()
        self.wizard.raise_()

    def _delete(self, job: vt.Job):
        from soundboard.ui.kit.dialogs import modalframe
        if self.control.running(job):
            return
        if not modalframe.confirm(self.window(), _("Delete this training?"),
                                  _("Its cleaned clips and its training so far are deleted "
                                    "for good. Your own audio files aren't touched."),
                                  _("Delete for good"), danger=True):
            return
        log.info("voice trainer: deleting training %s", job.id)
        job.remove()
        self._refresh()

    def _made(self, vid: str):
        self._refresh()
        self.voice_made.emit(vid)
        busy.toast(self, html.escape(_("Your trained voice is ready: it's under Import a "
                                       "model. Click it to talk in it.")), "ok")

    # ------------------------------------------------------------ get / remove
    def auto_update(self, offer) -> bool:
        """A newer voice trainer is out and updates install themselves (the start's
        update check: soundboard.addons.autoupdate): it goes in as Get would, keeping
        its Python environment. Not while a voice trains or it's busy (False: the next
        start has another go)."""
        m = self.control.module
        if m is None or not m.installed or self._installing or self.control.busy():
            return False
        self._get(offer)
        return True

    def _get(self, offer=None):
        """Get (or repair) the add-on; with `offer`, swap that newer release in first."""
        if self._installing:
            return
        m = self.control.module
        self._update = offer is not None
        self._installing = True
        log.info("voice trainer: %s", f"updating to {offer.version}" if offer is not None
                 else "downloading" if m is None else f"repairing {m.version}")
        self._last_line = ""
        busy.set_busy(self.b_get, True)
        self.box.start(_("asking GitHub for the add-on…"))
        self._refresh()

        def progress(done: int, total: int):
            if total:
                busy.emit(self._install_note, _("downloading: {percent}% of {size} MB",
                                                percent=done * 100 // total,
                                                size=f"{total / 1e6:.0f}"), owner=self)

        def work():
            try:
                new = offer if offer is not None or m is not None else traineraddon.latest()
                if new is not None:
                    info = traineraddon.install(traineraddon.fetch(new, progress))
                elif m is not None:
                    info = m
                else:
                    raise mods.ModuleError(_("there's no voice trainer to download yet"))
                busy.emit(self._install_note, _("setting up its Python environment…"),
                          owner=self)
                ok = mods.install(info, lambda line: busy.emit(self._install_line, line,
                                                               owner=self),
                                  on_note=lambda t: busy.emit(self._install_note, t, owner=self))
                busy.emit(self._install_done, ok, "", owner=self)
            except Exception as e:  # noqa: BLE001 - the button must come back
                if not isinstance(e, (mods.ModuleError, OSError, updates.UpdateError)):
                    applog.report(where="voice trainer download")
                from soundboard.addons import aiaddon
                busy.emit(self._install_done, False, aiaddon.friendly(e), owner=self)

        threading.Thread(target=work, name="voice-trainer-get", daemon=True).start()

    def _on_install_line(self, t: str):
        self._last_line = t
        step = install_step(t)
        if step:
            self.lbl_install.setText(step)

    def _on_install_done(self, ok: bool, err: str):
        self._installing = False
        busy.set_busy(self.b_get, False)
        self.box.stop()
        self.modules_changed.emit()
        self._refresh()
        if ok and self._update:
            log.info("the voice trainer updated itself")   # nothing new to press
        elif ok:
            log.info("voice trainer: installed")
            busy.toast(self, html.escape(_("The voice trainer is installed. Press Train a "
                                           "voice to start.")), "ok")
        else:
            log.warning("voice trainer: install failed: %s", err or self._last_line[-160:])
            busy.toast(self, html.escape(_(
                "⚠ Install failed: {error}. Press it again to retry.",
                error=errors.inside(err or self._last_line[-160:])).removeprefix("⚠ ")), "error")

    def _remove(self):
        m = self.control.module
        if m is None or self.control.busy() or self._installing:
            return

        log.info("voice trainer: removing the add-on")

        def done():
            self.modules_changed.emit()
            busy.toast(self, html.escape(_("The voice trainer is removed.")), "ok")

        self.removing(lambda: traineraddon.remove(m), done, self._refresh)

    def shutdown(self):
        self.control.shutdown()
