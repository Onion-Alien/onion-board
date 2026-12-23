"""Settings → Appearance: themes, texture, size, language and the highlight colour."""
from __future__ import annotations

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QComboBox, QFrame,
                               QHBoxLayout, QLabel, QPushButton, QRadioButton,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

from soundboard import i18n
from soundboard.core.community import achievements
from soundboard.i18n import _
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.features.settings import Page, _button_row
from soundboard.ui.kit.controls.seek import SLIDER_MAX_W
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.kit.appearance.themecards import ThemeCard, ThemeGrid, limited_tip


class AppearancePage(Page):
    """Settings → Appearance: themes, texture, size, language and the highlight colour."""

    def _appearance(self):
        """Language on its own, then one box for the look with two tabs: Themes (Textured
        or Plain on top, then the cards) and Look (highlight colour, size, live tabs and
        background, one under another). One after another the page ran so long that some
        people never scrolled down to the themes; six tabs of an option or two each were
        a lot of clicking for little."""
        w, v = self._page()
        self.dlg.theme_cards = []
        v.addWidget(self._language_card())
        hints = {"Classic": _("Changes the whole app instantly."),
                 "Meme": _("For when you want your soundboard to be a bit.")}
        themes, tv = self._card(_("Themes"), icon="palette")
        tv.setSpacing(6)
        # Leave room for the style hint to wrap to two lines in wider fonts.
        texture = self._section(self._texture_card())
        texture.setMinimumHeight(84)
        tv.addWidget(texture)
        tv.addSpacing(14)
        from soundboard.ui.kit.panels.panel import heading_row
        group_icons = {"Classic": "star", "Colourful": "palette", "Wild": "shuffle",
                       "Meme": "like"}
        for group, names in theme.groups():
            head, title, _marks = heading_row(theme.group_name(group),
                                               group_icons.get(group, ""))
            title.setProperty("section_title", theme.group_name(group))
            # Reserve a line across theme fonts. Longer translations can still wrap.
            head.addStrut(24)
            tv.addLayout(head)
            if group in hints:
                h = QLabel(hints[group])
                h.setObjectName("hint")
                h.setWordWrap(True)
                h.setMinimumHeight(18)
                tv.addWidget(h)
                tv.addSpacing(10)   # (the cards sat right under it)
            cards = []
            for name in names:
                c = ThemeCard(name)
                c.setChecked(name == theme.current_name)
                c.clicked.connect(lambda __=False, n=name: self._pick_theme(n))
                cards.append(c)
                self.dlg.theme_cards.append(c)
            tv.addWidget(ThemeGrid(cards))
            tv.addSpacing(8)
        look, lv = self._card(_("Look"), icon="image")
        lv.setSpacing(6)
        groups = ((_("Colour"), (self._highlight_card(), self._live_tabs_card())),
                  (_("Size"), (self._ui_scale_card(),)),
                  (_("Background"), (self._playing_background_card(),)))
        for i, (name, parts) in enumerate(groups):
            if i:
                lv.addSpacing(10)
            lv.addWidget(self._group(name, parts))
        v.addWidget(self._look_box([(_("Themes"), "palette", themes),
                                    (_("Look"), "sliders", look)]))
        v.addStretch(1)
        return w

    @staticmethod
    def _section(card: QFrame) -> QFrame:
        """Settings card `card` as a part of a look tab: flat, its title a heading."""
        card.setObjectName("lookpage")
        if (lay := card.layout()) is not None:
            lay.setContentsMargins(0, 0, 0, 0)
        return card

    def _group(self, name: str, parts) -> QWidget:
        """A muted group label over a soft box holding `parts` (look tab sections), a thin
        line between them: the Look tab's five settings read as three small groups,
        not one long list of headings."""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        label = QLabel(name)
        label.setObjectName("hint")
        v.addWidget(label)
        box = QFrame()
        box.setObjectName("lookgroup")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(14, 12, 14, 14)
        bv.setSpacing(12)
        for i, part in enumerate(parts):
            if i:
                rule = QFrame()
                rule.setObjectName("lookrule")
                rule.setFixedHeight(1)
                bv.addWidget(rule)
            bv.addWidget(self._section(part))
        v.addWidget(box)
        return w

    def _look_box(self, pages) -> QFrame:
        """One card holding `pages` [(tab name, icon, card)], a tab row on top showing one at a
        time (the others hidden, so the box is only as tall as the one showing). To
        search it is one card; a search lands on the tab with the words."""
        box = QFrame()
        box.setObjectName("setcard")
        theme.vary_texture(box)
        bv = QVBoxLayout(box)
        bv.setContentsMargins(14, 12, 14, 14)
        bv.setSpacing(10)
        row = _button_row()
        bv.addLayout(row)
        group = QButtonGroup(box)
        tabs = []
        from soundboard.ui.kit.widgets import widget_at  # (it imports this module)
        for i, (name, icon, card) in enumerate(pages):
            card.setObjectName("lookpage")   # not a card of its own: flat inside the box
            lay = card.layout()
            lay.setContentsMargins(0, 0, 0, 0)
            title = widget_at(lay, 0)
            assert title is not None
            title.hide()   # its title: the tab says it (search still reads it)
            b = QPushButton(name)
            b.setMinimumHeight(32)
            b.setObjectName("voicetab")    # the same tabs as the voice changer's
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if icon:
                icons.set_icon(b, icon, checked_color="on_accent", size=16)
            group.addButton(b, i)
            row.addWidget(b)
            bv.addWidget(card)
            tabs.append(b)
        dlg = self.dlg
        dlg.look_shown = 0   # the tab showing

        def show(i):
            tabs[i].setChecked(True)
            for j, (__, __, card) in enumerate(pages):
                card.setVisible(j == i)
            dlg.look_shown = i
        group.idClicked.connect(show)
        show(0)

        def pick(words):
            for i, (name, __, card) in enumerate(pages):
                if all(wd in name.lower() or wd in dlg._words_of(card) for wd in words):
                    show(i)
                    return
        dlg._look_pick = pick
        dlg.look_tabs, dlg.look_pages, dlg.look_box = tabs, [c for __, __, c in pages], box
        return box

    def _live_tabs_card(self) -> QFrame:
        card, cv = self._card(_("Live tabs"),
                              _("Marks a tab whose feature is on, so nothing is left on "
                                "without you noticing."), icon="live")
        # side by side like Connection's and Network activity's choices (DESIGN section 0:
        # comparable short choices look alike); they wrap when Settings is narrow
        row = _button_row()
        green = QRadioButton(_("A bar beside the tab"))
        green.setToolTip(_("A bar at the edge of the tabs and a coloured icon, in the highlight "
                           "colour: easy to spot from across the room"))
        dot = QRadioButton(_("A small dot on its icon"))
        dot.setToolTip(_("Quieter: only a dot on the tab's icon"))
        modes = QButtonGroup(card)
        for b in (dot, green):
            modes.addButton(b)
            row.addWidget(b)
        (green if self.mw.cfg.live_tab_green else dot).setChecked(True)
        green.toggled.connect(self.mw.themectl.set_live_tab_tint)
        self.dlg.live_green, self.dlg.live_dot = green, dot
        cv.addLayout(row)
        return card

    def _texture_card(self) -> QFrame:
        """Textured or Plain: each theme's own pattern on its panels, or flat panels."""
        card, cv = self._card(_("Theme style"),
                              _("Textured gives each theme its own pattern on the panels: "
                                "scanlines, carbon fibre, waves and more. Plain keeps them flat."),
                              icon="image")
        row = _button_row()
        textured = QRadioButton(_("Textured"))
        plain = QRadioButton(_("Plain"))
        group = QButtonGroup(card)
        for b in (textured, plain):
            group.addButton(b)
            row.addWidget(b)
        (textured if self.mw.cfg.theme_texture else plain).setChecked(True)
        textured.toggled.connect(self.mw.themectl.set_theme_texture)
        self.dlg.texture_on, self.dlg.texture_off = textured, plain
        cv.addLayout(row)
        return card

    def _ui_scale_card(self) -> QFrame:
        """Interface size: everything bigger or smaller, on top of Windows' display
        scaling. Qt sizes the app only as it starts (app.ui_scale_startup), so a new
        size offers a restart, like the language."""
        import os
        from soundboard.sounds.library import UI_SCALES
        now = round(float(os.environ.get("QT_SCALE_FACTOR") or 1) * 100)
        combo = QComboBox()
        combo.setAccessibleName(_("Interface size"))
        combo.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)   # (not the row)
        for pct in UI_SCALES:
            combo.addItem(_("{percent}%", percent=pct), pct)
        combo.setCurrentIndex(max(0, combo.findData(self.mw.cfg.ui_scale)))
        no_wheel(combo)
        card, cv = self._card(_("Interface size"),
                              _("Makes everything in Onion Board bigger or smaller: text, "
                                "buttons and pads."), icon="expand", end=(combo,))
        restart = QPushButton(_("Restart now"))
        restart.clicked.connect(self.mw.restart_app)
        note = QLabel(_("Onion Board changes size after a restart."))
        note.setObjectName("hint")
        note.setWordWrap(True)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(note, 1)
        row.addWidget(restart)
        cv.addLayout(row)

        def show():
            later = self.mw.cfg.ui_scale != now
            note.setVisible(later)
            restart.setVisible(later)

        def picked(i):
            if i == combo.count() - 1:   # the biggest (Big Picture)
                achievements.at_least("big_ui", 1)
            self.mw.cfg.ui_scale = combo.itemData(i)
            self.mw._save_later()
            show()
        combo.currentIndexChanged.connect(picked)
        show()
        (self.dlg.ui_scale_combo, self.dlg.ui_scale_note,
         self.dlg.ui_scale_restart) = combo, note, restart
        return card

    def _playing_background_card(self) -> QFrame:
        enabled = QCheckBox(_("On"))
        enabled.setAccessibleName(_("Playing sound background"))
        enabled.setChecked(self.mw.cfg.playing_background)
        enabled.toggled.connect(lambda on: self.mw.set_option("playing_background", on))
        card, cv = self._card(_("Playing sound background"),
                              _("Show the playing sound's thumbnail behind the cards"), icon="wave",
                              end=(enabled,))
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(QLabel(_("Opacity")))
        opacity = QSlider(Qt.Orientation.Horizontal)
        opacity.setRange(0, 100)
        opacity.setValue(self.mw.cfg.playing_background_opacity)
        opacity.setAccessibleName(_("Opacity"))
        no_wheel(opacity)
        value = QLabel(f"{opacity.value()}%")
        value.setMinimumWidth(value.fontMetrics().horizontalAdvance("100%"))
        opacity.valueChanged.connect(lambda n: (
            value.setText(f"{n}%"), self.mw.set_option("playing_background_opacity", n)))
        opacity.setEnabled(enabled.isChecked())
        enabled.toggled.connect(opacity.setEnabled)
        opacity.setMaximumWidth(SLIDER_MAX_W)
        row.addWidget(opacity, 1)
        row.addWidget(value)
        row.addStretch(0)
        cv.addLayout(row)
        self.dlg.playing_background_check, self.dlg.playing_background_opacity = enabled, opacity
        return card

    def _language_card(self) -> QFrame:
        """The app's language: a button showing the one picked (its letter coin and
        name), opening a drop-down of languages with a search (ui.langpick). The title
        is in Windows' language too, so someone who can't read this page still finds
        it; what it says about restarting is in the language picked."""
        title = _("Language")
        other = i18n.offer()
        if other:
            word = i18n.in_language(other, lambda: _("Language"))
            title = title if word == title else f"{title} · {word}"
        card, cv = self._card(title, icon="browser")
        from soundboard.ui.kit.appearance.langpick import LangButton
        pick = LangButton()
        pick.setAccessibleName(_("Language"))
        pick.setToolTip(_("Pick the language Onion Board is shown in"))
        restart = QPushButton()
        restart.clicked.connect(self.mw.restart_app)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(pick)
        row.addWidget(restart)
        row.addStretch(1)   # buttons as wide as their text, not the card
        cv.addLayout(row)
        note = QLabel()
        note.setObjectName("hint")
        note.setWordWrap(True)
        cv.addWidget(note)
        langs = dict(i18n.available())

        def chosen() -> str:
            c = self.mw.cfg.language
            return c if c in langs else i18n.current()

        def show():
            code = chosen()
            pick.show_language(code, langs.get(code, code))
            later = code != i18n.current()
            if later:
                text, button = i18n.in_language(code, lambda: (
                    _("Onion Board shows {name} after a restart.", name=i18n.name_of(code)),
                    _("Restart now")))
                note.setText("‏" + text if i18n.is_rtl(code) else text)   # (RLM: a right-to-left
                # line starting with a Latin name still reads right to left)
                restart.setText(button)
                note.setLayoutDirection(Qt.LayoutDirection.RightToLeft if i18n.is_rtl(code)
                                        else Qt.LayoutDirection.LeftToRight)
            note.setVisible(later)
            restart.setVisible(later)

        def open_picker():
            from soundboard.ui.kit.appearance.langpick import LanguageDialog
            if self.dlg.lang_dialog is not None and self.dlg.lang_dialog.isVisible():
                return
            dlg = LanguageDialog(self.dlg, chosen())
            self.dlg.lang_dialog = dlg   # (tests reach it while it's open)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dlg.chosen.connect(lambda code: (
                self.mw.langctl.switch_language(code, restart=False), show()))
            dlg.destroyed.connect(lambda *__: setattr(self.dlg, "lang_dialog", None))
            dlg.open_under(pick)   # a drop-down, not a window: nothing waits on it
        pick.clicked.connect(open_picker)
        show()
        self.dlg.lang_button, self.dlg.lang_note, self.dlg.lang_restart = pick, note, restart
        self.dlg.lang_dialog = None
        return card

    def _highlight_card(self) -> QFrame:
        """Your own colour for what's on right now (the voice changer, Live, a live tab),
        kept whatever the theme: for when you like a theme but not its colour."""
        card, cv = self._card(_("Highlight colour"),
                              _("What's switched on is shown in this colour. Slide to pick "
                                "your own; it stays when you change theme."), icon="edit")
        row = QHBoxLayout()
        row.setSpacing(10)
        swatch = QPushButton(_("On"))   # a switched-on button, as it will look
        swatch.setObjectName("power")
        swatch.setCheckable(True)
        swatch.setChecked(True)
        swatch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        swatch.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        swatch.setFixedWidth(64)
        swatch.setAccessibleName(_("Highlight colour preview"))
        hue = QSlider(Qt.Orientation.Horizontal)
        hue.setObjectName("hue")
        hue.setRange(0, 359)
        hue.setAccessibleName(_("Highlight colour hue"))
        hue.setToolTip(_("Drag along the rainbow to pick the highlight colour"))
        no_wheel(hue)
        row.addWidget(swatch)
        hue.setMaximumWidth(SLIDER_MAX_W)
        row.addWidget(hue, 1)
        row.addStretch(0)
        cv.addLayout(row)
        btns = _button_row()   # (one under the other in a narrow window: no clipping)
        more = QPushButton(_("More colours"))
        more.setToolTip(_("Pick any colour, including how strong and how bright it is"))
        reset = QPushButton(_("Theme's colour"))
        reset.setToolTip(_("Go back to each theme's own highlight colour"))
        btns.addWidget(reset)
        btns.addWidget(more)
        cv.addLayout(btns)
        now = QLabel()
        now.setObjectName("hint")
        now.setWordWrap(True)
        cv.addWidget(now)
        (self.dlg.hue_slider, self.dlg.hue_swatch, self.dlg.hue_reset,
         self.dlg.hue_now) = hue, swatch, reset, now
        # arrow keys / clicks on the strip come in bursts: apply once they stop
        settle = QTimer(card, singleShot=True, interval=250)
        self.dlg.hue_settle = settle

        def own(h: int) -> str:
            """Hue `h` at the strength / brightness of the current colour (a vivid one
            when it's too grey for a hue to show)."""
            c = QColor(theme.T["live"])
            sat, val = c.hsvSaturationF(), c.valueF()
            if sat < 0.35 or val < 0.45:
                sat, val = 0.75, 0.95
            return QColor.fromHsvF(h / 360, sat, val).name()

        def preview(colour: str = ""):
            """Show `colour` on the swatch only (while dragging); "" = what's applied."""
            if colour:
                on = max(("#ffffff", "#111111"), key=lambda c: theme._contrast(c, colour))
                swatch.setStyleSheet(f"QPushButton#power:checked {{ background:{colour}; "
                                     f"border:1px solid {colour}; color:{on}; }}")
            else:
                swatch.setStyleSheet(theme.live_sheet())

        def sync():
            hue.blockSignals(True)
            h = QColor(theme.T["live"]).hsvHue()
            hue.setValue(h if h >= 0 else 0)
            hue.blockSignals(False)
            now.setText(_("Now: your own colour, in every theme.")
                        if theme.live_override else
                        _("Now: {theme}'s own colour.", theme=theme.current_name))
            preview()

        def use(colour: str, btn=None, done: str = "") -> bool:
            settle.stop()
            changed = self.mw.themectl.set_live_color(colour)
            sync()
            if btn is not None and done:
                busy.flash(btn, done)
            return changed

        def moved(h: int):
            preview(own(h))
            if not hue.isSliderDown():
                settle.start()
        hue.valueChanged.connect(moved)
        hue.sliderReleased.connect(lambda: use(own(hue.value())))
        settle.timeout.connect(lambda: use(own(hue.value())))

        def pick():
            c = QColorDialog.getColor(QColor(theme.T["live"]), self.dlg, _("Highlight colour"))
            if c.isValid():
                use(c.name(), more, _("✓ Changed"))

        def back():
            if not theme.live_override:
                busy.flash(reset, _("✓ Already the theme's"))
            else:
                use("", reset, _("✓ Back to the theme's"))
        more.clicked.connect(pick)
        reset.clicked.connect(back)
        self.dlg._sync_highlight = sync
        sync()
        return card

    def _pick_theme(self, name: str):
        if name == theme.current_name:   # already on: restyling every widget again froze
            for c in self.dlg.theme_cards:   # the app for nothing (a click unticks the card)
                c.setChecked(c.name == name)
            return
        for c in self.dlg.theme_cards:   # ticked before the restyle: the fade's picture
            c.setChecked(c.name == name)   # of the new look has the right card ringed
        self.mw.themectl.apply_theme(name)
        self.dlg._category_icons()
        if getattr(self.dlg, "net_activity", None) is not None:
            self.dlg.net_activity.refresh(force=True)   # its status colours are per theme
        self.dlg._sync_highlight()   # the theme's own colour, unless you picked one
        for c in self.dlg.theme_cards:
            if c.name in theme.LIMITED:   # picked in time: now it's theirs
                c.setToolTip(limited_tip(c.name))
                c.setAccessibleDescription(c.toolTip())
            c.update()
