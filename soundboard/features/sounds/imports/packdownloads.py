"""The free sound packs being downloaded, for the whole app (downloads()): one goes on with
the packs page closed, and its sounds go on the board as they come or when it has landed."""
from __future__ import annotations

import html
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal
from PySide6.QtWidgets import QWidget

from soundboard.core.diagnostics import errors
from soundboard.core.upkeep import updates
from soundboard.core.reports import usage
from soundboard.features.sounds import tempdrop
from soundboard.online.youtube.ytsites import temp_folder
from soundboard.sounds.boards import packs
from soundboard.ui.kit import busy
from soundboard.i18n import _, ngettext
from shiboken6 import isValid as qt_valid

if TYPE_CHECKING:
    from soundboard.features.sounds.imports.packsdialog import PacksDialog

log = logging.getLogger(__name__)

# A links pack's sounds go on the board as they come, a few at a time: this long at
# least between two lots (each one syncs the board's pads)
CAME_GAP_MS = 1500
# puts some of a links pack's sounds on the board as they come (one zip each), then
# calls its third argument
AddSome = Callable[[packs.Pack, list[Path], Callable[[], None]], None]


def fail_words(p: packs.Pack, e: BaseException) -> list[str]:
    """Why pack `p` didn't come, for usage.failed: a pack of links or one file, a
    download's word for it (the error's type when none fits) and the number that came
    with it (`http-503`, `errno-11001`). The error it began with is asked first: the
    last one's words are ours, and say "couldn't reach" for a site that's down too."""
    chain = [e]
    while len(chain) < 6 and (nxt := chain[-1].__cause__ or chain[-1].__context__) is not None:
        chain.append(nxt)
    chain.reverse()
    why = next((w for w in map(errors.download_reason, chain) if w != "other"),
               usage.error_detail(chain[0])[0])
    number = [n for x in chain for n in usage.error_detail(x)[1:]
              if not n.startswith("ytdlp-")][:1]
    return ["links" if p.links else "file", why, *number]


class PackBoard(Protocol):
    """What the page and the downloads need from the window (ImportControl)."""

    def pack_on_board(self, p: packs.Pack) -> int: ...
    def pack_adding(self, p: packs.Pack) -> None: ...
    def pack_remove(self, p: packs.Pack) -> None: ...
    def pack_import(self, p: packs.Pack, path: Path, done: Callable[[], object]) -> None: ...


