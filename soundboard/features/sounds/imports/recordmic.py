"""The Sounds tab's *Record a sound* window: record your own voice with the mic
(raw, or through the voice changer while it's on), or a bit of whatever is playing
(a sound, a web search result, the radio), or both at once, cut the ends, listen, name it and add it
as a pad. The audio comes from Engine.start_mic_take / start_play_take via
recorder.MicTake (BothTake for both), spooled to disk as it's recorded. The window doesn't block the
board, so you can start the song you want a bit of while it records."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLayout,
                               QLineEdit, QPushButton, QRadioButton, QVBoxLayout, QWidget)

from soundboard.sounds import library
from engine.playback import mapped
from engine.playback.engine import SR
from soundboard.sounds.library import MAX_SECONDS
from engine.capture.recorder import BothTake, MicTake
from soundboard.ui.bun.alive import bunacts
from soundboard.ui.kit import busy, worker
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import MASCOT, ModalFrame
from soundboard.features.sounds.editor.trim import TrimPanel
from soundboard.ui.kit.widgets import Meter
from soundboard.core.diagnostics import errors
from soundboard.i18n import _
from soundboard.ui.kit.dialogs import modalframe

log = logging.getLogger(__name__)

PREVIEW = "recordmic:preview"   # ":preview": headphones only
PUMP_MS = 50                    # how often the take moves to disk and the time updates
NO_SOUND_S = 2.0                # recording this long with nothing from the mic: say so
WARN_LEFT_S = 60                # show the time left once it's this close to the cap
PEAKS = 400
WAIT_S = 60.0   # a take this long is read on a worker


def next_name(names) -> str:
    """"Recording N", one past the highest number already used (in English or the
    language showing: names made before a language change count too)."""
    mine = re.escape(_("Recording {n}")).replace(re.escape("{n}"), r"(\d+)")
    used = [int(m.group(1)) for n in names for pat in {r"Recording (\d+)", mine}
            if (m := re.fullmatch(pat, n.strip()))]
    return _("Recording {n}", n=max(used, default=0) + 1)


def _clock(s: float) -> str:
    m, sec = divmod(int(s), 60)
    return f"{m}:{sec:02d}"


def quiet_bounds(data: np.ndarray, peak: float | None = None) -> tuple[int, int]:
    """Where the dead air at both ends of a mic take stops: a mic's hiss sits well
    above the -54 dBFS the program clips use, so the line scales with the take. `peak`:
    its loudest sample, if that's known."""
    if not len(data):
        return 0, 0
    if peak is None:
        peak = float(np.max(np.abs(data)))
    a, b = library.silence_bounds(data, threshold=min(0.03, max(0.004, peak * 0.05)))
    return (a, b) if b > a else (0, len(data))


