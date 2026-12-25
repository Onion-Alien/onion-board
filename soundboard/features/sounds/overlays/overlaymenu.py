"""The Sounds tab's overlay icon (beside the quick hotkeys one): open the in-game overlay,
edit it, switch which preset it shows, or go to its settings."""
from __future__ import annotations

from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QMenu

from soundboard.i18n import _
from soundboard.ui.kit.controls.hotkeypick import pretty_key
from soundboard.ui.kit.visuals import icons


def _edit(mw):
    # imported when it's opened: the editor is nearly 1 MB of code most starts never need
    from soundboard.features.sounds.overlays.overlayeditor import open_editor
    open_editor(mw)


def fill(menu: QMenu, mw):
    """What the menu says now: the key and the presets change."""
    ov = mw.overlay
    menu.clear()
    key = pretty_key(mw.cfg.overlay_hotkey) or _("not set")
    icons.set_icon(menu.addAction(f"{_('Open overlay')}\t{key}", ov.open_by_click), "gamepad")
    icons.set_icon(menu.addAction(_("Edit overlay"), lambda: _edit(mw)), "edit")
    icons.set_icon(menu.addAction(_("Overlay builder"),
                                  lambda: mw.setctl.show_settings("overlay")), "apps")
    menu.addSeparator()
    group = QActionGroup(menu)
    for pid, name in (("", _("Follow Sounds")), *((p["id"], p["name"]) for p in ov.s.presets)):
        a = menu.addAction(name.replace("&", "&&"), lambda i=pid: ov.set_preset(i))
        a.setCheckable(True)
        a.setChecked(pid == ov.s.preset)
        group.addAction(a)