class Downloads(QObject):
    """The packs being downloaded, for the whole app (downloads()): a download keeps
    going when the page closes (back to the board, another tab, Settings), its sounds
    go on the board when it lands, and the page opened again shows it still going.
    A links pack's sounds go on the board as they come (`add_some`), not all at the
    end: the whole pack's import then only makes them its own."""
    _progress = Signal(str, int, int, bool)    # pack id, done, total, counting links
    # pack, path or None, error, skipped, of those only for now (or: none came, for now)
    _fetched = Signal(object, object, str, int, int)
    _came = Signal(object, object)             # pack, a zip of one of its sounds
    progressed = Signal(str)                   # pack id: its words changed
    ended = Signal(object, object)             # pack, path or None (added after this)
    added = Signal(object)                     # pack: its sounds were put on the board

    def __init__(self):
        super().__init__()
        # (the page shares these two: never replaced, only changed)
        self.words: dict[str, str] = {}   # pack id -> its Add button's words while downloading
        self.short: dict[str, str] = {}   # ...and a card's, shorter
        # pack id -> (put it on the board, ask again later, the window to say it on)
        self._jobs: dict[str, tuple] = {}
        # a pack's sounds (ImportControl: what's on the board, Remove, the import), or None
        self.board: PackBoard | None = None
        self.failed: set[str] = set()   # packs whose last try got nothing (Add: "Try again")
        # a links pack's sounds as they come: (put some on the board, where they wait)
        self._some: dict[str, tuple[AddSome, Path]] = {}
        self._waiting: dict[str, list[Path]] = {}   # pack id -> come, not on the board yet
        self._adding: set[str] = set()     # ...some going on the board now
        self._resting: set[str] = set()    # ...the CAME_GAP_MS after that
        self._landed: dict[str, tuple] = {}   # ...and the whole pack, once those are on
        self.page: PacksDialog | None = None   # the open page, while it's open
        self._progress.connect(self._on_progress)
        self._fetched.connect(self._on_fetched)
        self._came.connect(self._on_came)

    def start(self, p: packs.Pack, add: Callable[[Path], None],
              try_later: Callable[[packs.Pack], None] | None, window: QWidget | None,
              add_some: AddSome | None = None, quiet: bool = False) -> bool:
        """Get pack `p` onto the board. One at a time for a pack, from the press to the end
        of its import (`words` has it all that while): False when it's going already, so
        no second copy can start. `quiet`: it wasn't pressed (a try by itself), so a
        failure isn't said."""
        if p.id in self.words:
            return False
        self.failed.discard(p.id)
        self.words[p.id] = _("Downloading…")
        self._jobs[p.id] = (add, try_later, window, quiet)
        if not quiet:
            usage.used(f"pack-started-{usage.pack_tag(p.id)}")   # the pack's id only
        stop = QCoreApplication.closingDown   # only the app quitting stops it
        arrived: Callable[[int, Path], object] | None = None
        if add_some is not None and p.links:
            tmp = temp_folder(tempdrop.PACK_PREFIX)
            self._some[p.id] = (add_some, tmp)

            def came(i: int, audio: Path):
                z = tmp / f"{i}.zip"
                try:
                    packs.zip_one(p, i, audio, z)
                except OSError:   # (it comes with the whole pack then)
                    log.info("pack %s: couldn't keep link %d for now", p.id, i,
                             exc_info=True)
                    return
                busy.emit(self._came, p, z)
            arrived = came

        def failed(e: BaseException):
            if not stop():   # (the app closing isn't the pack failing)
                usage.failed("pack", *fail_words(p, e))

        def run():
            try:
                if p.links:
                    path, skipped, later = packs.download_links(
                        p, lambda done, total: busy.emit(self._progress, p.id, done, total,
                                                         True), stop, arrived=arrived)
                else:
                    path, skipped, later = packs.download(
                        p, lambda done, total: busy.emit(self._progress, p.id, done, total,
                                                         False), stop), 0, 0
                busy.emit(self._fetched, p, path, "", skipped, later)
            except packs.TryLater as e:
                failed(e)
                busy.emit(self._fetched, p, None, str(e), 0, len(p.links))
            except updates.UpdateError as e:
                failed(e)
                busy.emit(self._fetched, p, None, str(e), 0, 0)
            except Exception as e:  # noqa: BLE001 - never a crash
                failed(e)
                log.exception("pack %s download failed", p.id)
                busy.emit(self._fetched, p, None, errors.plain(e), 0, 0)
        threading.Thread(target=run, daemon=True, name="pack-download").start()
        return True

    def _on_progress(self, pack_id: str, done: int, total: int, links: bool):
        if pack_id not in self.words:
            return
        self.words[pack_id] = (
            _("{done} of {total}", done=done, total=total) if links and total else
            _("Downloading {pct}%", pct=done * 100 // total) if total else _("Downloading…"))
        self.short[pack_id] = (_("{done} of {total}", done=done, total=total)
                               if links and total else
                               _("{pct}%", pct=done * 100 // total) if total else "…")
        self.progressed.emit(pack_id)

    def _on_came(self, p: packs.Pack, z: Path):
        if p.id not in self._some:   # the whole pack landed first: it brings this one
            tempdrop.drop(z.parent)
            return
        self._waiting.setdefault(p.id, []).append(z)
        self._add_some(p)

    def _add_some(self, p: packs.Pack):
        """The sounds come so far onto the board, unless some are going on now or just
        went (then with the next lot)."""
        if p.id in self._adding or p.id in self._resting or p.id not in self._some:
            return
        zips = self._waiting.pop(p.id, [])
        if not zips:
            return
        self._adding.add(p.id)
        self._some[p.id][0](p, zips, lambda: self._some_added(p))

    def _some_added(self, p: packs.Pack):
        self._adding.discard(p.id)
        landed = self._landed.pop(p.id, None)
        if landed is not None:   # the whole pack, held back till these were on
            self._on_fetched(*landed)
            return
        self._resting.add(p.id)

        def rested():
            self._resting.discard(p.id)
            self._add_some(p)
        QTimer.singleShot(CAME_GAP_MS, self, rested)

    def _open_page(self) -> PacksDialog | None:
        page = self.page
        return page if page is not None and qt_valid(page) and not page._closed else None

    def _on_fetched(self, p: packs.Pack, path, err: str, skipped: int, later: int = 0):
        if p.id in self._adding:   # after the ones going on the board now
            self._landed[p.id] = (p, path, err, skipped, later)
            return
        some = self._some.pop(p.id, None)
        self._waiting.pop(p.id, None)
        if some is not None:   # the ones still waiting come with the whole pack
            tempdrop.drop(some[1])
        add, try_later, window, quiet = self._jobs.pop(p.id, (None, None, None, False))
        if later and try_later is not None:
            usage.used("pack-links-try-later")
            try_later(p)   # (even with the page closed meanwhile)
        if path is None:
            self.words.pop(p.id, None)
            self.short.pop(p.id, None)
            self.failed.add(p.id)
            self.ended.emit(p, None)
            page = self._open_page()
            # said on the page while it's open, else on the window
            where = page or (window if window is not None and qt_valid(window) else None)
            usage.used("pack-failed")   # (run() counted why)
            if where is not None and not quiet:
                busy.toast(page.preview or page if page else where, html.escape(_(
                    "Couldn't download {name}: {error}", name=p.name, error=err)), "error")
            return
        # still this pack's turn until its import has ended: pressed now, it'd go on twice
        self.words[p.id] = _("Adding…")
        self.short[p.id] = "…"
        self.progressed.emit(p.id)

        def imported():
            self._imported(p, path, window, 0 if quiet else skipped, 0 if quiet else later)
        if self.board is not None:
            self.board.pack_import(p, Path(path), imported)
            return
        if add is not None:
            add(Path(path))   # the board's own import reports it from here
        imported()

    def _imported(self, p: packs.Pack, path, window: QWidget | None, skipped: int, later: int):
        """Pack `p`'s import has ended: its buttons are free again."""
        self.words.pop(p.id, None)
        self.short.pop(p.id, None)
        self.ended.emit(p, path)
        self.added.emit(p)
        page = self._open_page()
        where = page or (window if window is not None and qt_valid(window) else None)
        if where is None:
            return
        if skipped - later:
            busy.toast(where, html.escape(ngettext(
                "{n} sound is gone from Myinstants, so it was skipped.",
                "{n} sounds are gone from Myinstants, so they were skipped.",
                skipped - later)), "warn")
        if later:
            busy.toast(where, html.escape(ngettext(
                "{n} sound couldn't be downloaded right now. It's tried again by itself "
                "in 2 hours.",
                "{n} sounds couldn't be downloaded right now. They're tried again by "
                "themselves in 2 hours.", later)), "warn")


_downloads: Downloads | None = None


def downloads() -> Downloads:
    """The app's one Downloads."""
    global _downloads
    if _downloads is None or not qt_valid(_downloads):
        _downloads = Downloads()
    return _downloads
