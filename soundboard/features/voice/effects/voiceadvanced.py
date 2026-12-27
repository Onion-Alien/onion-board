"""Edit voice's editing area, for Simple and Advanced alike: the effect library (search,
a group and a tile to add each effect), the effects in this voice (in the order they
run) and the picked one's settings. It edits the panel's effect rows, so undo, saving
and the old cards all see the same settings."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QIcon
from PySide6.QtWidgets import (QAbstractItemView, QBoxLayout, QCheckBox, QComboBox,
                               QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QScrollArea, QSizePolicy, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QVBoxLayout, QWidget)

from soundboard import i18n
from engine.dsp import voicefx
from soundboard.core.reports import usage
from engine.dsp.voicefx import layers as fxlayers
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.choicetile import FoldPill
from soundboard.ui.kit.panels.panel import Flow, card, hint_label, light_reset, section_label
from soundboard.ui.kit.controls.seek import EDIT_SLIDER_MAX_W, capped
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.effects.effectrow import (ADDON_GROUP, CALLERS, FX_ICONS, GROUPS, HERO,
                                                    EffectRow)
from soundboard.features.effects.fxcontrols import ParamSlider, Switch
from soundboard.features.voice.effects.voicedials import VoiceDial, VoiceDials


INDENT = Qt.ItemDataRole.UserRole + 1   # px a row is set in (a layer's effects)
FINISHING = ("voice_eq", "voice_output")   # Advanced's finishing touches
SIMPLE_PARAMS = 2     # the settings Simple shows before "More settings"
TILE_GAP = 8
LIBRARY_ROWS = 3.5    # tile rows the library shows before it scrolls (the half says so)
SIDE_BY_SIDE = 720    # editor width (px) from which the list sits beside the settings


class _EffectDelegate(QStyledItemDelegate):
    """Rows grow for wrapped names and larger interface fonts."""

    def __init__(self, view: QListWidget):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        view = self.view
        width = max(1, view.viewport().width() - 2 * view.spacing())
        # 8 px inset, 16 px icon, 8 px gap, 8 px inset, and any indent
        text_width = max(1, width - 40 - int(index.data(INDENT) or 0))
        bounds = QFontMetrics(option.font).boundingRect(
            QRect(0, 0, text_width, 10000), Qt.TextFlag.TextWordWrap,
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""))
        return QSize(width, max(36, bounds.height() + 8))

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, icon = opt.text, QIcon(opt.icon)
        opt.text, opt.icon = "", QIcon()
        self.view.style().drawControl(QStyle.ControlElement.CE_ItemViewItem,
                                      opt, painter, self.view)
        rtl = opt.direction == Qt.LayoutDirection.RightToLeft
        indent = int(index.data(INDENT) or 0)
        bounds = opt.rect.adjusted(8 + (0 if rtl else indent), 0, -8 - (indent if rtl else 0), 0)
        words = bounds.adjusted(0 if rtl else 24, 0, -24 if rtl else 0, 0)
        metrics = QFontMetrics(opt.font)
        flags = Qt.TextFlag.TextWordWrap | (Qt.AlignmentFlag.AlignRight if rtl
                                            else Qt.AlignmentFlag.AlignLeft)
        height = metrics.boundingRect(words, flags, text).height()
        words.setTop(opt.rect.top() + max(4, (opt.rect.height() - height) // 2))
        icon_y = round(words.top() + metrics.ascent() - metrics.capHeight() / 2 - 8)
        icon_x = bounds.right() - 15 if rtl else bounds.left()
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(QColor(theme.T["text_hi" if selected else "muted"]))
        painter.drawText(words, flags | Qt.AlignmentFlag.AlignTop, text)
        icon.paint(painter, QRect(icon_x, icon_y, 16, 16),
                   mode=QIcon.Mode.Selected if selected else QIcon.Mode.Normal)
        painter.restore()


class _EffectList(QListWidget):
    """Shared list geometry: 4 px between rows and an 8 px scrollbar gutter."""

    def __init__(self):
        super().__init__()
        self.setObjectName("settingscategories")
        self.setMinimumWidth(130)
        self.setWordWrap(True)
        self.setSpacing(2)   # each row reserves 2 px on both sides
        self.setIconSize(QSize(16, 16))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._space_scrollbar()
        self.setItemDelegate(_EffectDelegate(self))

    def _space_scrollbar(self):
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self.setViewportMargins(8 if rtl else 0, 0, 0 if rtl else 8, 0)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._space_scrollbar()


class _Tile(QPushButton):
    """One effect in the library: its name, and a plus that says a click adds it."""

    def __init__(self, etype: str, name: str, description: str, parent: QWidget):
        super().__init__(parent)   # (owned from the start: a closed library never places it)
        self.etype = etype
        self.setObjectName("fxtile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(_("Add {effect}", effect=name))
        self.setToolTip(description)
        self._h = h = QHBoxLayout(self)
        h.setContentsMargins(12, 6, 10, 6)
        h.setSpacing(8)
        self.name = QLabel(name)
        self.name.setWordWrap(True)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        h.addWidget(self.name, 1)
        self.plus = QLabel()
        self.plus.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        icons.set_label_icon(self.plus, "plus", "accent_hi", size=14)
        h.addWidget(self.plus, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        s = self._h.sizeHint()
        return QSize(s.width(), max(36, s.height()))

    def minimumSizeHint(self):
        return QSize(0, 36)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return max(36, self._h.heightForWidth(width))


class VoiceAdvanced(QWidget):
    """The editing area. Simple (`simple`) shows a few settings an effect and keeps the
    order out of the way; Advanced numbers the effects in the order they run (drag them,
    or Move up / Move down) and shows every setting with a box for the exact number.

    The list holds your own effects, then each voice mixed in on top as a layer with its
    own effects. A layer's effects live in the panel's `_mix` (voicefx.layers), not in
    rows, so the same effect can be in your voice and in a layer."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.simple = True
        self.selected = ""          # your own effect that's selected ("": none)
        self.layer: int | None = None   # the layer that's selected (None: your own)
        self.layer_fx = ""          # ...and its effect ("": the layer itself)
        self.add_to: int | None = None   # the library adds to: a layer, or None: your voice
        self.locked: set[str] = set()
        self.rotaries: dict[str, VoiceDial] = {}   # Advanced's dial beside each slider
        self.controls = {}
        self.more_open = False      # Simple's "More settings" (kept while you switch effects)
        self._syncing = False
        self._built_for = None
        self._borrowed: EffectRow | None = None   # a row whose own settings are shown here
        self._filtered_for: tuple | None = None   # what the library was made for
        self.tiles: list[_Tile] = []
        self._cols = 0
        self.settings_remove = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        # Voice → AI: what the AI says it made (show_ai_note), until Edit voice closes
        self.ai_card, ai_box = card(_("What the AI made"), icon="speech")
        self.ai_note = hint_label("")
        self.ai_note.setTextFormat(Qt.TextFormat.PlainText)
        self.ai_note.setWordWrap(True)
        ai_box.addWidget(self.ai_note)
        self.ai_card.hide()
        root.addWidget(self.ai_card)
        # everything below scrolls as one page: a short or narrow window never squeezes
        # the settings down to a sliver
        self.page_scroll = QScrollArea()
        self.page_scroll.setWidgetResizable(True)
        self.page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.page_scroll.verticalScrollBar().rangeChanged.connect(self._space_page_scrollbar)
        page = QWidget()
        outer, root = root, QVBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.page_scroll.setWidget(page)
        outer.addWidget(self.page_scroll, 1)
        self.base_box = QVBoxLayout()   # an AI voice's own pitch (set_base)
        self.base_box.setContentsMargins(0, 0, 0, 0)
        root.addLayout(self.base_box)

        self.dials = VoiceDials(panel)
        root.addWidget(self.dials)

        # ---- "Your effects · 3 in this voice", and the library's button
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(section_label(_("Your effects")))
        self.count = hint_label("")
        self.count.setWordWrap(True)   # (wraps before the row gets wider than a narrow window)
        self.count.setMinimumWidth(0)
        head.addWidget(self.count, 1)
        self.btn_library = QPushButton()
        self.btn_library.setCheckable(True)
        self.btn_library.setChecked(True)
        self.btn_library.toggled.connect(self._library_toggled)
        head.addWidget(self.btn_library)
        root.addLayout(head)

        # Simple's dial page: a chip an effect; Back leaves an effect's settings for it
        self.collapse = QPushButton(_("Back"))
        self.collapse.clicked.connect(self.overview)
        head.insertWidget(2, self.collapse)
        self.summary = QWidget()
        self.chips = Flow(self.summary, gap=8)
        self._chips: dict[tuple, QPushButton] = {}
        root.addWidget(self.summary)

        # ---- the library: search, a group, then a tile an effect (a click adds it)
        self.library, lib = card(_("Effect library"))
        self.library_count = hint_label("")
        heading = self.library.heading_row
        assert heading is not None   # (card() with a title always has one)
        heading.addStretch(1)
        heading.addWidget(self.library_count)
        find = QHBoxLayout()
        find.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search effects"))
        self.search.setAccessibleName(_("Search effects"))
        self.search.setClearButtonEnabled(True)
        find.addWidget(self.search, 3)
        self.category = QComboBox()
        self.category.setAccessibleName(_("Effect group"))
        self.category.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        no_wheel(self.category)
        find.addWidget(self.category, 2)
        lib.addLayout(find)
        self.destination = QWidget()
        destination_row = QHBoxLayout(self.destination)
        destination_row.setContentsMargins(0, 0, 0, 0)
        destination_row.setSpacing(8)
        destination_row.addWidget(hint_label(_("Add to")))
        self.target = QComboBox()
        self.target.setAccessibleName(_("Add to"))
        self.target.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        no_wheel(self.target)
        self.target.currentIndexChanged.connect(self._choose_target)
        destination_row.addWidget(self.target, 1)
        lib.addWidget(self.destination)
        self.tiles_scroll = QScrollArea()
        self.tiles_scroll.setWidgetResizable(True)
        self.tiles_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tiles_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tiles_page = QWidget()
        self.grid = QGridLayout(self.tiles_page)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(TILE_GAP)
        self.tiles_scroll.setWidget(self.tiles_page)
        self.tiles_scroll.viewport().installEventFilter(self)
        self.tiles_scroll.verticalScrollBar().rangeChanged.connect(self._space_tiles_scrollbar)
        lib.addWidget(self.tiles_scroll)
        # nothing found: say so, and a way back to the whole library
        self.no_match = QWidget()
        nm = QHBoxLayout(self.no_match)
        nm.setContentsMargins(0, 4, 0, 4)
        nm.setSpacing(8)
        self.no_match_text = hint_label(_("No effects match your search."))
        self.no_match_text.setWordWrap(True)
        nm.addWidget(self.no_match_text, 1)
        self.btn_clear = QPushButton(_("Clear"))
        self.btn_clear.setProperty("quiet", True)
        self.btn_clear.clicked.connect(self.clear_filters)
        nm.addWidget(self.btn_clear)
        self.no_match.hide()
        lib.addWidget(self.no_match)
        root.addWidget(self.library)
        self.search.textChanged.connect(self._filter)
        self.category.currentIndexChanged.connect(self._filter)

        # ---- the effects in this voice beside (or, narrow, above) the picked one's settings
        self.main = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.main.setSpacing(10)
        self.list_card, list_box = card(_("In this voice"))
        list_box.setSpacing(8)
        self.active = _EffectList()
        self.active.setAccessibleName(_("In this voice"))
        # Advanced: drag your effects (and the voices mixed in) into the order they run in
        self.active.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.active.model().rowsMoved.connect(self._dropped)
        self.active.currentItemChanged.connect(self._pick)
        self.active.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.active.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        list_box.addWidget(self.active)
        self.empty = hint_label(_("Add an effect to start building your voice."))
        self.empty.setWordWrap(True)
        list_box.addWidget(self.empty)
        self.order_hint = hint_label(_("Effects run from top to bottom. Drag them to change "
                                       "the order. Voices you mix in play on top of yours."))
        self.order_hint.setWordWrap(True)
        list_box.addWidget(self.order_hint)
        list_box.addStretch(1)
        self.settings_card, self.settings_box = card()
        self._settings_page: QWidget | None = None
        # top-aligned: a short list stays short beside long settings, no empty card
        self.main.addWidget(self.list_card, 3, Qt.AlignmentFlag.AlignTop)
        self.main.addWidget(self.settings_card, 7)
        root.addLayout(self.main)
        root.addStretch(1)
        # what the last add or remove did, under it all (never scrolled away)
        self.status = hint_label("")
        self.status.setWordWrap(True)
        self.status.setAccessibleName(_("What happened"))
        # its line is kept while empty, so a message never pushes the editor up
        self.status.setMinimumHeight(self.status.fontMetrics().height())
        outer.addWidget(self.status)
        self.wide = True
        self._new_settings()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.sync)
        self._quiet = QTimer(self)
        self._quiet.setSingleShot(True)
        self._quiet.timeout.connect(lambda: self.status.setText(""))
        panel.changed.connect(self.schedule)
        self._library_toggled(True)
        self.set_simple(True)

    # ------------------------------------------------------------------ public
    def show_ai_note(self, text: str):
        """What the AI says it made (Voice → AI); "" hides it."""
        self.ai_note.setText(text)
        self.ai_card.setVisible(bool(text))

    def set_base(self, widget: QWidget):
        """A card above the library that isn't an effect (an AI voice's own pitch)."""
        self.base_box.addWidget(widget)

    def set_simple(self, simple: bool):
        """Simple or Advanced: the same voice, selection, library and settings."""
        self.simple = simple
        self.open_library(not simple and not self._keys())
        self.dials.setVisible(simple)
        self.page_scroll.verticalScrollBar().setValue(0)
        title = self.list_card.heading_title
        assert title is not None   # (card() with a title always has one)
        title.setText(_("In this voice") if simple else _("Processing order"))
        self.active.setAccessibleName(title.text())
        self.active.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if simple
                                    else QAbstractItemView.DragDropMode.InternalMove)
        self.order_hint.setVisible(not simple)
        self._built_for = None
        self._filtered_for = None
        self.sync()

    def open_library(self, on: bool = True):
        self.btn_library.setChecked(on)
        if on:
            self._say("")   # (Edit voice opened again: what happened was before)

    def clear_filters(self):
        """Back to the whole library (the empty search's Clear)."""
        self.search.clear()
        self.category.setCurrentIndex(0)
        self.search.setFocus()

    @property
    def rows(self):
        return {t: r for t, r in self.panel.rows.items()
                if self.panel.EDIT_BACKGROUND or not voicefx.on_top(t)}

    def group(self, t):
        if t in HERO:
            return _("Pitch & voice")
        if t in CALLERS:
            return _("Animals")
        if t in FINISHING:
            return _("Finishing")
        return next((name for name, types in GROUPS if t in types), ADDON_GROUP)

    def schedule(self, *_args):
        self.timer.start(0)

    STATUS_MS = 6000   # what an add or remove did stays this long

    def _say(self, text: str):
        self.status.setText(text)
        if text:
            self._quiet.start(self.STATUS_MS)

    def _library_toggled(self, on: bool):
        self.library.setVisible(on)
        self.dials.setVisible(self.simple and not on)
        if on and self.isVisible():
            self.page_scroll.verticalScrollBar().setValue(0)
            self.search.setFocus()
        self.btn_library.setText(_("Close library") if on else _("Add effect"))
        if on:
            self.btn_library.setIcon(QIcon())
            self._regrid()
        else:
            icons.set_icon(self.btn_library, "plus")

    # ------------------------------------------------------------------ layers
    def _layers(self) -> list[dict]:
        return self.panel.layers()

    def _layer(self) -> dict | None:
        """The selected layer (None: your own voice, or it's gone since)."""
        stack = self._layers()
        if self.layer is not None and 0 <= self.layer < len(stack):
            layer = stack[self.layer]
            if self.layer_fx not in layer["effects"]:
                self.layer_fx = ""
            return layer
        self.layer, self.layer_fx = None, ""
        return None

    def show_layer(self, index: int, etype: str = ""):
        """Select a layer (a chip clicked, a voice just mixed in) or one of its effects."""
        self.layer, self.layer_fx = index, etype
        self.sync()
        self._reveal()

    def _order(self) -> list[str]:
        """Your own effects that are listed, in the order they run."""
        rows = self.rows
        listed = [t for t in rows if rows[t].chk.isChecked()
                  or (t == self.selected and self.layer is None) or t in self.locked]
        return fxlayers.ordered(listed, self.panel._mix.get("order"))

    def _set_order(self, types: list[str]):
        order = list(dict.fromkeys(types))
        if order != self._order():
            self.panel._mix["order"] = order
            usage.used("voice-effect-reordered")
            self.panel.layers_changed()

    def _keys(self) -> list[tuple]:
        """What the list holds: ("fx", type), then ("layer", i) and ("lfx", i, type)."""
        keys: list[tuple] = [("fx", t) for t in self._order()]
        for i, d in enumerate(self._layers()):
            keys.append(("layer", i))
            keys += [("lfx", i, t) for t in fxlayers.ordered(
                (t for t in d["effects"] if t in voicefx.REGISTRY),
                self.panel._mix.get("order"))]
        return keys

    def _current(self) -> tuple:
        if self._layer() is not None:
            return ("lfx", self.layer, self.layer_fx) if self.layer_fx else ("layer", self.layer)
        return ("fx", self.selected)

    def _select(self, key: tuple):
        if key[0] == "fx":
            self.selected, self.layer, self.layer_fx = key[1], None, ""
        else:
            self.layer, self.layer_fx = key[1], key[2] if key[0] == "lfx" else ""

    def sync(self):
        if self._syncing:
            return
        self._syncing = True
        try:
            rows = self.rows
            keys = self._keys()
            if self.simple:
                self.dials.sync()
            if not self.simple and keys and self._current() not in keys:
                self._select(keys[0])
            texts = [self._item_text(k, rows, keys) for k in keys]
            before = [(_key(self.active.item(i)), self.active.item(i).text())
                      for i in range(self.active.count())]
            if [b[0] for b in before] != keys:
                self.active.blockSignals(True)
                self.active.clear()
                for k in keys:
                    item = QListWidgetItem()
                    item.setData(Qt.ItemDataRole.UserRole, "|".join(map(str, k)))
                    if k[0] == "lfx":   # a layer's effects: set in, and move with it
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
                        item.setData(INDENT, 16)
                    self.active.addItem(item)
                self.active.blockSignals(False)
            current = self._current()
            for i in range(self.active.count()):
                item = self.active.item(i)
                k = _key(item)
                if item.text() != texts[i]:
                    item.setText(texts[i])
                item.setIcon(self._item_icon(k))
                if k == current:
                    self.active.blockSignals(True)
                    self.active.setCurrentItem(item)
                    self.active.blockSignals(False)
            if current not in keys:
                self.active.setCurrentRow(-1)
            n = sum(1 for k in keys if k[0] != "layer")
            self.count.setText(ngettext("{n} in this voice", "{n} in this voice", n))
            self.empty.setVisible(not keys)
            self.active.setVisible(bool(keys))
            overview = self.simple and bool(keys) and self._current() not in keys
            self.list_card.setVisible(not overview and (bool(keys) or not self.simple))
            self.settings_card.setVisible(bool(keys) and not overview)
            self.collapse.setVisible(self.simple and bool(keys) and not overview)
            self.summary.setVisible(overview)
            if overview:
                self._show_chips(keys, texts)
            self._fit_list()
            self._filter()
            self._build_settings()
            self._sync_controls()
        finally:
            self._syncing = False

    def _show_chips(self, keys, texts):
        """The small effect rack on the dial page. Click one for its full controls."""
        if list(self._chips) != keys:
            for old in self._chips.values():
                self.chips.removeWidget(old)
                old.hide()
                old.deleteLater()
            self._chips = {}
            for key in keys:
                button = QPushButton()
                button.setObjectName("filterchip")
                button.clicked.connect(lambda checked, k=key: self._details(k))
                self._chips[key] = button
                self.chips.addWidget(button)
                button.show()
        for (key, button), text in zip(self._chips.items(), texts, strict=True):
            button.setIcon(self._item_icon(key))
            button.setText(text.replace("&", "&&"))

    def overview(self):
        """Simple's first page: the starter voices, the dials and a chip an effect."""
        self._select(("fx", ""))
        self.open_library(False)
        self.sync()
        self.page_scroll.verticalScrollBar().setValue(0)

    def _details(self, key):
        self._select(key)
        self.sync()
        self._reveal()

    def _reveal(self):
        if self.simple and self.isVisible():
            QTimer.singleShot(0, self, lambda: self.page_scroll.ensureWidgetVisible(
                self.settings_card, 0, 10))

    def _item_text(self, k: tuple, rows, keys) -> str:
        if k[0] == "layer":   # (its icon says it's mixed in)
            d = self._layers()[k[1]]
            if not d.get("on", True):
                return _("{voice} · off", voice=self.panel.layer_title(k[1]))
            return _("{voice} · {pct}%", voice=self.panel.layer_title(k[1]),
                     pct=round(d.get("amount", 1.0) * 100))
        if k[0] == "fx":
            row = rows[k[1]]
            name, on = voicefx.shown(row.cls.name), row.chk.isChecked()
        else:
            cfg = self._layers()[k[1]]["effects"].get(k[2], {})
            name, on = voicefx.shown(voicefx.REGISTRY[k[2]].name), bool(cfg.get("on"))
        if not self.simple:   # its place in the order it runs in
            same = [x for x in keys if x[0] == k[0] and (k[0] == "fx" or x[1] == k[1])]
            name = _("{n} · {effect}", n=same.index(k) + 1, effect=name)
        words = [name]
        if not on:
            words.append(_("Off"))
        if k[0] == "fx" and k[1] in self.locked:
            words.append(_("Locked"))
        return " · ".join(words)

    def _item_icon(self, k: tuple) -> QIcon:
        if k[0] == "layer":
            return icons.icon("shuffle", "accent_hi")
        t = k[-1]
        return icons.icon(FX_ICONS.get(t, "sliders"), "accent_hi" if k[0] == "fx" else "muted")

    def _dropped(self, *_args):
        """An item was dragged: your effects' order and the layers' order as listed now
        (a layer's effects stay with it)."""
        if self._syncing:
            return
        self.panel._flush()
        keys = [_key(self.active.item(i)) for i in range(self.active.count())]
        layers = [k[1] for k in keys if k[0] == "layer"]
        stack = self._layers()
        if layers != list(range(len(stack))):
            moved = [stack[i] for i in layers]
            if self.layer is not None and self.layer in layers:
                self.layer = layers.index(self.layer)
            stack[:] = moved
            usage.used("voice-layer-reordered")
        order = [k[1] for k in keys if k[0] == "fx"]
        if order != self._order():
            self.panel._mix["order"] = order
            usage.used("voice-effect-reordered")
        self.panel.layers_changed()
        QTimer.singleShot(0, self, self.sync)   # (after the view has finished the drop)

    def _move(self, step: int):
        """Move up / Move down: the selected effect, or layer, one place (an Undo
        step of its own)."""
        self.panel._flush()
        if self._layer() is not None:
            stack, i = self._layers(), self.layer
            assert i is not None
            j = i + step
            if 0 <= j < len(stack):
                stack[i], stack[j] = stack[j], stack[i]
                self.layer = j
                usage.used("voice-layer-reordered")
                self.panel.layers_changed()
            return
        order = [t for t in self._order() if t != "voice_output"]
        if self.selected not in order:
            return
        i = order.index(self.selected)
        j = i + step
        if 0 <= j < len(order):
            order[i], order[j] = order[j], order[i]
            self._set_order(order)

    # ------------------------------------------------------------------ the library
    def _categories(self) -> list[str]:
        shown = {self.group(t) for t in self._eligible()}
        names = [_("Pitch & voice"), *(title for title, _types in GROUPS), _("Animals"),
                 _("Finishing"), ADDON_GROUP]
        return [n for n in dict.fromkeys(names) if n in shown]

    def _eligible(self) -> list[str]:
        """What the library offers: every effect with a row (add-ons too), less the
        finishing touches in Simple."""
        return [t for t in self.rows if not (self.simple and t in FINISHING)]

    def _fill_categories(self):
        want = [("", _("All categories")), *((n, n) for n in self._categories())]
        have = [(self.category.itemData(i), self.category.itemText(i))
                for i in range(self.category.count())]
        if want == have:
            return
        picked = self.category.currentData()
        self.category.blockSignals(True)
        self.category.clear()
        for data, text in want:
            self.category.addItem(text, data)
        i = self.category.findData(picked) if picked else 0
        self.category.setCurrentIndex(max(0, i))
        self.category.blockSignals(False)

    def _filter(self, *_args):
        # (sync calls this on every change, a slider step too: the tiles are only made
        # again when what they show can differ)
        self._fill_categories()
        eligible = self._eligible()
        shows = (self.search.text(), self.category.currentData(), tuple(eligible),
                 i18n.current(), self.layoutDirection(), theme.T.get("muted"))
        if shows == self._filtered_for:
            self._browse()
            return
        self._filtered_for = shows
        focused = next((t.etype for t in self.tiles if t.hasFocus()), None)
        for tile in self.tiles:
            self.grid.removeWidget(tile)
            tile.hide()
            tile.deleteLater()
        self.tiles = []
        query, group = self.search.text().casefold().strip(), self.category.currentData()
        rows = self.rows
        for t in eligible:
            row = rows[t]
            name = voicefx.shown(row.cls.name)
            desc = voicefx.shown(row.cls.description)
            if query not in (name + " " + desc).casefold() or (group and self.group(t) != group):
                continue
            tile = _Tile(t, name, desc, self.tiles_page)
            tile.clicked.connect(lambda _on=False, k=t: self.add_effect(k))
            tile.installEventFilter(self)
            self.tiles.append(tile)
        self._cols = 0
        self._regrid()
        n = len(self.tiles)
        if query or group:
            self.library_count.setText(ngettext("{n} of {total} effect", "{n} of {total} effects",
                                                len(eligible), n=n, total=len(eligible)))
        else:
            self.library_count.setText(ngettext("{n} effect", "{n} effects", n))
        self.no_match.setVisible(not n)
        self.tiles_scroll.setVisible(bool(n))
        if focused:
            for tile in self.tiles:
                if tile.etype == focused:
                    tile.setFocus()
        self._browse()

    def _regrid(self):
        """The tiles in as many columns as fit, the library as tall as 3.5 rows."""
        if not self.tiles or not self.library.isVisible():
            return
        width = self.tiles_scroll.viewport().width()
        if not width:
            return
        least = QFontMetrics(self.font()).averageCharWidth() * 16 + 40
        cols = max(1, min(4, (width + TILE_GAP) // (least + TILE_GAP)))
        if cols != self._cols or any(self.grid.indexOf(t) < 0 for t in self.tiles):
            self._cols = cols
            for tile in self.tiles:
                self.grid.removeWidget(tile)
            for c in range(4):
                self.grid.setColumnStretch(c, 1 if c < cols else 0)
            for i, tile in enumerate(self.tiles):
                self.grid.addWidget(tile, i // cols, i % cols)
                tile.show()
        col_w = (width - TILE_GAP * (cols - 1)) // cols
        heights = []
        for r in range(0, len(self.tiles), cols):
            heights.append(max(t.heightForWidth(col_w) for t in self.tiles[r:r + cols]))
        whole = int(LIBRARY_ROWS)
        tall = sum(heights[:whole]) + TILE_GAP * min(whole, len(heights))
        if len(heights) > whole:
            tall += heights[whole] // 2
        else:
            tall -= TILE_GAP
        self.tiles_scroll.setFixedHeight(max(36, tall))

    def eventFilter(self, obj, event):
        if obj is self.tiles_scroll.viewport() and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self, self._regrid)
        elif isinstance(obj, _Tile) and event.type() == QEvent.Type.FocusIn:
            self.tiles_scroll.ensureWidgetVisible(obj, 0, 8)   # keyboard: the focused one shows
        return super().eventFilter(obj, event)

    def _browse(self, *_args):
        """The Add to box: your voice, or a voice mixed in (only while there's one)."""
        targets = [_("Your voice"), *(self.panel.layer_title(i)
                                      for i in range(len(self._layers())))]
        self.target.blockSignals(True)
        if targets != [self.target.itemText(i) for i in range(self.target.count())]:
            self.target.clear()
            self.target.addItems(targets)
        if self.add_to is not None and not 0 <= self.add_to < len(self._layers()):
            self.add_to = None   # (that voice was taken out)
        self.target.setCurrentIndex(0 if self.add_to is None else self.add_to + 1)
        self.target.blockSignals(False)
        self.target.setToolTip(self.target.currentText())
        self.destination.setVisible(len(targets) > 1)

    def _choose_target(self, index: int):
        self.add_to = index - 1 if index > 0 else None

    def add_effect(self, t: str):
        """A tile clicked: the effect goes into the voice (or the voice mixed in that's
        picked) and is selected. The library stays open for the next one in Advanced;
        Simple closes it and shows the effect's settings."""
        if t not in self.rows:
            return
        self._browse()   # (add_to checked against the layers there are now)
        stack = self._layers()
        d = stack[self.add_to] if self.add_to is not None else None
        self.layer = self.add_to
        self.panel._flush()
        name = voicefx.shown(self.rows[t].cls.name)
        duplicate = d is None and self.rows[t].chk.isChecked()
        if duplicate:
            # already in your voice: a second one, in the layer of extra effects
            stack = self._layers()
            extra = next((i for i, x in enumerate(stack) if not x.get("voice")), None)
            if extra is None:
                if len(stack) >= fxlayers.MAX_LAYERS:
                    self._say(ngettext(
                        "You can mix in up to {n} voice. Remove one to add another.",
                        "You can mix in up to {n} voices. Remove one to add another.",
                        fxlayers.MAX_LAYERS))
                    return
                stack.append({"voice": "", "on": True, "amount": 1.0, "effects": {}})
                extra = len(stack) - 1
            self.layer, d = extra, stack[extra]
        if d is not None:
            if t in d["effects"]:
                self._say(_("{effect} is already in “{voice}”: it's selected below.",
                            effect=name, voice=self.panel.layer_title(self.layer)))
            else:
                d["effects"][t] = {**voicefx.defaults(t), "on": True}
                usage.used("voice-effect-duplicated" if duplicate else "voice-effect-added")
                self.panel.layers_changed()
                self._say(_("Added {effect}", effect=name))
            self.layer_fx = t
        else:
            self.selected = t
            self.rows[t].chk.setChecked(True)
            usage.used("voice-effect-added")
            self._say(_("Added {effect}", effect=name))
        if self.simple:
            self.open_library(False)
        self.sync()
        self._reveal()
        if self.active.currentItem() is not None:
            self.active.scrollToItem(self.active.currentItem())

    def _pick(self, item, _previous=None):
        if self._syncing or item is None:
            return
        self._select(_key(item))
        self._browse()
        self._build_settings()
        self._sync_controls()

    # ------------------------------------------------------------------ settings
    def _give_back(self):
        """A row's own settings shown here (the Background's) go back into its card."""
        row, self._borrowed = self._borrowed, None
        lay = row.layout() if row is not None else None
        if row is not None and lay is not None:
            lay.addWidget(row.body)
            row._shown = None
            row._show()

    def _new_settings(self):
        self._give_back()
        self.rotaries.clear()
        old = self._settings_page
        if old is not None:
            self.settings_box.removeWidget(old)
            old.hide()
            old.deleteLater()
        page = self._settings_page = QWidget()
        self.settings_remove = None
        self.settings = QVBoxLayout(page)
        self.settings.setContentsMargins(0, 0, 0, 0)
        self.settings.setSpacing(10)
        page.hide()   # (shown once it's filled: _build_settings)
        self.settings_box.addWidget(page, 1)
        self.controls = {}
        self.btn_up = self.btn_down = None
        self.lock = self.recipe = self.reset = None
        self.more_box = self.more_pill = None

    def _space_page_scrollbar(self):
        gap = 8 if self.page_scroll.verticalScrollBar().maximum() else 0
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self.page_scroll.setViewportMargins(gap if rtl else 0, 0, 0 if rtl else gap, 0)

    def _space_tiles_scrollbar(self):
        gap = 8 if self.tiles_scroll.verticalScrollBar().maximum() else 0
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self.tiles_scroll.setViewportMargins(gap if rtl else 0, 0, 0 if rtl else gap, 0)

    def _fit_list(self):
        """The list as tall as its rows (the page scrolls, not the list)."""
        lst = self.active
        h = sum(lst.sizeHintForRow(i) + 2 * lst.spacing() for i in range(lst.count()))
        h += 2 * lst.frameWidth()
        if lst.height() != h:
            lst.setFixedHeight(max(h, 0))

    def _build_settings(self):
        self._fill_settings()
        # filled while hidden, then shown: everything on it shows at once (added to a
        # page that's showing, a widget only shows after the next turn of the loop)
        if self._settings_page is not None and self._settings_page.isHidden():
            self._settings_page.show()

    def _fill_settings(self):
        d = self._layer()
        if d is not None:
            cls = voicefx.REGISTRY.get(self.layer_fx) if self.layer_fx else None
            key = ("layer", self.layer, self.layer_fx, id(d), self.simple)
        else:
            row = self.rows.get(self.selected)
            cls = row.cls if row is not None else None
            key = (self.selected, id(row), self.simple)
        if key == self._built_for:
            return
        self._built_for = key
        self._new_settings()
        if d is not None and not self.layer_fx:
            self._build_layer(d)
            return
        if cls is None:
            self.settings.addWidget(hint_label(_("Select an effect to change its settings.")
                                               if self.active.count() else
                                               _("Add an effect to start building your voice.")))
            self.settings.addStretch(1)
            return
        head = QHBoxLayout()
        head.setSpacing(8)
        title = section_label(voicefx.shown(cls.name))
        title.setWordWrap(True)
        head.addWidget(title, 1)
        self.enabled = Switch(_("Turn {effect} on or off", effect=voicefx.shown(cls.name)),
                              hover=False)
        head.addWidget(self.enabled, 0, Qt.AlignmentFlag.AlignTop)
        self.settings.addLayout(head)
        if d is not None:
            where = hint_label(_("Part of “{voice}”, mixed in on top of your voice.",
                                 voice=self.panel.layer_title(self.layer)))
            where.setWordWrap(True)
            self.settings.addWidget(where)
        description = hint_label(voicefx.shown(cls.description))
        description.setWordWrap(True)
        self.settings.addWidget(description)
        self.error = hint_label("")
        theme.set_tone(self.error, "error")
        self.error.setWordWrap(True)
        self.error.hide()
        self.settings.addWidget(self.error)
        self.modified = hint_label("")
        cfg = (d["effects"].get(self.layer_fx, {}) if d is not None
               else self.rows[self.selected].state())
        row = self.rows.get(self.selected) if d is None else None
        if row is not None and type(row) is not EffectRow:
            # its settings have a shape of their own (the Background's sounds): its own
            self._borrowed = row
            self.settings.addWidget(row.body)
            row.body.show()
        elif self.simple:
            params = list(cls.params)
            for q in params[:SIMPLE_PARAMS]:
                self._param(q, cfg.get(q.key, q.default), self.settings)
            rest = params[SIMPLE_PARAMS:]
            if rest:
                self.more_pill = FoldPill(ngettext("More settings ({n})", "More settings ({n})",
                                                   len(rest)), "sliders")
                self.more_pill.setChecked(self.more_open)
                self.more_box = QWidget()
                mv = QVBoxLayout(self.more_box)
                mv.setContentsMargins(0, 0, 0, 0)
                mv.setSpacing(10)
                for q in rest:
                    self._param(q, cfg.get(q.key, q.default), mv)
                self.more_pill.toggled.connect(self._more_toggled)
                self.settings.addWidget(self.more_pill)
                self.settings.addWidget(self.more_box)
                self.more_box.setVisible(self.more_open)   # (once it has a parent)
        else:
            self.settings.addWidget(self.modified)
            for q in cls.params:
                self._param(q, cfg.get(q.key, q.default), self.settings)
        if not self.simple and d is None:
            self.lock = QCheckBox(_("Keep when randomizing"))
            self.lock.setToolTip(_("Randomize leaves this effect and its settings unchanged."))
            self.lock.toggled.connect(self._lock)
            self.settings.addWidget(self.lock)
            recipes = starting_points(self.selected)
            if recipes:
                self.recipe = QComboBox()
                self.recipe.setAccessibleName(_("Starting settings"))
                no_wheel(self.recipe)
                self.recipe.addItem(_("Starting settings"), None)
                for name, cfg_ in recipes:
                    self.recipe.addItem(name, cfg_)
                self.recipe.currentIndexChanged.connect(self._recipe)
                self.settings.addWidget(self.recipe, 0, Qt.AlignmentFlag.AlignLeading)
        actions = self._actions()
        if not self.simple:
            if d is None:
                self._move_buttons(actions)
            self.reset = QPushButton(_("Reset"))
            self.reset.setProperty("quiet", True)
            actions.addWidget(self.reset)
        self._settings_remove(actions, _("Remove effect"))
        self.enabled.toggled.connect(self.schedule)   # (the list says "Off")
        if d is None:
            row = self.rows[self.selected]
            self.enabled.toggled.connect(row.chk.setChecked)
            if self.reset is not None:
                self.reset.clicked.connect(row.reset)
        else:
            self.enabled.toggled.connect(self._layer_fx_on)
            if self.reset is not None:
                self.reset.clicked.connect(self._layer_fx_reset)
        if d is None and self.selected == "backdrop" and self._borrowed is None:
            note = hint_label(_("Choose background sounds in Simple or the Effects menu."))
            note.setWordWrap(True)
            self.settings.addWidget(note)
        self.settings.addStretch(1)

    def _more_toggled(self, on: bool):
        self.more_open = on
        if self.more_box is not None:
            self.more_box.setVisible(on)

    def _param(self, q, value, into):
        """One setting: its slider (Advanced: with a box to type the exact number in)."""
        control = ParamSlider(q, value, compact=False, raw_head=not self.simple)
        control.changed.connect(lambda key=q.key: self._slid(key))
        number = None
        if not self.simple:
            number = QDoubleSpinBox()
            scale = self._scale(q)
            number.setRange(q.lo * scale, q.hi * scale)
            number.setDecimals(1 if scale == 100 else
                               3 if q.step == 0 else 2 if q.step < .1 else 1)
            number.setSingleStep((q.step or (q.hi - q.lo) / 200) * scale)
            number.setSuffix("%" if scale == 100 else q.unit)
            number.setKeyboardTracking(False)
            number.setAccessibleName(voicefx.shown(q.label))
            no_wheel(number)
            number.valueChanged.connect(lambda value, key=q.key: self._number(key, value))
            if control.switch is None:
                layout = control.layout()
                assert layout is not None
                head = layout.findChildren(QHBoxLayout)[0]
                head.setSpacing(8)
                # (raw_head: its name and value are real labels, as the box needs)
                val, name = control.val, control.name
                assert isinstance(val, QLabel) and isinstance(name, QLabel)
                head.removeWidget(val)
                val.hide()
                head.addWidget(number)
                # a long name wraps beside its number box, so a narrow window still fits
                name.setWordWrap(True)
                name.setMinimumWidth(0)
                head.setStretch(0, 1)
                number.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            else:
                number.setParent(control)
                number.hide()
        holder = QWidget()
        line = capped(control, EDIT_SLIDER_MAX_W)
        if not self.simple and control.slider is not None:
            line.setSpacing(10)
            line.insertWidget(0, self._rotary(q, control.slider))
        holder.setLayout(line)
        into.addWidget(holder)
        self.controls[q.key] = (control, number)

    def _rotary(self, q, slider) -> VoiceDial:
        """Advanced's dial beside a setting's slider: it moves the slider."""
        dial = self.rotaries[q.key] = VoiceDial(58)
        dial.setRange(slider.minimum(), slider.maximum())
        dial.notch = round((q.default - q.lo) / (q.hi - q.lo) * slider.maximum())
        dial.setToolTip(_("Double-click to reset"))
        dial.setAccessibleName(voicefx.shown(q.label))
        dial.valueChanged.connect(slider.setValue)
        dial.reset_asked.connect(lambda: self._write(q.key, q.default))
        return dial

    def _actions(self) -> Flow:
        """A row of buttons under the settings that wraps when the window is narrow."""
        holder = QWidget()
        self.settings.addWidget(holder)
        return Flow(holder, gap=8)

    def _move_buttons(self, row):
        self.btn_up = QPushButton(_("Move up"))
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down = QPushButton(_("Move down"))
        self.btn_down.clicked.connect(lambda: self._move(1))
        row.addWidget(self.btn_up)
        row.addWidget(self.btn_down)

    def _settings_remove(self, actions, text):
        button = QPushButton(text)
        icons.set_icon(button, "trash")
        button.clicked.connect(self._remove)
        actions.addWidget(button)
        self.settings_remove = button

    def _build_layer(self, d: dict):
        """A layer's own settings: on, how much of it you hear, where it is, remove."""
        title = self.panel.layer_title(self.layer)
        head = QHBoxLayout()
        head.setSpacing(8)
        name = section_label(_("Mixed in: {voice}", voice=title))
        name.setWordWrap(True)
        head.addWidget(name, 1)
        self.enabled = Switch(_("Turn {effect} on or off", effect=title), hover=False)
        self.enabled.toggled.connect(self._layer_on)
        head.addWidget(self.enabled, 0, Qt.AlignmentFlag.AlignTop)
        self.settings.addLayout(head)
        about = hint_label(_("This voice plays on top of yours, after your own effects. "
                             "Pick one of its effects in the list to change it, or add "
                             "more to it from the library."))
        about.setWordWrap(True)
        self.settings.addWidget(about)
        self.modified = hint_label("")
        self.error = hint_label("")
        self._param(voicefx.Param("amount", _("How much of it you hear"), 0, 1, 1, "", 0,
                                  (_("none"), _("all of it"))), d.get("amount", 1.0),
                    self.settings)
        actions = self._actions()
        if not self.simple:
            self._move_buttons(actions)
        self._settings_remove(actions, _("Remove voice"))
        self.settings.addStretch(1)

    def _sync_controls(self):
        d = self._layer()
        if d is not None:
            self._sync_layer(d)
            return
        row = self.rows.get(self.selected)
        if row is None:
            return
        cfg = row.state()
        for w, val in ((self.enabled, row.chk.isChecked()),
                       (self.lock, self.selected in self.locked)):
            if w is not None:
                w.blockSignals(True)
                w.setChecked(val)
                w.blockSignals(False)
        if self.btn_up is not None and self.btn_down is not None:
            order = [t for t in self._order() if t != "voice_output"]
            movable = self.selected in order
            self.btn_up.setEnabled(movable and order.index(self.selected) > 0)
            self.btn_down.setEnabled(movable and order.index(self.selected) < len(order) - 1)
        if self._borrowed is None:
            target = self.panel.reset_target(self.selected) or {}
            self._show_values(row.cls, cfg, target)
        elif self.reset is not None:
            light_reset(self.reset, self._borrowed.is_changed())
        self.error.setText(row.err.text())
        self.error.setVisible(bool(row.err.text()))

    def _sync_layer(self, d: dict):
        if not self.layer_fx:
            self.enabled.blockSignals(True)
            self.enabled.setChecked(d.get("on", True))
            self.enabled.blockSignals(False)
            stack = self._layers()
            if self.btn_up is not None and self.btn_down is not None:
                self.btn_up.setEnabled(bool(self.layer))
                self.btn_down.setEnabled(self.layer is not None and self.layer < len(stack) - 1)
            self._show_value("amount", d.get("amount", 1.0))
            return
        cls = voicefx.REGISTRY.get(self.layer_fx)
        cfg = d["effects"].get(self.layer_fx)
        if cls is None or cfg is None:
            return
        self.enabled.blockSignals(True)
        self.enabled.setChecked(bool(cfg.get("on")))
        self.enabled.blockSignals(False)
        self._show_values(cls, cfg, {})
        self.error.setVisible(False)

    def _show_value(self, key: str, value: float):
        """A setting's value on its slider, number box and dial (nothing is changed)."""
        control, number = self.controls[key]
        with QSignalBlocker(control):
            control.set_value(value)
        if number is not None:
            with QSignalBlocker(number):
                number.setValue(value * self._scale(control.q))
        dial = self.rotaries.get(key)
        if dial is not None:
            dial.setVisible(not control.isHidden())
            with QSignalBlocker(dial):
                dial.setValue(control.slider.value())
            dial.setAccessibleDescription(control.text())

    def _show_values(self, cls, cfg: dict, target: dict):
        changed = []
        visibility = getattr(cls, "shown_when", {})
        for key, (control, _number) in self.controls.items():
            if rule := visibility.get(key):
                control.setVisible(cfg.get(rule[0], rule[1]) >= rule[1])
            value = cfg.get(key, control.q.default)
            self._show_value(key, value)
            tolerance = (control.q.hi - control.q.lo) / control.steps / 2 + 1e-7
            if abs(value - target.get(key, control.q.default)) > tolerance:
                changed.append(key)
        if self.reset is not None:
            light_reset(self.reset, bool(changed))
        self.modified.setText(ngettext("{n} setting changed", "{n} settings changed", len(changed))
                              if changed
                              else _("Starting settings"))

    @staticmethod
    def _scale(q):
        return 100 if 0 <= q.lo < q.hi <= 1 and not q.unit and q.step != 1 else 1

    def _number(self, key, value):
        self._write(key, value / self._scale(self.controls[key][0].q))

    def _write(self, key, value):
        d = self._layer()
        if d is not None:
            control = self.controls[key][0]
            value = control.q.clamp(value)
            if self.layer_fx:
                d["effects"][self.layer_fx][key] = value
            else:
                d["amount"] = value
            self.panel.layers_changed()
            self.schedule()
            return
        row = self.rows[self.selected]
        slider = next(s for s in row.sliders if s.q.key == key)
        slider.set_value(value)
        row._slid()
        self.schedule()

    def _slid(self, key):
        self._write(key, self.controls[key][0].value())

    def _recipe(self, index):
        if self.recipe is None:
            return
        cfg = self.recipe.itemData(index)
        if cfg is not None:
            row = self.rows[self.selected]
            row.load({**voicefx.defaults(self.selected), **cfg, "on": True})
            self.panel._edited(self.selected)
            self.schedule()

    def _lock(self, on):
        (self.locked.add if on else self.locked.discard)(self.selected)
        self.schedule()

    def _layer_on(self, on):
        d = self._layer()
        if d is not None:
            d["on"] = bool(on)
            self.panel.layers_changed()

    def _layer_fx_on(self, on):
        d = self._layer()
        if d is not None and self.layer_fx in d["effects"]:
            d["effects"][self.layer_fx]["on"] = bool(on)
            self.panel.layers_changed()

    def _layer_fx_reset(self):
        d = self._layer()
        if d is not None and self.layer_fx in d["effects"]:
            on = d["effects"][self.layer_fx].get("on", True)
            d["effects"][self.layer_fx] = {**voicefx.defaults(self.layer_fx), "on": on}
            self._built_for = None
            self.panel.layers_changed()

    def _remove(self):
        """Remove the selected effect (or voice mixed in); its neighbour is selected."""
        current = self._current()
        keys = self._keys()
        d = self._layer()
        self.panel._flush()
        if d is not None:
            if self.layer_fx:
                gone = voicefx.shown(voicefx.REGISTRY[self.layer_fx].name)
                d["effects"].pop(self.layer_fx, None)
            elif self.layer is not None:
                gone = self.panel.layer_title(self.layer)
                del self._layers()[self.layer]
                usage.used("voice-layer-removed")
            self.layer, self.layer_fx, self.selected = None, "", ""
            self.panel.layers_changed()
        elif self.selected in self.rows:
            row = self.rows[self.selected]
            gone = voicefx.shown(row.cls.name)
            self.locked.discard(self.selected)
            self.selected = ""
            row.chk.setChecked(False)
        else:
            return
        self._say(_("Removed {effect}", effect=gone))
        nxt = self._neighbour(current, keys)
        if nxt is not None:
            self._select(nxt)
        self.sync()
        if self.active.count():
            self.active.setFocus()
        elif self.library.isVisible():
            self.search.setFocus()
        else:
            self.btn_library.setFocus()

    def _neighbour(self, current: tuple, keys: list[tuple]) -> tuple | None:
        """What's selected once `current` has left the list (`keys`, as it was): the
        one after it (or before it, at the end) that's still there."""
        after = keys[keys.index(current) + 1:] if current in keys else []
        before = keys[:keys.index(current)][::-1] if current in keys else []
        left = self._keys()
        nxt = next((k for k in after + before if k in left and k[0] == current[0]), None)
        return nxt or next((k for k in after + before if k in left), None)

    def restored(self):
        """Undo / Redo put the voice back as it was: an effect of yours that's selected
        but isn't in the voice there (Undo of adding it) leaves the list, and its
        neighbour is selected, as with Remove."""
        t = self.selected
        if t in self.rows and not self.rows[t].chk.isChecked() and t not in self.locked:
            keys = self._keys()
            self.selected = ""
            if self.layer is None:
                nxt = self._neighbour(("fx", t), keys)
                if nxt is not None:
                    self._select(nxt)
        self.sync()

    # ------------------------------------------------------------------ layout
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # side by side while the settings still get room for readable sliders
        self.wide = event.size().width() >= SIDE_BY_SIDE
        want = (QBoxLayout.Direction.LeftToRight if self.wide
                else QBoxLayout.Direction.TopToBottom)
        if self.main.direction() != want:
            self.main.setDirection(want)
            self.main.setStretch(0, 3 if self.wide else 0)
            self.main.setStretch(1, 7 if self.wide else 1)
        QTimer.singleShot(0, self, self._fit_list)   # (names wrap again at the new width)

    def showEvent(self, event):
        super().showEvent(event)
        self.sync()
        QTimer.singleShot(0, self, self._regrid)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange and hasattr(self, "settings"):
            self._space_page_scrollbar()
            self._space_tiles_scrollbar()
            self.schedule()
        if (event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange,
                             QEvent.Type.ApplicationPaletteChange,
                             QEvent.Type.FontChange) and hasattr(self, "timer")):
            self._cols = 0
            self.schedule()


def starting_points(etype):
    """Named recipes only change the selected effect, never the rest of a voice."""
    return {
        "echo": ((_("Subtle"), {"delay": 120, "feedback": .18, "mix": .15}),
                 (_("Strong"), {"delay": 380, "feedback": .5, "mix": .45})),
        "reverb": ((_("Small room"), {"size": .2, "predelay": 5, "mix": .18}),
                   (_("Large room"), {"size": .8, "predelay": 30, "mix": .4})),
        "voice_eq": ((_("Warm"), {"freq1": 180, "gain1": 3, "gain3": -2}),
                     (_("Clear"), {"freq1": 120, "gain1": -3, "freq3": 3500, "gain3": 3})),
        "compressor": ((_("Gentle"), {"threshold": -18, "ratio": 2, "boost": 3}),
                       (_("Strong"), {"threshold": -24, "ratio": 6, "boost": 6})),
    }.get(etype, ())


def _key(item: QListWidgetItem) -> tuple:
    """A list row's ("fx", type), ("layer", i) or ("lfx", i, type)."""
    parts = str(item.data(Qt.ItemDataRole.UserRole) or "").split("|")
    return tuple(int(x) if n == 1 and parts[0] != "fx" else x for n, x in enumerate(parts))
