"""The "Your library is full" pop-up: a sound just added took the library past its space
limit (sounds.space, Settings > Storage).

The sound is already saved and on the board when this shows: a limit never drops a
sound. The pop-up offers what fits it in, each one only when it can help:

- **Save it as a small MP3**: re-saved at the Small quality (sounds.shrink), the old
  file to the Recycle Bin.
- **Link to the file instead** (files added from the PC only): the sound plays the
  file on the PC, and the library's copy goes.
- **Raise the limit** to the smallest step it fits in (or remove it).

Closing it (✕, Esc) keeps the sound as it is. After the small MP3 the limit is checked
again: still over, the pop-up comes back with what's left.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QLabel, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)
from shiboken6 import isValid

from soundboard.i18n import _, ngettext
from soundboard.sounds import space
from soundboard.sounds.config import SoundMeta
from soundboard.ui.kit import modalframe
from soundboard.ui.settings.storage import limit_words, size_words

log = logging.getLogger(__name__)

# a sound is offered the small MP3 only when that saves at least this much of it
SMALL_SAVES = 0.2
# the choices; SMALL is also the quality the small MP3 is saved at (quality.MP3_QUALITIES)
SMALL, LINK, RAISE = "small", "link", "raise"


def small_estimate(m: SoundMeta) -> int:
    """About how many bytes `m` takes as a Small MP3."""
    from soundboard.online import quality
    return int(m.duration * quality.MP3_QUALITIES[SMALL][2] * 1000 / 8)


def small_saves(metas: list[SoundMeta]) -> int:
    """About how many bytes saving `metas` as Small MP3s frees (only the ones it
    clearly shrinks count)."""
    total = 0
    for m in metas:
        size = space.owned_size(m.file)
        after = small_estimate(m)
        if size and after < size * (1 - SMALL_SAVES):
            total += size - after
    return total


def linkable(metas: list[SoundMeta], sources: dict[str, str]) -> list[SoundMeta]:
    """The ones copied from a file on the PC that's still there."""
    return [m for m in metas if m.id in sources and Path(sources[m.id]).is_file()
            and space.owned_size(m.file)]


def after_add(mw, metas: list[SoundMeta], sources: dict[str, str] | None = None) -> None:
    """New sounds are on the board: if the library is over its limit now and they take
    room in it, ask what to do (`sources`: sound id -> the PC file it was copied from)."""
    cfg = mw.cfg
    if not space.cap_bytes(cfg):
        return
    new = [m for m in metas if space.owned_size(m.file)]
    if not new or not space.over(cfg):
        return
    old = getattr(mw, "_library_full", None)
    if old is not None and isValid(old) and old.isVisible():
        old.add(new, sources or {})   # a second add while it's open: one pop-up
        return
    log.info("library over its %d GB limit after %d new sound(s): asking how to fit them",
             cfg.library_cap_gb, len(new))
    dlg = LibraryFullDialog(mw, new, sources or {})
    mw._library_full = dlg
    dlg.open()


