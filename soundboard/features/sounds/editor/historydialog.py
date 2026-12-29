"""Edit sound's History: every saved change to the sound (soundboard/sounds/storage/
edithistory.py), newest first, each with what it changed and a Restore button. `picked` says
which one to take the sound back to: Edit sound loads it as a draft (EditDialog.take_back),
so nothing is lost until it's saved. `describe` puts a change in words."""
from __future__ import annotations

import time

from PySide6.QtCore import QDateTime, QLocale, Qt, Signal
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from engine.dsp import soundfx, voicefx
from soundboard.core.userdata import trash
from soundboard.features.effects.fxcontrols import param_text
from soundboard.features.sounds.editor.effectspanel import BOOST, PITCH, SPEED
from soundboard.i18n import _
from soundboard.sounds.storage import edithistory
from soundboard.sounds.storage.edithistory import Version
from soundboard.ui.kit import worker
from soundboard.ui.kit.controls.hotkeypick import pretty_key
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.panels.panel import EmptyList
from soundboard.ui.kit.layout.steadyscroll import sided

PAGE = 50        # rows made at a time ("Show more" for the next ones)
LIST_H = 380     # the list's height, px


def _part(f: dict, i: int) -> tuple:
    return (f["parts"][i] if i < len(f["parts"]) else {},
            f["names"][i] if i < len(f["names"]) else "")


def _fx_words(a: dict, b: dict) -> list[str]:
    """What changed between two sounds' effects."""
    a, b = soundfx.clean(a), soundfx.clean(b)
    out = []
    for q in (SPEED, PITCH, BOOST):
        if abs(a[q.key] - b[q.key]) > 1e-3:
            out.append(f"{q.label} {param_text(q, a[q.key])} → {param_text(q, b[q.key])}")
    if a["tape"] != b["tape"]:
        out.append(_("Keep pitch when changing speed"))
    if (a["start"], a["end"]) != (b["start"], b["end"]) and not b["joined"]:
        out.append(_("Trim"))
    if (a["splices"], a["joined"], a["parts"], a["names"]) != (
            b["splices"], b["joined"], b["parts"], b["names"]):
        named = [n for n in b["names"] if n and n not in a["names"]]
        out.append(f"{_('Splices')}: {', '.join(named)}" if named else _("Splices"))
    if a["eq"] != b["eq"]:
        out.append(_("Equalizer"))
    if a["reverse"] != b["reverse"]:
        out.append(_("Play backwards"))
    if a["live"] != b["live"]:
        out.append(_("Live controls"))
    if a["voice"] != b["voice"]:
        out.append(_("Voice"))
    moved = [voicefx.shown(voicefx.REGISTRY[t].name)
             for t in voicefx.REGISTRY if a["effects"].get(t) != b["effects"].get(t)]
    if moved:
        out.append(f"{_('Effects')}: {', '.join(moved)}")
    return out


def describe(was: dict, now: dict) -> list[str]:
    """What changed from version `was` to `now` (edithistory states), a few words each."""
    out = []
    if was["name"] != now["name"]:
        out.append(f"{_('Name')} “{was['name']}” → “{now['name']}”")
    if was["volume"] != now["volume"]:
        out.append(f"{_('Volume')} {was['volume'] * 100:.0f}% → {now['volume'] * 100:.0f}%")
    if was["fx"] != now["fx"]:
        out += _fx_words(was["fx"], now["fx"])
    fades = False
    for key, name in (("fade_in", _("Fade in")), ("fade_out", _("Fade out")),
                      ("delay", _("Wait first")), ("cooldown", _("Cooldown"))):
        if was[key] != now[key]:
            fades = fades or key.startswith("fade")
            out.append(f"{name} {_seconds(was[key])} → {_seconds(now[key])}")
    if was["volume_line"] != now["volume_line"] and not fades:
        out.append(_("Volume line"))
    if was["hotkey"] != now["hotkey"]:
        key = pretty_key(now["hotkey"])
        out.append(f"{_('Hotkey')} {key or _('off')}")
    for key, name in (("color", _("Colour")), ("mode", _("On press")),
                      ("loop", _("Loop until stopped")), ("hold", _("Hold to play")),
                      ("only_them", _("Only others hear it"))):
        if was[key] != now[key]:
            out.append(name)
    return out


def _seconds(s: float) -> str:
    return _("{n} s", n=f"{s:.1f}")


def when_text(t: float) -> str:
    """The date and time, as this PC writes them."""
    return QLocale().toString(QDateTime.fromSecsSinceEpoch(int(t)),
                              QLocale.FormatType.ShortFormat)


