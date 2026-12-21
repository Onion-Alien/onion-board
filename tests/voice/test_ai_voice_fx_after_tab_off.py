"""An AI voice's Edit voice change that lands after the Voice tab went (closing the app,
or the tab switched off in Settings > Tabs) is kept, and doesn't raise: the tab's
shutdown leaves the voice chain with no AI voice effects (VoiceChain.voices_off)."""
from types import SimpleNamespace

from engine.dsp import voicefx
from soundboard.features.voice.voiceswitch import VoiceSwitch


def test_ai_voice_effects_edited_after_the_voice_tab_went(qapp):
    chain = voicefx.VoiceChain()
    chain.source_fx = voicefx.VoiceChain()
    chain.voices_off()
    sent = []
    me = SimpleNamespace(
        ai=SimpleNamespace(current_voice=lambda: "v1"),
        ai_fx={}, ai_edit=None, chain=chain,
        speech=SimpleNamespace(s={}),
        speech_changed=SimpleNamespace(emit=sent.append))
    me._apply_ai_fx = lambda: VoiceSwitch._apply_ai_fx(me)
    VoiceSwitch._ai_fx_edited(me, "v1", {"echo": {"on": True}})
    assert me.speech.s["ai_fx"] == {"v1": {"echo": {"on": True}}}
    assert sent and chain.source_fx is None
