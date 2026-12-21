"""VoiceFxPanel builds its Edit voice dialog and EffectRows lazily on first open."""
from PySide6.QtWidgets import QWidget

from soundboard.features.voice.effects.voicefxpanel import VoiceFxPanel, default_fx_spec


def test_voicefx_editor_built_lazily_and_preserves_state(qapp):
    fx = VoiceFxPanel(default_fx_spec())
    assert not fx._editor_built
    # Without the hidden 1,458-widget Edit voice dialog, VoiceFxPanel is lean (~180 widgets).
    before = len(fx.findChildren(QWidget))
    assert before < 300

    # Picking presets and querying spec() works without building the editor dialog.
    assert fx.pick("Robot")
    assert not fx._editor_built
    spec_before = fx.spec()
    assert spec_before["enabled"] is True
    assert spec_before["preset"] == "Robot"
    assert spec_before["effects"]["robot"]["on"] is True

    # On-top effects also work before the editor is built.
    fx.set_on_top("rain", 0.4)
    assert not fx._editor_built
    assert fx.on_top_state()["layers"]["rain"] == 0.4

    # Opening Edit voice builds the dialog and hydrates the exact state.
    fx.ensure_editor()
    assert fx._editor_built
    assert len(fx.findChildren(QWidget)) > before + 500
    # Recently deleted only shows with something in the bin, as when made up front
    assert fx.btn_bin.isHidden() == (not fx.store.deleted)
    spec_after = fx.spec()
    assert spec_after["preset"] == "Robot"
    assert spec_after["effects"]["robot"]["on"] is True
    assert fx.on_top_state()["layers"]["rain"] == 0.4


def test_stopping_the_voice_test_doesnt_build_the_editor(qapp):
    """2.15.0: a caught squeal built all of Edit voice to see whether its test was on, and
    the window froze for seconds on a slow PC."""
    from types import SimpleNamespace

    from soundboard.features.voice import voiceswitch
    switch = next(c for c in vars(voiceswitch).values()
                  if isinstance(c, type) and "stop_voice_test" in vars(c))
    fx = VoiceFxPanel(default_fx_spec())
    me = SimpleNamespace(fx=fx, ai_edit=None)
    assert switch.stop_voice_test(me) is False and not fx._editor_built
    fx.ensure_editor()
    fx.btn_test.setChecked(True)
    assert switch.stop_voice_test(me) is True and not fx.btn_test.isChecked()


def test_edit_voice_is_made_where_it_stays(qapp):
    """Edit voice's first open styles its ~1,400 widgets once: it was made inside the
    Voice tab's card and then moved (its effect cards out of the card, the window onto
    the app's window), and each move styled every widget in it again. On a slow PC that
    first open froze the window for seconds."""
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QDialog, QMainWindow, QTabWidget

    class Moves(QObject):
        def __init__(self):
            super().__init__()
            self.moved = []

        def eventFilter(self, o, e):
            if e.type() == QEvent.Type.ParentChange and isinstance(o, (QDialog, QTabWidget)):
                self.moved.append(o)
            return False

    win = QMainWindow()
    fx = VoiceFxPanel(default_fx_spec())
    win.setCentralWidget(fx)
    win.show()
    moves = Moves()
    qapp.installEventFilter(moves)
    try:
        fx.open_tweak()
        qapp.processEvents()
    finally:
        qapp.removeEventFilter(moves)
    try:
        assert fx.dlg.parentWidget() is win and fx.more.parentWidget() is fx.dlg
        assert fx.dlg not in moves.moved and fx.more not in moves.moved
    finally:
        fx.dlg.close()
        win.close()
        win.deleteLater()