class HistoryDialog(QDialog):
    """Made by EditDialog.show_history, which shows it once `ready` says its rows are in
    (so it opens at its right size)."""
    ready = Signal()
    picked = Signal(str, object)   # (when, in words; its edithistory state)
    _read = Signal(object)         # the versions, from the worker

    def __init__(self, meta, parent):
        super().__init__(parent)
        fit.watch(self)
        title = _("History")
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self.setMaximumWidth(620)
        self.meta = meta
        self.locked = parent.locked
        self.frame = ModalFrame(title, _("Every saved change to this sound. Kept only on "
                                         "this PC."), mascot="bun", close=False)
        self.versions: list[Version] = []
        self.usable: list[bool] = []
        self.rows: list[QWidget] = []
        self.empty = EmptyList(_("No changes yet. Each one you save shows up here."),
                               "history")
        self.empty.setObjectName("pointlist")
        self.empty.setFixedHeight(180)
        self.empty.hide()
        self.frame.body.addWidget(self.empty)
        page = QWidget()
        page.setObjectName("modalpoint")   # (see-through: the card's own surface)
        self.list = QVBoxLayout(page)
        self.list.setContentsMargins(sided(page, 0, 0, 8, 0))
        self.list.setSpacing(0)
        self.more = QPushButton(_("Show more"))
        self.more.setProperty("quiet", True)
        self.more.clicked.connect(self._add_rows)
        self.more.hide()
        self.list.addWidget(self.more, 0, Qt.AlignmentFlag.AlignHCenter)
        self.list.addStretch(1)
        self.area = QScrollArea()
        self.area.setObjectName("fitscroll")
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setWidget(page)
        self.area.setFixedHeight(LIST_H)
        self.frame.body.addWidget(self.area)
        self.note = QLabel()   # (level with the rows, not with the title)
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        self.frame.body.addWidget(self.note)
        self.note.setText(parent.locked_words() if self.locked else _(
            "The log holds up to 50 MB for all sounds together. The oldest changes go "
            "first."))
        self.btn_close = self.frame.add_button(_("Close"))
        self.btn_close.clicked.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.frame)
        self._read.connect(self._fill)
        worker.start(lambda sid=meta.id: (edithistory.read(sid),), self._read, "edit-history",
                     error=([],), owner=self)

    def _fill(self, versions: list[Version]):
        self.versions = versions
        self.usable = edithistory.usable(versions)
        self.empty.setVisible(not versions)
        self.area.setVisible(bool(versions))
        self._add_rows()
        lay = self.layout()
        if lay is not None:
            lay.activate()
        self.adjustSize()
        self.ready.emit()

    def _add_rows(self):
        """The next PAGE rows, newest first, above Show more."""
        n = len(self.versions)
        for i in range(n - 1 - len(self.rows), max(-1, n - 1 - len(self.rows) - PAGE), -1):
            w = self._row(i)
            self.list.insertWidget(len(self.rows), w)
            self.rows.append(w)
        self.more.setVisible(len(self.rows) < n)

    def _row(self, i: int) -> QWidget:
        v = self.versions[i]
        when = when_text(v.when)
        if v.first:
            what = _("Before the first change")
        elif i == 0:   # (what it changed went with the one before it: the 50 MB)
            what = _("Oldest change kept")
        else:
            # (nothing of its own changed: only a cut deleted for good logs that)
            what = ("  ·  ".join(describe(self.versions[i - 1].state, v.state))
                    or _("Delete from file"))
        w = QFrame()
        w.setObjectName("modalrow")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 8, 0, 8)
        h.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(2)
        head = QLabel(what)
        head.setObjectName("modalpointtitle")
        head.setTextFormat(Qt.TextFormat.PlainText)
        head.setWordWrap(True)
        words.addWidget(head)
        text = f"{when}  ·  {trash.ago(v.when, time.time())}"
        if not self.usable[i]:
            text += "\n" + _("Can't be restored: the sound's file was replaced after this.")
        at = QLabel(text)
        at.setObjectName("muted")
        at.setTextFormat(Qt.TextFormat.PlainText)
        at.setWordWrap(True)
        words.addWidget(at)
        h.addLayout(words, 1)
        if i == len(self.versions) - 1:
            now = QLabel(_("Now"))
            now.setObjectName("muted")
            h.addWidget(now, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            b = QPushButton(_("Restore"))
            b.setAccessibleName(f"{_('Restore')}: {when}")
            b.setEnabled(self.usable[i] and not self.locked)
            b.setAutoDefault(False)
            b.clicked.connect(lambda: self._restore(when, v.state))
            h.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        return w

    def _restore(self, when: str, state: dict):
        self.accept()
        self.picked.emit(when, state)