class LibraryFullDialog(modalframe.ModalDialog):
    """Asks how to fit `metas` (just added) in the library's limit. `picked(key)` once a
    choice is made (SMALL, LINK or RAISE)."""

    picked = Signal(str)

    def __init__(self, mw, metas: list[SoundMeta], sources: dict[str, str],
                 skip: frozenset = frozenset()):
        super().__init__(mw, _("Your library is full"), mascot="bun:boombox")
        self.mw = mw
        self.metas = list(metas)
        self.sources = dict(sources)
        self.skip = skip   # choices already tried (the small MP3 didn't fit it)
        self.choice = ""
        self.text = self.frame.add_text("")
        self.rows = QWidget()
        # the words under each choice use the pop-up's width, not their button's
        self.rows.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.rows.setObjectName("modalrow")
        self.rows_v = QVBoxLayout(self.rows)
        self.rows_v.setContentsMargins(0, 0, 0, 0)
        self.rows_v.setSpacing(12)
        self.frame.add_widget(self.rows)
        self.bar = QProgressBar()
        self.bar.setObjectName("updatebar")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.bar.hide()
        self.frame.add_widget(self.bar)
        self.buttons: dict[str, QPushButton] = {}
        self.cancel_btn: QPushButton | None = None
        self._run = None   # a ShrinkRun while the small MP3s are saved
        self.finished.connect(self._closed)
        self._fill()

    # ------------------------------------------------------------------ contents
    def add(self, metas: list[SoundMeta], sources: dict[str, str]) -> None:
        """More sounds came in while it's open: they're asked about too."""
        if self._run is not None:
            return   # (busy saving: the limit is checked again when that's done)
        known = {m.id for m in self.metas}
        self.metas += [m for m in metas if m.id not in known]
        self.sources.update(sources)
        self._fill()

    def _fill(self) -> None:
        cfg = self.mw.cfg
        now = space.used()
        n = len(self.metas)
        took = sum(space.owned_size(m.file) for m in self.metas)
        limit = limit_words(cfg.library_cap_gb)
        if n == 1:
            text = _("“{name}” takes {size}, so your sounds now take {used}: more than your "
                     "{limit} limit. It's on your board already. How should it fit?",
                     name=self.metas[0].name, size=size_words(took),
                     used=size_words(now), limit=limit)
        else:
            text = ngettext("This {n} new sound takes {size}, so your sounds now take "
                            "{used}: more than your {limit} limit. It's on your board "
                            "already. How should it fit?",
                            "These {n} new sounds take {size}, so your sounds now take "
                            "{used}: more than your {limit} limit. They're on your board "
                            "already. How should they fit?", n,
                            size=size_words(took), used=size_words(now), limit=limit)
        self.text.setText(text)
        while self.rows_v.count():
            item = self.rows_v.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        self.buttons = {}
        saves = small_saves(self.metas) if SMALL not in self.skip else 0
        if saves:
            self._choice(SMALL, ngettext("Save it as a small MP3", "Save them as small MP3s", n),
                         _("Frees about {size}. Your friends in voice chat won't hear a "
                           "difference.", size=size_words(saves)))
        links = linkable(self.metas, self.sources)
        if links:
            self._choice(LINK, ngettext("Link to the file instead",
                                        "Link to the files instead", len(links)),
                         ngettext("Takes no room here. It stops working if the file on your "
                                  "PC is moved or deleted.",
                                  "Takes no room here. They stop working if the files on "
                                  "your PC are moved or deleted.", len(links)))
        gb = space.step_that_fits(now)
        self._choice(RAISE, _("Raise the limit to {limit}", limit=limit_words(gb)) if gb
                     else _("Remove the limit"),
                     _("Keeps it as it is. Change the limit any time in Settings > Storage."))
        first = next(iter(self.buttons.values()))
        first.setObjectName("primary")
        first.setDefault(True)
        self.focus_first(first)

    def _choice(self, key: str, verb: str, words: str) -> None:
        box = QWidget()
        box.setObjectName("modalrow")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        b = QPushButton(verb)
        b.clicked.connect(lambda: self._pick(key))
        v.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)   # at its own width
        hint = QLabel(words)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hint.setMinimumWidth(1)
        v.addWidget(hint)
        self.rows_v.addWidget(box)
        self.buttons[key] = b

    # ------------------------------------------------------------------ choices
    def _pick(self, key: str) -> None:
        log.info("library full: %s picked for %d sound(s)", key, len(self.metas))
        self.choice = key
        self.picked.emit(key)
        if key == RAISE:
            self._raise()
        elif key == LINK:
            self._link()
        else:
            self._small()

    def _raise(self) -> None:
        gb = space.step_that_fits(space.used())
        log.info("library full: space limit raised to %s", f"{gb} GB" if gb else "none")
        self.mw.set_option("library_cap_gb", gb)
        self.mw.toast(_("Space limit raised to {limit}.", limit=limit_words(gb)) if gb
                      else _("The space limit is off."), "ok")
        _refresh_storage(self.mw)
        self.accept()

    def _link(self) -> None:
        from soundboard.sounds import stream
        mw, moved = self.mw, 0
        for m in linkable(self.metas, self.sources):
            copy, src = Path(m.file), self.sources[m.id]
            # a long sound plays from its file (sounds.stream): that file is the copy, held
            # open till the stream lets go of it, so it's let go of now and the sound read
            # in again from the file on the PC
            mw.engine.stop(m.id)
            old = mw.audio.pop(m.id, None)
            mw.engine.forget(m.id)
            if stream.is_stream(old):
                old.close()
            del old
            m.file = str(Path(src).absolute())
            moved += 1
            _drop_copy(copy)
        mw._save_now()
        log.info("library full: %d sound(s) now linked to their file on the PC", moved)
        if moved:
            mw.soundctl._load_all()   # (from the file on the PC now)
        self.mw.toast(ngettext("Linked to {n} file on your PC: it takes no room here.",
                               "Linked to {n} files on your PC: they take no room here.",
                               moved), "ok")
        _refresh_storage(self.mw)
        self.accept()

    def _small(self) -> None:
        """Save them as small MP3s (sounds.shrink at SMALL), with a bar and Cancel."""
        from soundboard.ui.sounds.shrinkrun import ShrinkRun
        for b in self.buttons.values():
            b.setEnabled(False)
        self.text.setText(ngettext("Saving it as a small MP3…", "Saving them as small MP3s…",
                                   len(self.metas)))
        self.rows.hide()
        self.bar.setValue(0)
        self.bar.show()
        self.cancel_btn = self.frame.add_button(_("Cancel"))
        self.cancel_btn.clicked.connect(lambda: self._run is not None and self._run.cancel())
        self._run = ShrinkRun(self.mw, self.metas, quality=SMALL, parent=self)
        self._run.progress.connect(lambda f: self.bar.setValue(round(f * 1000)))
        self._run.done.connect(self._small_done)
        self._run.start()

    def _small_done(self, outcome) -> None:
        self._run = None
        if outcome.cancelled:
            self.mw.toast(_("Stopped. Your sounds are as they were."), "ok")
        elif outcome.shrunk:
            self.mw.toast(_("Saved as a small MP3: {size} smaller.",
                            size=size_words(outcome.saved)), "ok")
        else:
            self.mw.toast(_("Couldn't make it smaller. It's on your board as it was."), "warn")
        _refresh_storage(self.mw)
        metas, sources = self.metas, self.sources
        self.accept()
        if not outcome.cancelled and space.over(self.mw.cfg):
            still = [m for m in metas if space.owned_size(m.file)]
            if still:   # what's left: link it, or raise the limit
                dlg = LibraryFullDialog(self.mw, still, sources, skip=frozenset({SMALL}))
                self.mw._library_full = dlg
                QTimer.singleShot(0, dlg.open)

    def reject(self) -> None:
        if self._run is not None:   # Esc / ✕ while saving: stop it first
            self._run.cancel()
            return
        super().reject()

    def _closed(self, _r) -> None:
        if getattr(self.mw, "_library_full", None) is self:
            self.mw._library_full = None


def _drop_copy(p: Path, tries: int = 3) -> None:
    """The library's copy of a sound that's linked now: deleted (the file on the PC is
    the same sound). Still open (it was just playing): tried again in a moment."""
    from soundboard.sounds import files
    try:
        files.discard(p)
    except OSError:
        if tries > 1:
            QTimer.singleShot(2000, lambda: _drop_copy(p, tries - 1))
        else:
            log.warning("couldn't delete the library's copy %s", p)


def _refresh_storage(mw) -> None:
    """Settings > Storage, if it's built, shows the new state."""
    dlg = getattr(getattr(mw, "setctl", None), "_settings_dlg", None)
    page = getattr(dlg, "storage", None) if dlg is not None and isValid(dlg) else None
    if page is not None:
        page.refresh()
