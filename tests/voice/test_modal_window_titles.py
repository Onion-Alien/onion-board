"""Window titles for sound/voice editor and action dialogs include the item's name."""
from __future__ import annotations

from PySide6.QtWidgets import QWidget

from soundboard.voices import savedvoices
from soundboard.sounds.library import SoundMeta
from soundboard.features.sounds.editor.dialogs import EditDialog
from soundboard.features.sounds.editor.splicepanel import CombineDialog
from soundboard.features.sounds.editor.voicepicker import Catalog, VoicePicker
from soundboard.features.store.storeshare import ShareDialog
from soundboard.features.store.storevoices import ShareVoiceDialog
from soundboard.features.voice.ai.aivoicebrowser import AiVoiceEditor, Previewer
from soundboard.features.voice.ai.aivoicefx import AiVoiceFx
from soundboard.features.voice.effects.voicefxpanel import VoiceFxPanel
from soundboard.features.voice.presets.voicepics import PicturePicker as VoicePicturePicker
from soundboard.features.voice.addons.voiceservers import PicturePicker as ServerPicturePicker


def _meta(tmp_path, name: str, sid: str = "s1") -> SoundMeta:
    p = tmp_path / f"{sid}.wav"
    p.write_bytes(b"")
    return SoundMeta(id=sid, name=name, file=str(p))


def test_edit_sound_window_title_follows_sound_and_rename(qapp, tmp_path):
    from soundboard.control.hotkeys.winkeys import Hotkeys

    hk = Hotkeys()
    m1 = _meta(tmp_path, "Airhorn", "s1")
    m2 = _meta(tmp_path, "Vine Boom", "s2")
    d = EditDialog(m1, hk, lambda *a: None)
    try:
        assert d.windowTitle() == "Edit sound: Airhorn"
        d.name.setText("Loud Horn")
        assert d.windowTitle() == "Edit sound: Loud Horn"
        d.name.setText("   ")
        assert d.windowTitle() == "Edit sound: Airhorn"
        d.load(m2)
        assert d.windowTitle() == "Edit sound: Vine Boom"
    finally:
        d.close()
        d.deleteLater()


def test_edit_voice_window_title_for_fx_and_ai(qapp):
    store = savedvoices.Store()
    store.put("testest", {"effects": {}})
    panel = VoiceFxPanel({"enabled": True, "preset": "testest"}, store)
    try:
        assert panel.dlg.windowTitle() == "Edit voice: testest"
        panel.edit_voice("robot")
        assert panel.dlg.windowTitle() == f"Edit voice: {panel.title_of('robot')}"
    finally:
        panel.dlg.close()
        panel.deleteLater()

    host = QWidget()
    pitch_box = QWidget()
    ai_fx = AiVoiceFx(host, pitch_box, store)
    try:
        ai_fx.bind("ai-1", "Narrator", None, {})
        assert ai_fx.dlg.windowTitle() == "Edit voice: Narrator"
    finally:
        ai_fx.dlg.close()
        ai_fx.deleteLater()
        host.deleteLater()


def test_other_sound_and_voice_modal_titles(qapp):
    built = [{"id": "af_heart", "name": "Heart", "lang": "en"}]
    prev = Previewer(None, lambda: None, None)
    ed_edit = AiVoiceEditor(built, {"id": "mine_1", "name": "Wizard", "recipe": {}}, prev)
    ed_new = AiVoiceEditor(built, None, prev)
    vp_named = VoicePicker(Catalog(), {}, sound_name="Airhorn")
    vp_plain = VoicePicker(Catalog(), {})
    comb_named = CombineDialog(2, "Airhorn")
    comb_plain = CombineDialog(1, "")
    share_s = ShareDialog("inst", name="Airhorn")
    share_v = ShareVoiceDialog("inst", [("testest", {"name": "testest", "about": ""})],
                               pick="testest")
    pic_v = VoicePicturePicker(name="testest")
    pic_s = ServerPicturePicker(None, name="My Server")
    try:
        assert ed_edit.windowTitle() == "Change your voice: Wizard"
        ed_edit.ed_name.setText("Archmage")
        assert ed_edit.windowTitle() == "Change your voice: Archmage"
        assert ed_new.windowTitle() == "Make your own voice"
        assert vp_named.windowTitle() == "Voice for this sound: Airhorn"
        assert vp_plain.windowTitle() == "Voice for this sound"
        assert comb_named.windowTitle() == "Combine 2 splices: Airhorn"
        assert comb_plain.windowTitle() == "Combine 1 splice"
        assert share_s.windowTitle() == "Share a sound: Airhorn"
        share_s.name.setText("")
        assert share_s.windowTitle() == "Share a sound"
        assert share_v.windowTitle() == "Share a voice: testest"
        share_v.name.setText("Renamed voice")
        assert share_v.windowTitle() == "Share a voice: Renamed voice"
        assert pic_v.windowTitle() == "Pick a picture: testest"
        assert pic_s.windowTitle() == "Pick a picture: My Server"
    finally:
        for dlg in (ed_edit, ed_new, vp_named, vp_plain, comb_named, comb_plain,
                    share_s, share_v, pic_v, pic_s):
            dlg.close()
            dlg.deleteLater()
