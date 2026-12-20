"""Optional pictures: the voice changer's voices.

They're PNGs in assets/art (bundled as art/ in the installed build), named by key:
`voice-chipmunk.png`, `voice-custom.png`... (assets/art/README.md lists them all).
A missing picture is fine: the tile shows a painted "?" and the tab its painted
icon, so the app never depends on them.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import threading
import weakref
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QIcon, QImage, QLinearGradient, QPainter, QPainterPath,
                           QPixmap)
from shiboken6 import isValid as qt_valid

from soundboard.core.assets import asset_root
from soundboard.ui.kit.visuals import icons

log = logging.getLogger(__name__)

ART_DIR = asset_root() / "art"
ROUND = 0.24      # corner radius, as a fraction of the side

_images: dict[str, QImage | None] = {}
_icons: dict[str, QIcon] = {}
_files: dict[str, tuple[int, QImage | None]] = {}   # path: (its mtime, the picture)
_listed: tuple[Path, frozenset[str]] | None = None   # ART_DIR and its pictures' keys

# Picture tiles (PresetTile) read their PNG off the UI thread so a slow or waking disk
# (or a cold read after release()) never stalls paintEvent. A read takes 2 ms or so, so
# the tile waits READ_WAIT_S for it and draws the picture at once; past that it paints its
# stand-in and repaints once the picture arrives. While one is late the next ones aren't
# waited for at all. Off in tests that grab synchronously.
LOAD_ASYNC = True
READ_WAIT_S = 0.05
_waiting: dict[str, list[weakref.ref]] = {}   # key -> widgets to repaint when it's in
_jobs: queue.Queue[_Job] = queue.Queue()
_relay: _Relay | None = None
_gen = 0


class _Job:
    """One picture to read: the worker fills in `img`, then sets `done`."""

    def __init__(self, gen: int, key: str, path: str):
        self.gen, self.key, self.path = gen, key, path
        self.img = QImage()
        self.done = threading.Event()


class _Relay(QObject):
    """Takes a picture the worker read over to the UI thread (lives there)."""
    loaded = Signal(int, str, QImage)

    def __init__(self):
        super().__init__()
        self.loaded.connect(self._loaded)

    def _loaded(self, gen: int, key: str, img: QImage):
        if gen != _gen or key not in _waiting:      # released or reloaded while being read
            return
        pic = None if img.isNull() else img
        _images[key] = pic
        refs = _waiting.pop(key)
        if pic is None:
            return
        for ref in refs:
            if (w := ref()) is not None and qt_valid(w):
                w.update()


def _read_loop(relay: _Relay):
    while True:
        job = _jobs.get()
        try:
            job.img = QImage(job.path)
        except Exception:   # noqa: BLE001 - a bad file must not stop the reader
            log.debug("couldn't read picture %s", job.path, exc_info=True)
        job.done.set()
        try:
            relay.loaded.emit(job.gen, job.key, job.img)
        except RuntimeError:   # the app is closing
            return


def _ask(key: str, waiter) -> _Job | None:
    """Have the worker read `key`; `waiter` (a widget, or None) is repainted then. The
    job, or None when it's being read already."""
    global _relay
    job = None
    refs = _waiting.get(key)
    if refs is None:
        refs = _waiting[key] = []
        if _relay is None:
            _relay = _Relay()
            threading.Thread(target=_read_loop, args=(_relay,), name="art-pictures",
                             daemon=True).start()
        job = _Job(_gen, key, str(ART_DIR / f"{key}.png"))
        _jobs.put(job)
    if waiter is not None and not any(r() is waiter for r in refs):
        refs.append(weakref.ref(waiter))
    return job


def loading(key: str) -> bool:
    """Is `key` being read right now (image() answered None for now)?"""
    return key in _waiting


def image(key: str, waiter=None) -> QImage | None:
    """The picture for `key` (cached; UI thread only). None if it's missing, or while
    it's still being read (then `waiter`, a widget, is repainted once it's in)."""
    if not key:
        return None
    if not LOAD_ASYNC:
        return _image(key)
    if key in _images:
        return _images[key]
    late = bool(_waiting)   # an earlier one isn't in yet: the disk is slow right now
    job = _ask(key, waiter)
    if job is None or late or not job.done.wait(READ_WAIT_S):
        return None
    _waiting.pop(key, None)   # here already: no repaint needed (_loaded skips it)
    _images[key] = None if job.img.isNull() else job.img
    return _images[key]


def slug(text: str) -> str:
    """"Stadium announcer" -> "stadium-announcer"."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def voice_key(preset: str) -> str:
    return "voice-" + slug(preset)


def _image(key: str) -> QImage | None:
    if key not in _images:
        img = QImage(str(ART_DIR / f"{key}.png")) if key else QImage()
        _images[key] = None if img.isNull() else img
    return _images[key]


def _keys() -> frozenset[str]:
    """The keys of ART_DIR's pictures, from one look at the folder."""
    global _listed
    if _listed is None or _listed[0] != ART_DIR:
        try:
            names = frozenset(n[:-4].lower() for n in os.listdir(ART_DIR)
                              if n.lower().endswith(".png"))
        except OSError:
            names = frozenset()
        _listed = (ART_DIR, names)
    return _listed[1]


def exists(key: str) -> bool:
    """There's a picture for `key`. From the folder's list, not by reading it: the
    Voice tab asks for ~130 of them while the window is built, and a picture is read
    only once it's drawn (one that can't be read draws as nothing)."""
    if key in _images:
        return _images[key] is not None
    return bool(key) and key.lower() in _keys()


def pixmap(key: str, size: int) -> QPixmap | None:
    """The picture as a `size` px rounded square (centre-cropped), or None."""
    img = _image(key)
    return None if img is None else rounded(img, size)


