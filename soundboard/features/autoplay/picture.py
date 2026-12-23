"""An autoplay's own picture: the tile at the left of its card. A click offers a picture
file, one from a link, or its usual icon back. Kept as a square PNG in the app's folder."""
from __future__ import annotations

import logging
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel
from shiboken6 import isValid as qt_valid

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.sounds import library
from soundboard.sounds.boards import thumbs
from soundboard.features.autoplay.model import clean_pic
from soundboard.ui.kit import busy, toast
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.widgets import DropdownMenu
from soundboard.ui.kit.visuals import art

log = logging.getLogger(__name__)
FOLDER = "autoplay-pictures"
SIZE = 40
RADIUS = 12   # (the tile's own corners: themesheet.py's packart)


def path(pic: str) -> Path:
    return library.APP_DIR / FOLDER / f"{pic}.png"


def drop(pic: str):
    """Delete a picture nothing uses any more."""
    if clean_pic(pic):
        try:
            path(pic).unlink(missing_ok=True)
        except OSError:
            log.warning("couldn't delete an autoplay's picture", exc_info=True)


class PictureTile(QLabel):
    """An autoplay's icon, or its own picture; a click (or Enter) changes it."""
    picked = Signal(str)                  # the new picture's id ("": the icon again)
    fetched = Signal(int, str, str)       # (a worker's answer: which ask, id, what went wrong)

    def __init__(self, icon: str, pic: str = ""):
        super().__init__()
        self.icon, self.pic = icon, pic
        self._gen, self._hot = 0, False
        self._drawn: tuple = ()   # (its pixel size, the picture at that size)
        self.setObjectName("packart")
        self.setFixedSize(SIZE, SIZE)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip(_("Change picture"))
        self.setAccessibleName(_("Change picture"))
        self.fetched.connect(self._fetched)
        self.show_pic(pic)

    def show_pic(self, pic: str):
        self.pic, self._drawn = pic, ()
        self._look()

    def _lit(self) -> bool:
        return self._hot or self.hasFocus()

    def _look(self):
        """Its icon when it has no picture (or its file is gone); the picture sign while
        it's pointed at: it can be changed."""
        if self._pixmap() is None:
            icons.set_label_icon(self, "image" if self._lit() else self.icon, "accent_text",
                                 size=22)
        else:
            icons.clear_label_icon(self)
        self.update()

    def _pixmap(self) -> QPixmap | None:
        dpr = self.devicePixelRatioF()
        px = round(SIZE * dpr)
        if not self._drawn or self._drawn[0] != px:
            pm = art.file_pixmap(path(self.pic), px) if self.pic else None
            if pm is not None:
                pm.setDevicePixelRatio(dpr)
            self._drawn = (px, pm)
        return self._drawn[1]

    def paintEvent(self, e):
        super().paintEvent(e)
        pm = self._pixmap()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), RADIUS, RADIUS)
        if pm is not None:
            p.save()
            p.setClipPath(shape)
            p.drawPixmap(self.rect(), pm)
            p.restore()
        if pm is not None and self._lit():   # shaded, with the picture sign
            p.fillPath(shape, QColor(0, 0, 0, 170))
            dpr = self.devicePixelRatioF()
            sign = icons.pixmap("image", round(20 * dpr), "#ffffff")
            sign.setDevicePixelRatio(dpr)
            p.drawPixmap((SIZE - 20) // 2, (SIZE - 20) // 2, sign)
        if self.hasFocus():
            p.setPen(QColor(theme.T["accent"]))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), RADIUS, RADIUS)

    def enterEvent(self, e):
        super().enterEvent(e)
        self._hot = True
        self._look()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._hot = False
        self._look()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self._look()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._look()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()
            self.open_menu()
        else:
            super().mousePressEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.open_menu()
        else:
            super().keyPressEvent(e)

    # ---- changing it
    def open_menu(self):
        self.menu().popup(self.mapToGlobal(self.rect().bottomLeft()))

    def menu(self) -> DropdownMenu:
        m = DropdownMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        todo = [("folder", _("From a file…"), self.from_file)]
        if not net.offline():   # no dead entry
            todo.append(("browser", _("From a link…"), self.from_link))
        if self.pic:
            todo.append(("trash", _("Remove picture"), self.remove))
        for icon, text, fn in todo:
            act = m.addAction(text)
            icons.set_icon(act, icon)
            # once the menu is done, not inside its click: two of these open a dialog.
            # Dropped if the tile goes away first
            act.triggered.connect(lambda checked=False, fn=fn: QTimer.singleShot(0, self, fn))
        return m

    def remove(self):
        self._gen += 1   # a link still loading no longer counts
        self.setToolTip(_("Change picture"))
        self.picked.emit("")

    def from_file(self):
        f, __ = QFileDialog.getOpenFileName(
            self.window(), _("Pick a picture"), str(Path.home()),
            _("Pictures ({patterns})",
              patterns=" ".join(f"*{x}" for x in sorted(thumbs.IMAGE_EXTS))))
        if f and qt_valid(self):
            self._get(lambda: thumbs.read(f),
                      _("{name} isn't a picture this app can read.", name=Path(f).name))

    def from_link(self):
        copied = QApplication.clipboard().text().strip()
        copied = copied if "://" in copied and len(copied) < 2000 and \
            not any(c.isspace() for c in copied) else ""
        url = modalframe.ask_text(
            self.window(), _("Picture from a link"),
            _("The picture's address (right-click it → Copy image address),\nor a link "
              "to a YouTube video or a web page:").replace("\n", " "),   # (it wraps itself)
            copied, verb=_("Use it"))
        if url and qt_valid(self):
            self._get(lambda: thumbs.fetch(url, "an autoplay's picture",
                                           "Autoplay > Change picture > From a link"),
                      _("There's no picture at that link."))

    def _get(self, read, bad: str):
        """Reads, shrinks and keeps it off the UI thread: a big photo or a slow site
        mustn't hold the window."""
        self._gen += 1
        gen = self._gen
        self.setToolTip(_("Getting the picture…"))

        def work():
            pic, err = uuid.uuid4().hex[:12], ""   # (a new file each time)
            try:
                img = read()
                if img.isNull():
                    err = bad
                elif not art.write_square(img, path(pic)):
                    err = _("Couldn't save that picture.")
            except (thumbs.LinkError, net.FeatureOff) as e:
                log.info("an autoplay's picture wasn't fetched: %s", type(e).__name__)
                err = str(e)
            except Exception as e:  # noqa: BLE001 - never leave it saying "Getting…"
                log.exception("autoplay picture")
                err = errors.plain(e)
            busy.emit(self.fetched, gen, pic, err)
        threading.Thread(target=work, daemon=True, name="autoplay-picture").start()

    def _fetched(self, gen: int, pic: str, err: str):
        if gen != self._gen:   # another was picked meanwhile
            drop(pic)
            return
        self.setToolTip(_("Change picture"))
        usage.used("autoplay-picture-failed" if err else "autoplay-picture")
        if err:
            busy.toast(self.window(), toast.titled(_("Couldn't use that picture"), err), "warn")
        else:
            self.picked.emit(pic)
