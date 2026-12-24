"""Part of the download card (downloadbar.py `DownloadBar`): its look in the theme: the
style sheet, the card's and rows' gradients, and lining up its two lines of text."""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF
from PySide6.QtGui import QBrush, QColor, QFontMetricsF, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QFrame, QSizePolicy

from soundboard.ui.kit.appearance import theme
from soundboard.features.downloads.downloadmotion import moves
from soundboard.features.downloads.downloadparts import SOFT, glow

if TYPE_CHECKING:
    from typing import Any

    _Base = QFrame
else:
    _Base = object


class DownloadLook(_Base):
    if TYPE_CHECKING:   # what DownloadBar has that these use
        _drops: Any
        _fill_rows: Any
        _fold_icon: Any
        _icon: Any
        _row1: Any
        _source: Any
        _sync_head: Any
        _radius: Any
        _tint: Any
        _tint_end: Any
        _tint_from: Any
        _tinting: Any
        _update_thumb: Any
        bar: Any
        lbl_meta: Any
        lbl_title: Any
        pill: Any
        property: Any
        setProperty: Any
        setStyleSheet: Any
        src_icon: Any
        style: Any
        isVisible: Any
        rect: Any
        update: Any
        url: Any

    def retheme(self):
        T = theme.T
        k = glow()
        card_bg = theme.mix(T["card"], T["accent"], 0.12 * k)
        row_bg = theme.mix(card_bg, T["text"], 0.05)
        bad = theme.status("error")

        self.setStyleSheet(
            # words sit on the banner (the flat themes give every widget a background)
            "QFrame#downloadbar QLabel { background:transparent; }"
            # its own colours are painted (paint_ground): they and its corners change
            # smoothly as it folds and ends
            "QFrame#downloadbar { background:transparent; border:1px solid transparent; }"
            # how many failed: a soft tint, no outline
            f"QFrame#downloadbar QLabel#pill {{ background:{theme.mix(card_bg, bad, 0.16)}; "
            f"border:none; border-radius:6px; padding:2px 8px; }}"
            f"QWidget#downloadhead, QWidget#queuepanel, QWidget#queueholder, "
            f"QScrollArea#queuescroll {{ background:transparent; border:none; }}"
            f"QLabel#downloadhead {{ color:{T['text_hi']}; font-weight:600; }}"
            f"QLabel#kindtag {{ color:{T['live_text']}; font-size:8.5pt; font-weight:600; }}"
            f"QLabel#downloadtitle {{ color:{T['text_hi']}; font-weight:600; }}"
            f"QLabel#queuetitle {{ color:{T['text']}; }}"
            f"QLabel#queuetitle[waiting=\"true\"] {{ color:{T['muted']}; }}"
            f"QLabel#downloadmeta {{ color:{T['muted']}; font-size:8.5pt; }}"
            f"QLabel#downloadstatus {{ color:{T['text']}; font-size:8.5pt; font-weight:600; }}"
            f"QLabel#downloadstatus[tone=\"ok\"] {{ color:{theme.status('ok')}; }}"
            f"QLabel#downloadstatus[tone=\"error\"] {{ color:{bad}; }}"
            f"QPushButton#dlicon {{ background:transparent; border:none; border-radius:8px; "
            f"padding:0px; }}"
            f"QPushButton#dlicon:hover {{ background:{T['btn_hover']}; }}"
            f"QPushButton#dlicon:pressed {{ background:{T['btn_press']}; }}"
            f"QPushButton#retrybutton {{ background:{T['btn']}; border:none; border-radius:8px; "
            f"padding:3px 10px; min-height:16px; color:{T['text']}; font-size:8pt; "
            "font-weight:600; }"
            f"QPushButton#retrybutton:hover {{ background:{T['btn_hover']}; }}"
            f"QPushButton#retrybutton[main=\"true\"] {{ background:{theme.accent_fill()}; "
            f"{theme.accent_edge()} color:{T['on_accent']}; }}"
            f"QPushButton#retrybutton[main=\"true\"]:hover "
            f"{{ background:{theme.accent_fill(hover=True)}; }}"
            f"QFrame#queuerow {{ background:transparent; border:1px solid transparent; "
            f"border-radius:8px; }}"
            f"QFrame#queuerow[running=\"true\"] {{ background:{row_bg}; }}"
            # lights up under the mouse like the app's other cards (More tabs)
            f"QFrame#queuerow:hover {{ background:{theme.mix(row_bg, T['text'], 0.06)}; "
            f"border-color:{T['border_hi']}; }}"
            + self._row_gradient_css(row_bg)
        )
        self._tint_to(self._ground_of(self.property("ended") or ""), at_once=True)
        self.bar.update()
        self._fold_icon()
        self.pill.retheme()
        self._line_up()
        self._sync_head()
        if self.url:
            self._update_thumb()   # the plain icon is drawn in the theme's colour
            self.src_icon.setPixmap(self._icon(self._source[0]))
        self._fill_rows()

    def _ground_of(self, ended: str) -> tuple[str, ...]:
        """The card's colours, (top left, middle, bottom right, border, its top edge), as
        one of the theme's designed surfaces: the accent lit at the top left fading into
        the theme's second colour, a light rim on top. How it ended tints the lit corner:
        green when added, red when it failed. The outlined theme (High Contrast) stays
        flat."""
        T, mix = theme.T, theme.mix
        base = T["card"]
        a, a2 = T["accent"], T.get("accent2") or T["accent"]
        ok, bad = theme.status("ok"), theme.status("error")
        k = glow()   # soft unless the theme's cards share the accent's colour
        mid = mix(base, a, 0.12 * k)
        edge = mix(base, a, 0.38 * k)
        if not theme.polished():
            return mid, mid, mid, edge, edge
        end = mix(base, a2, 0.14 * k)
        rim = mix(mix(base, a, 0.45 * k), "#ffffff", 0.18 * k)
        # added / failed: a light green / red at half on every theme (they're never the
        # theme's colours); failed is red the whole way across, so it still reads as red
        # in red themes (Blood Moon), and the red words, pill and Retry say the rest
        if ended == "ok":
            edge = mix(base, ok, 0.45 * SOFT)
            return mix(base, ok, 0.22 * SOFT), mid, end, edge, edge
        if ended == "failed":
            edge = mix(base, bad, 0.65 * SOFT)
            return (mix(base, bad, 0.26 * SOFT), mix(base, bad, 0.14 * SOFT),
                    mix(base, bad, 0.08 * SOFT), edge, edge)
        return mix(base, a, 0.26 * k), mid, end, edge, rim

    def _tint_to(self, to: tuple[str, ...], at_once: bool = False):
        self._tinting.stop()
        self._tint_from, self._tint_end = self._tint or to, to
        if at_once or not moves() or not self.isVisible():
            self._tint = to
            self.update()
            return
        self._tinting.start()

    def _tint_step(self, k: float):
        self._tint = tuple(theme.mix(a, b, k)
                           for a, b in zip(self._tint_from, self._tint_end))
        self.update()

    def paint_ground(self, p: QPainter):
        """The card itself, under everything on it: `p` in the card's own pixels."""
        a, mid, end, edge, rim = self._tint
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        lit = QLinearGradient(0, 0, 1, 1)
        lit.setCoordinateMode(QLinearGradient.CoordinateMode.ObjectMode)
        for at, colour in ((0.0, a), (0.45, mid), (1.0, end)):
            lit.setColorAt(at, QColor(colour))
        line = QLinearGradient(0, 0, 0, 14)
        line.setColorAt(0.0, QColor(rim))
        line.setColorAt(1.0, QColor(edge))
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QBrush(line), 1))
        p.setBrush(QBrush(lit))
        p.drawRoundedRect(r, self._radius, self._radius)
        p.restore()

    def _row_gradient_css(self, row_bg: str) -> str:
        """The running row lit from the left in the accent; the others plain until the
        mouse is on them."""
        if not theme.polished():
            return ""
        T, mix = theme.T, theme.mix
        k = glow()
        hover = mix(row_bg, T["text"], 0.06)

        def lit(left, rest):
            return (f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {left}, "
                    f"stop:0.5 {rest}, stop:1 {rest})")
        return (f"QFrame#queuerow[running=\"true\"] {{ "
                f"background:{lit(mix(row_bg, T['accent'], 0.16 * k), row_bg)}; "
                f"border-color:{mix(row_bg, T['text'], 0.07)}; }}"
                f"QFrame#queuerow:hover {{ background:"
                f"{lit(mix(hover, T['accent'], 0.24 * k), hover)}; "
                f"border-color:{T['border_hi']}; }}")

    def _set_ended(self, how: str):
        """"ok", "failed" or "" (running): the card's colours turn to it."""
        if self.property("ended") == how:
            return
        self.setProperty("ended", how)
        self._tint_to(self._ground_of(how))

    def _line_up(self):
        """Line 1 on one line: the title and the uploader on the same baseline, the
        site's logo centred on the middle of the title's capitals. Worked out from the
        fonts the style sheet gave."""
        texts = (self.lbl_title, self.lbl_meta)
        for w in texts:
            w.ensurePolished()
        cap_mid = QFontMetricsF(self.lbl_title.font()).capHeight() / 2
        line_at = {}
        for w in texts:
            fm = QFontMetricsF(w.font())
            w.setFixedHeight(math.ceil(fm.height()))
            line_at[w] = (w.height() - fm.height()) / 2 + fm.ascent()
        line_at[self.src_icon] = self.src_icon.height() / 2 + cap_mid
        base = max(line_at.values())
        for w, drop in self._drops.items():
            drop.changeSize(0, round(base - line_at[w]), QSizePolicy.Policy.Minimum,
                            QSizePolicy.Policy.Fixed)
        self._row1.invalidate()