def _file_image(path: Path) -> QImage | None:
    """A picture file of the user's (read again once it changes), or None."""
    try:
        when = path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _files.get(str(path))
    if hit is None or hit[0] != when:
        img = QImage(str(path))
        hit = _files[str(path)] = (when, None if img.isNull() else img)
    return hit[1]


def file_icon(path: Path) -> QIcon | None:
    """A picture file as a rounded-square icon, like the art's, or None."""
    if _file_image(path) is None:
        return None
    return icons.sharp_icon(lambda px, _mode, _state: file_pixmap(path, px) or QPixmap(),
                            uniform=True)


def file_pixmap(path: Path, size: int) -> QPixmap | None:
    img = _file_image(path)
    return None if img is None else rounded(img, size)


def rounded(img: QImage, size: int) -> QPixmap:
    """`img` centre-cropped to a square, as a `size` px rounded square."""
    side = min(img.width(), img.height())
    sq = img.copy((img.width() - side) // 2, (img.height() - side) // 2, side, side)
    sq = sq.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                   Qt.TransformationMode.SmoothTransformation)
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, size, size), size * ROUND, size * ROUND)
    p.setClipPath(clip)
    p.drawImage(0, 0, sq)
    p.end()
    return pm


def icon(key: str) -> QIcon | None:
    """The picture as an icon (every state looks the same), or None."""
    if not exists(key):
        return None
    if key not in _icons:   # drawn at the exact size shown (sharp on scaled screens)
        _icons[key] = icons.sharp_icon(lambda px, _mode, _state: pixmap(key, px) or _blank(px),
                                       uniform=True)
    return _icons[key]


def _blank(size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    return pm


def _dice(size: int) -> QPixmap:
    """The "Random voice" tile's picture, painted: a white die on a purple-to-pink
    rounded square, so it sits with the voices' pictures without being a file."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 24
    bg = QLinearGradient(0, 0, size, size)
    bg.setColorAt(0, QColor("#7c4dff"))
    bg.setColorAt(1, QColor("#ff4f9a"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * ROUND, size * ROUND)
    p.translate(size / 2, size / 2)
    p.rotate(-12)
    die = QRectF(-7.5 * s, -7.5 * s, 15 * s, 15 * s)
    p.setBrush(QColor(0, 0, 0, 60))   # a soft shadow under the die
    p.drawRoundedRect(die.translated(0.8 * s, 1.4 * s), 3.2 * s, 3.2 * s)
    face = QLinearGradient(die.topLeft(), die.bottomRight())
    face.setColorAt(0, QColor("#ffffff"))
    face.setColorAt(1, QColor("#e4dcff"))
    p.setBrush(face)
    p.drawRoundedRect(die, 3.2 * s, 3.2 * s)
    p.setBrush(QColor("#3b2a7a"))
    r = 1.45 * s
    for x, y in ((-3.6, -3.6), (3.6, -3.6), (0, 0), (-3.6, 3.6), (3.6, 3.6)):
        p.drawEllipse(QPointF(x * s, y * s), r, r)
    p.end()
    return pm


def random_icon() -> QIcon:
    """The "Random voice" tile's icon: assets/art/voice-random.png if there is one,
    else the painted die."""
    pic = icon("voice-random")
    if pic is not None:
        return pic
    if "dice" not in _icons:
        _icons["dice"] = icons.sharp_icon(lambda px, _mode, _state: _dice(px), uniform=True)
    return _icons["dice"]


def _mystery(size: int) -> QPixmap:
    """The picture of a voice that has none yet: a white question mark on a slate
    rounded square, painted like the Random voice die."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    bg = QLinearGradient(0, 0, size, size)
    bg.setColorAt(0, QColor("#5b6478"))
    bg.setColorAt(1, QColor("#343a4a"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * ROUND, size * ROUND)
    f = QFont()
    f.setBold(True)
    f.setPixelSize(max(6, int(size * 0.62)))
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "?")
    p.end()
    return pm


def mystery_icon() -> QIcon:
    """For a voice tile without a picture of its own (yet)."""
    if "mystery" not in _icons:
        _icons["mystery"] = icons.sharp_icon(lambda px, _mode, _state: _mystery(px), uniform=True)
    return _icons["mystery"]


def first(*keys: str) -> str:
    """The first of `keys` that has a picture ("" if none do)."""
    return next((k for k in keys if k and exists(k)), "")


def release():
    """Let the pictures read so far go (Release RAM, the idle release): each is read
    again from its file when next drawn. Tiles keep the icons they have, at the sizes
    they drew; the full-size picture behind them is the big part."""
    global _gen
    _gen += 1
    _waiting.clear()
    _images.clear()
    _icons.clear()
    _files.clear()


def reload():
    """Forget what was loaded (pictures added or changed while running, tests)."""
    global _listed, _gen
    _gen += 1
    _waiting.clear()
    _images.clear()
    _icons.clear()
    _listed = None


SAVED = 256                # the picture as kept (cards show it at most 128 px)


def write_square(img: QImage | None, path: Path) -> bool:
    """Keep `img` at `path` as a square PNG (centre-cropped), or remove it (None)."""
    try:
        if img is None:
            path.unlink(missing_ok=True)
            return True
        side = min(img.width(), img.height())
        sq = img.copy((img.width() - side) // 2, (img.height() - side) // 2, side, side)
        sq = sq.scaled(SAVED, SAVED, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not sq.save(str(path)):           # a PNG: from the name
            raise OSError(f"couldn't write {path}")
        return True
    except OSError:
        log.warning("couldn't save the picture", exc_info=True)
        return False