class RecordDialog(QDialog):
    """`voice_on()`: the voice changer is changing the mic right now. `names()`: the
    sounds' names (for "Recording N"). `save(data, name)` adds the pad and returns
    whether it could. `open_devices()` shows Setup. `playing_name()`: the
    name of what's playing now ("" for nothing), for a recording of it, and
    `playing_picture()` its pad's picture file ("" for none): a recording of a pad
    gets its picture, passed as save()'s third argument."""
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose work
    _take_read_done = Signal(object, object, object)
    last_source = "mic"   # what the window offers first: the last one used

    def __init__(self, engine, voice_on: Callable[[], bool], names: Callable[[], list],
                 save: Callable[..., bool | None], open_devices: Callable[[], None],
                 parent=None, playing_name: Callable[[], str] | None = None,
                 playing_picture: Callable[[], str] | None = None):
        super().__init__(parent)
        fit.watch(self)
        self.engine = engine
        self._voice_on, self._names, self._save, self._open_devices = \
            voice_on, names, save, open_devices
        self._playing_name = playing_name or (lambda: "")
        self._playing_picture = playing_picture or (lambda: "")
        self._taken_name = ""   # what was playing while it recorded
        self._taken_pic = ""    # ...and its pad's picture
        self.take: MicTake | BothTake | None = None
        self.data: np.ndarray | None = None   # the finished take, (n, 2) float32 at SR
        self._taken: MicTake | BothTake | None = None   # ...whose file a long one is read from
        self._reading: MicTake | BothTake | None = None   # a long one, while a worker reads it
        self.saved = 0                        # pads added from this window
        self.saving = False   # `save` has it on a worker (its answer: saved_later)
        self.setWindowTitle(_("Record a sound"))
        self.setObjectName("recorddialog")
        self.frame = ModalFrame(_("Record a sound"), _(
            "Record your voice, a bit of a sound, song or the radio while it plays, or both "
            "at once, and keep it as a sound."), mascot="bun", close=False)
        self.bun = bunacts.ActBunny(bunacts.MIC, prop="mic", height=MASCOT)   # Bun at the mic
        head, old = self.frame.layout(), self.frame.mascot   # (its picture in Bun's place)
        assert head is not None and old is not None
        head.replaceWidget(old, self.bun)
        old.hide()
        old.deleteLater()
        self.frame.mascot = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        # only _refit and fit make it taller. Qt's layout did, a bit more for each part
        # _show_state showed, leaving out what words that wrap need: Windows gave it another
        # height than asked, and Qt warned ("Unable to set geometry")
        root.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        root.addWidget(self.frame)
        lay = self.frame.body

        # no mic / the mic can't open: one line and the way to fix it
        self.problem = QWidget()
        self.problem.setObjectName("modalpoint")   # (see-through on the frame)
        pr = QHBoxLayout(self.problem)
        pr.setContentsMargins(0, 0, 0, 0)
        self.problem_text = QLabel()
        self.problem_text.setWordWrap(True)
        self.problem_text.setProperty("tone", "error")
        pr.addWidget(self.problem_text, 1)
        self.btn_devices = QPushButton(_("Setup"))
        self.btn_devices.setObjectName("small")
        self.btn_devices.setToolTip(_("Pick the mic to record with"))
        self.btn_devices.clicked.connect(self._to_devices)
        pr.addWidget(self.btn_devices)
        lay.addWidget(self.problem)

        self.source = QWidget()
        self.source.setObjectName("modalpoint")
        sr = QHBoxLayout(self.source)
        sr.setContentsMargins(0, 0, 0, 0)
        self.opt_raw = QRadioButton(_("My voice"))
        self.opt_raw.setToolTip(_("Your mic as it is. Nobody hears it while you record."))
        self.opt_fx = QRadioButton(_("My changed voice"))
        self.opt_fx.setToolTip(_("Your voice the way the voice changer makes it sound now"))
        self.opt_play = QRadioButton(_("What's playing"))
        self.opt_play.setToolTip(_("Your sounds, a web search result or the radio as you "
                                   "hear them (not your mic): press Record, then play it, "
                                   "or record something that's already playing"))
        self.opt_both = QRadioButton(_("Both"))
        self.opt_both.setToolTip(_("Your voice and what's playing together, as one sound. "
                                   "What's playing goes down while you talk, so your voice "
                                   "stays on top"))
        {"fx": self.opt_fx, "play": self.opt_play,
         "both": self.opt_both}.get(self.last_source, self.opt_raw).setChecked(True)
        group = QButtonGroup(self)
        for b in (self.opt_raw, self.opt_fx, self.opt_play, self.opt_both):
            group.addButton(b)
            sr.addWidget(b)
            b.toggled.connect(lambda _on: self._show_state())
        sr.setSpacing(6)
        for i, b in enumerate((self.opt_raw, self.opt_fx, self.opt_play, self.opt_both)):
            b.setObjectName("recordsource")
            sr.setStretch(i, 1)
        lay.addWidget(self.source)

        self.rec_row = QFrame()
        self.rec_row.setObjectName("recordstudio")
        row = QHBoxLayout(self.rec_row)
        row.setContentsMargins(20, 20, 20, 20)
        row.setSpacing(24)
        self.btn_rec = QPushButton(_("Record"))
        self.btn_rec.setObjectName("rec")
        self.btn_rec.setCheckable(True)
        self.btn_rec.setMinimumHeight(52)
        self.btn_rec.setMinimumWidth(132)
        icons.set_icon(self.btn_rec, "record", "danger_text", "#ffffff", size=16)
        self.btn_rec.clicked.connect(self._rec_clicked)
        row.addWidget(self.btn_rec)
        col = QVBoxLayout()
        col.setSpacing(10)
        clock_row = QHBoxLayout()
        self.time = QLabel("0:00")
        self.time.setObjectName("recordtime")
        clock_row.addWidget(self.time, 1)
        self.phase = QLabel()
        self.phase.setObjectName("recordphase")
        clock_row.addWidget(self.phase)
        col.addLayout(clock_row)
        self.meter = Meter()
        self.meter.setMinimumWidth(140)
        self.meter.setFixedHeight(6)
        col.addWidget(self.meter)
        row.addLayout(col, 1)
        lay.addWidget(self.rec_row)
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        # after Stop: the take, its ends, a listen and a name
        self.review = QFrame()
        self.review.setObjectName("recordreview")
        rv = QVBoxLayout(self.review)
        rv.setContentsMargins(16, 16, 16, 16)
        rv.setSpacing(12)
        self.trim_home = QVBoxLayout()
        self.trim_home.setContentsMargins(0, 0, 0, 0)
        rv.addLayout(self.trim_home)
        self.trim: TrimPanel | None = None
        nr = QHBoxLayout()
        self.btn_preview = QPushButton(_("Preview"))
        self.btn_preview.setToolTip(_("Listen to the part that's kept, in your headphones only"))
        icons.set_icon(self.btn_preview, "play", size=14)
        self.btn_preview.clicked.connect(self.preview)
        nr.addWidget(self.btn_preview)
        nr.addWidget(QLabel(_("Name")))
        self.name = QLineEdit()
        self.name.setMaxLength(40)
        nr.addWidget(self.name, 1)
        rv.addLayout(nr)
        lay.addWidget(self.review)

        self.btn_again = QPushButton(_("Record again"))
        icons.set_icon(self.btn_again, "record", size=14)
        self.btn_again.clicked.connect(self.record_again)
        self.frame.footer.insertWidget(0, self.btn_again)   # (left: the stretch is after it)
        self.btn_save = self.frame.add_button(_("Save"), primary=True)
        icons.set_icon(self.btn_save, "plus", "on_accent")
        self.btn_save.clicked.connect(self.save)
        close = self.frame.add_button(_("Close"))
        close.clicked.connect(self.reject)
        for b in (self.btn_devices, self.btn_rec, self.btn_preview, self.btn_again, close):
            b.setAutoDefault(False)
        self.btn_save.setDefault(True)   # Enter in the name box saves

        self._take_read_done.connect(self._take_read)
        self._timer = QTimer(self, interval=PUMP_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()   # the level bar moves before recording too
        self.setMinimumWidth(540)   # the trim row ("plays 0:05.6 of 0:06.2") fits
        self.status.setText(_("Up to {value} minutes.", value=MAX_SECONDS // 60))
        self._show_state()

    # ------------------------------------------------------------------ state
    def quick_start(self) -> bool:
        """The Voice tab's Record: your voice, changed while the voice changer is on,
        recording at once."""
        (self.opt_fx if self._voice_on() else self.opt_raw).setChecked(True)
        return self.start()

    def from_playing(self) -> bool:
        """Recording what's playing, not the mic."""
        return self.opt_play.isChecked()

    def from_both(self) -> bool:
        """Recording your voice and what's playing together."""
        return self.opt_both.isChecked()

    def mic_problem(self) -> str:
        """Why the mic (or, for what's playing, the sound) can't record, in one line
        ("" when it can)."""
        e = self.engine
        if (self.from_playing() or self.from_both()) and not e.active_outputs():
            return _("No audio device is open. Pick one in Setup → Speakers and headphones.")
        if self.from_playing():
            return ""
        if not e.names.get("mic"):
            return _("No mic is picked. Pick one in Setup → Your mic.")
        if e.mic_stream is None:
            err = e.errors_snapshot().get("mic")
            return _("Your mic can't open: {error}", error=err) if err else \
                _("Your mic can't open right now. Check it in Setup → Your mic.")
        return ""

    def _show_state(self):
        problem = "" if self.take is not None else self.mic_problem()
        self.problem_text.setText(problem)
        self.problem.setVisible(bool(problem))
        recording = self.take is not None
        have = self.data is not None
        self.source.setVisible(not have)
        self.source.setEnabled(not recording and self._reading is None)
        self.opt_fx.setVisible(self._voice_on())
        if not self._voice_on() and self.opt_fx.isChecked():
            self.opt_raw.setChecked(True)
        self.rec_row.setVisible(not have)
        self.btn_rec.setEnabled(self._reading is None and (recording or not problem))
        self.btn_rec.setChecked(recording)
        self.phase.setText(_("Recording…") if recording else
                           _("Loading…") if self._reading is not None else _("Ready"))
        self.phase.setProperty("recording", recording)
        self.phase.style().unpolish(self.phase)
        self.phase.style().polish(self.phase)
        self.btn_rec.setText(_("Stop") if recording else _("Record"))
        icons.set_icon(self.btn_rec, "stop" if recording else "record", "danger_text", "#ffffff",
                       size=16)
        self.review.setVisible(have)
        self.btn_again.setVisible(have)
        self.btn_save.setVisible(have)
        self._refit()

    def _refit(self):
        """As tall as the parts showing now need, in one go."""
        if not self.isVisible():
            return
        inner, root = self.frame.layout(), self.layout()
        if inner is not None and root is not None:
            inner.activate()   # (hiding a part tells only the frame: the window's layout
            root.invalidate()  # kept the height with that part in it)
        fit.fit(self)   # (taller, or scrolling in a short window)
        if self.property(fit.SCROLLS) or self.property(fit.INSIDE) is not None:
            return
        need = fit.needed_height(self, self.width())
        if need < self.height():
            fit.shrink(self, need)

    # ------------------------------------------------------------------ recording
    def _rec_clicked(self):
        if self.take is None:
            self.start()
        else:
            self.stop()

    def start(self) -> bool:
        if self.take is not None or self._reading is not None or self.mic_problem():
            self._show_state()
            return False
        self.engine.stop(PREVIEW)
        playing, both = self.from_playing(), self.from_both()
        processed = self.opt_fx.isChecked() and not self.opt_fx.isHidden()
        RecordDialog.last_source = ("play" if playing else "both" if both else
                                    "fx" if processed else "mic")
        # both: your voice as others hear it now (changed while the voice changer is on)
        self.take = (BothTake(self.engine, processed=self._voice_on()) if both else
                     MicTake(self.engine, processed=processed, playing=playing))
        self._quiet_s = 0.0
        self._taken_name = self._playing_name() if playing else ""
        self._taken_pic = self._playing_picture() if playing else ""
        self.bun.set_act(bunacts.RECORDING)
        self.status.setText(_("Recording what's playing… play a sound, a search result or "
                              "the radio now, then click Stop.") if playing else
                            _("Recording your voice and what's playing… talk, play a sound, "
                              "then click Stop.") if both else
                            _("Recording… click Stop when you're done."))
        self._show_state()
        return True

    def stop(self):
        take, self.take = self.take, None
        if take is None:
            return
        if take.seconds < WAIT_S:
            try:
                out = self._read(take)
            except Exception as e:  # noqa: BLE001 - see _unread
                self._unread(take, e)
            else:
                self._stopped(take, *out)
            return
        # A long one: reading, or mixing, two hours takes half a minute on a slow PC
        self._reading = take
        self.status.setText("")
        self._show_state()

        def work():
            try:
                return take, self._read(take), None
            finally:
                if self._reading is not take:   # closed meanwhile: nobody gets the answer
                    take.cancel()
        worker.start(work, self._take_read_done, "read-take", owner=self,
                     error=lambda e: (take, None, e))

    @staticmethod
    def _read(take) -> tuple[np.ndarray, np.ndarray, tuple[int, int]]:
        """(its audio, the picture of it, where its dead air stops)"""
        data = take.stop()
        long = mapped.is_stream(data)   # (its picture tells the rest: it's read just once)
        peaks = library.peaks(data, PEAKS)
        loud = float(peaks.max()) if long else None
        if (take.playing or take.both) and len(data) and not (loud if long else np.any(data)):
            data = data[:0]   # silence
        return data, peaks, quiet_bounds(data, loud)

    def _take_read(self, take, out, error: Exception | None):
        if self._reading is not take:   # closed meanwhile
            take.cancel()
            return
        self._reading = None
        if error is not None:
            self._unread(take, error)
        else:
            self._stopped(take, *out)

    def _unread(self, take, error: Exception):
        """No memory, or a full disk: the take is still all there, Stop can be clicked
        again."""
        self.take = take
        self._timer.stop()   # (a full one would ask again at every tick)
        self._show_state()
        self.status.setText(_("Recording… click Stop when you're done."))
        errors.warn(self, _("Couldn't save clip"), error)

    def _stopped(self, take, data: np.ndarray, peaks: np.ndarray, ends: tuple[int, int]):
        self._timer.start()
        self.bun.set_act(bunacts.MIC)
        self.bun.set_level(0.0)
        self._taken = take
        if not len(data):
            self.let_go()
            self.status.setText(_("Nothing was recorded: nothing played while it recorded.")
                                if take.playing else
                                _("Nothing was recorded: your mic sent no sound. Check it "
                                  "in Setup → Your mic."))
            self._show_state()
            return
        self.data = data
        length = len(data) / SR
        if self.trim is not None:
            self.trim.setParent(None)
            self.trim.deleteLater()
        self.trim = TrimPanel(peaks, length)
        self.trim_home.addWidget(self.trim)
        a, b = ends
        self.trim.set_values(a / SR, b / SR)
        if not self.name.text().strip() or self.saved:
            self.name.setText((self._taken_name or self._playing_name())[:40].strip()
                              if take.playing else "")
            if not self.name.text():
                self.name.setText(next_name(self._names()))
        self.status.setText(_("Drag the ends to cut it, then Save.") if not take.rate_changed
                            else _("The device changed mid-way, so the recording stopped "
                                   "there."))
        self._show_state()
        self.name.setFocus()
        self.name.selectAll()

    def _tick(self):
        take = self.take
        e = self.engine
        level = (e.level_play if self.from_playing() else
                 max(e.level_play, e.level_mic) if self.from_both() else e.level_mic)
        self.meter.set_level(level)
        if take is None:
            return
        self.bun.set_level(min(1.0, level * 1.6))   # he talks along: his mouth, mostly
        if take.playing and not self._taken_name:
            self._taken_name = self._playing_name()   # started after Record was pressed
            self._taken_pic = self._playing_picture()
        got = take.pump()
        s = take.seconds
        left = MAX_SECONDS - s
        self.time.setText(_clock(s) if left > WARN_LEFT_S else
                          _("{time}  ·  {left} left", time=_clock(s), left=_clock(left)))
        if take.full:
            self.stop()
            return
        self._quiet_s = 0.0 if got else self._quiet_s + PUMP_MS / 1000
        if self._quiet_s >= NO_SOUND_S:
            self.status.setText(_("Nothing is coming from the audio device. Check it in "
                                  "Setup → Speakers and headphones.") if take.playing else
                                _("Nothing is coming from your mic. Check it in Setup → "
                                  "Your mic."))

    # ------------------------------------------------------------------ the take
    def kept(self) -> np.ndarray:
        """The take between the trim handles."""
        if self.data is None:
            return np.zeros((0, 2), np.float32)
        s, e = self.trim.values() if self.trim is not None else (0.0, 0.0)
        a = int(round(s * SR))
        b = int(round(e * SR)) if e else len(self.data)
        return self.data[a:b]

    def preview(self):
        data = self.kept()
        if len(data):
            self.engine.play(PREVIEW, data, 1.0, mode="restart", preview=True)

    def record_again(self):
        self.engine.stop(PREVIEW)
        self.data = None
        self.let_go()
        if self.trim is not None:
            self.trim.setParent(None)
            self.trim.deleteLater()
            self.trim = None
        self.time.setText("0:00")
        self._show_state()
        self.start()

    def save(self) -> bool:
        data = self.kept()
        if self.saving or not len(data):
            return False
        name = self.name.text().strip() or next_name(self._names())
        self.engine.stop(PREVIEW)
        ok = (self._save(data, name, self._taken_pic) if self._taken_pic
              else self._save(data, name))
        if ok is None:   # a worker has it: the answer comes to saved_later
            self._set_saving(True)
            return True
        if not ok:
            return False
        self.saved += 1
        self.accept_take()
        return True

    def _set_saving(self, on: bool):
        self.saving = on
        for b in (self.btn_save, self.btn_again):
            busy.set_busy(b, on)
        self.status.setText(_("Saving the clip…") if on else
                            _("Drag the ends to cut it, then Save."))

    def saved_later(self, ok: bool):
        """What `save` handed to a worker is saved, or isn't: then the take is still here."""
        self._set_saving(False)
        if ok and self.data is not None:   # (closed meanwhile: nothing left to do)
            self.saved += 1
            self.accept_take()
        elif self.data is None:
            self.let_go()

    def let_go(self):
        """Done with the take: a long one's file goes."""
        take, self._taken = self._taken, None
        if take is not None:
            take.let_go()

    def accept_take(self):
        """Saved: done with this window."""
        self.data = None
        self.accept()

    def _unsaved(self) -> bool:
        return (self.take is not None or self._reading is not None
                or (self.data is not None and not self.saving))

    def _to_devices(self):
        self.discard()
        self._open_devices()
        self.done(QDialog.DialogCode.Rejected)

    def discard(self):
        """Stop and forget whatever is recorded (closing)."""
        self._timer.stop()
        self.engine.stop(PREVIEW)
        if self.take is not None:
            self.take.cancel()
            self.take = None
        self.data = self._reading = None   # (one being read: its worker throws it away)
        if not self.saving:   # (else once it's saved: saved_later)
            self.let_go()

    def reject(self):
        if self._unsaved():
            if self.take is not None and self.take.seconds < 0.5 and self.data is None:
                pass   # just started: nothing worth asking about
            elif not modalframe.confirm(self, _("Record a sound"),
                                        _("Throw this recording away?"), _("Throw away"),
                                        danger=True):
                return
        self.discard()
        super().reject()

    def done(self, r):
        if r == QDialog.DialogCode.Accepted:
            self.discard()
        super().done(r)

    def closeEvent(self, e):
        # the title bar's X goes through reject() (and its question) too
        e.ignore()
        self.reject()
