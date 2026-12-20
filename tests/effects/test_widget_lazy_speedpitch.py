"""SpeedPitchButton builds its Live controls popup lazily on first open."""
from PySide6.QtWidgets import QWidget

from soundboard.features.effects.speedpitch import SpeedPitchButton


def test_speedpitch_popup_built_lazily_and_hydrates_state(qapp):
    for what, inline in (("sounds", True), ("radio", False), ("apps", False)):
        btn = SpeedPitchButton(what, inline=inline)
        assert not btn._pop_built
        assert len(btn.findChildren(QWidget)) <= (2 if inline else 1)

        # State changes before opening update the button label without building widgets.
        btn.set_values(1.5 if what == "sounds" else 1.0, 3.0, False)
        btn.set_fx({"echo": 0.6})
        btn.set_setup("Demo")
        assert not btn._pop_built
        assert btn.values() == (1.5 if what == "sounds" else 1.0, 3.0, False)
        assert btn.fx_values().get("echo") == 0.6
        assert "FX" in btn.text()

        # Opening builds the popup and hydrates the stored state onto the real controls.
        btn.ensure_pop()
        assert btn._pop_built
        assert len(btn.pop.findChildren(QWidget)) > 50
        assert btn.values() == (1.5 if what == "sounds" else 1.0, 3.0, False)
        assert btn.fx_values().get("echo") == 0.6
        assert btn.setup_name == "Demo"
