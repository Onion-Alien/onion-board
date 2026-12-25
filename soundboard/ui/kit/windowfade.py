"""A window's own see-throughness (setWindowOpacity), only where the system has one.

Wayland (most Linux desktops) has none: the window stays solid, Qt warns at every try, and a
fade was 20 warnings and a window that waited for a fade nobody could see."""
from __future__ import annotations

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget


def can_fade() -> bool:
    return not QGuiApplication.platformName().startswith("wayland")


def set_opacity(w: QWidget, v: float) -> None:
    if can_fade():
        w.setWindowOpacity(v)
