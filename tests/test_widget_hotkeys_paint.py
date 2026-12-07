"""_HotkeyRow paints its title and description directly with zero QLabel children."""
from PySide6.QtWidgets import QLabel, QPushButton

from soundboard.ui.settings.keys import _HotkeyRow


def test_hotkey_row_paints_labels_with_zero_qlabels(qapp):
    row = _HotkeyRow("Stop all", "Stops every sound playing right now.")
    b = QPushButton("Ctrl+Shift+S")
    x = QPushButton("✕")
    row.set_buttons(b, x)

    assert row.findChildren(QLabel) == []
    assert "Stop all" in row.name and "Stops every sound" in row.name

    for w in (560, 320):
        row.resize(w, row.heightForWidth(w))
        pm = row.grab()
        assert not pm.isNull() and pm.width() == w
