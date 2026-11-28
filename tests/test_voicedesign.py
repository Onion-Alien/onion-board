"""The Voice tab's design flow, using a mock ElevenLabs response and a test profile."""
import base64
import io
import json
from urllib.error import HTTPError

import numpy as np
import soundfile as sf

from soundboard.speech import customvoices, voicedesign
from soundboard.ui.voice.voicedesigndialog import VoiceDesignDialog
from tests.conftest import process_events
from test_voicepanel import panel as voice_panel_fixture  # noqa: F401


def test_design_save_and_speak(voice_panel_fixture, monkeypatch, tmp_path, qapp):  # noqa: F811
    voice_panel, engine = voice_panel_fixture
    key = "test-key"
    sent = []
    heard = []
    credentials = {}
    audio = io.BytesIO()
    sf.write(audio, np.linspace(-0.1, 0.1, 1200), 24000, format="WAV")
    clip = audio.getvalue()
    fail = True

    def provider(request, *, timeout, feature):
        nonlocal fail
        assert request.get_header("Xi-api-key") == key
        assert "Xi-api-key" not in request.headers  # credentials stay with the first request
        assert request.full_url.startswith(voicedesign.BASE + "/")
        assert feature == "voice_servers" and timeout > 0
        sent.append((request.full_url, json.loads(request.data)))
        if request.full_url.endswith("/design"):
            if fail:
                fail = False
                raise HTTPError(request.full_url, 403, "", {}, None)
            return io.BytesIO(json.dumps({"previews": [
                {"generated_voice_id": f"preview_{n}",
                 "audio_base_64": base64.b64encode(clip).decode()}
                for n in range(3)
            ]}).encode())
        if request.full_url.endswith("/text-to-voice"):
            return io.BytesIO(b'{"voice_id":"saved_voice"}')
        return io.BytesIO(clip)

    def store_key(profile, entered):
        assert profile == tmp_path and entered == key
        credentials["credential"] = entered
        return "credential"

    monkeypatch.setattr(voicedesign.net, "urlopen", provider)
    monkeypatch.setattr(customvoices, "folder", lambda: tmp_path)
    monkeypatch.setattr(voicedesign, "remember_key", store_key)
    monkeypatch.setattr(voicedesign, "read_key",
                        lambda _p, alias="last": credentials.get(alias, ""))
    monkeypatch.setattr(engine, "play", lambda *a, **kw: heard.append((a, kw)) or True)

    voice_panel.resize(1040, 680)
    voice_panel.show()
    qapp.processEvents()
    assert voice_panel.btn_voice_design.isVisible()
    voice_panel.btn_voice_design.click()
    dialog = voice_panel.findChild(VoiceDesignDialog)
    assert dialog.isVisible()
    assert not dialog.generate.isEnabled()
    dialog.key.setText(key)
    description = "Cheerful goblin shopkeeper with a raspy voice"
    dialog.description.setText(description)
    dialog.voice_name.setText("Goblin shopkeeper")
    dialog.generate.click()
    assert process_events(qapp, dialog.generate.isEnabled)
    assert dialog.status.text() == "Check your API key."
    assert dialog.generate.isEnabled() and not dialog.save.isEnabled()
    dialog.generate.click()
    assert process_events(qapp, dialog.samples.isVisible)
    assert dialog.samples.isVisible()
    assert sent[-1][1]["voice_description"] == voicedesign.CONTEXT + description
    assert sent[-1][1]["should_enhance"]

    dialog.choices.button(1).click()
    assert heard[-1][1] == {"preview": True, "src_rate": 24000}
    assert dialog.save.isEnabled()
    dialog.save.click()
    voice_id = "custom:Goblin shopkeeper"
    assert process_events(qapp, lambda: voice_id in voice_panel.speech.servers.rows)
    assert sent[-1][1]["generated_voice_id"] == "preview_1"
    assert [p.name for p in tmp_path.glob("*.json")] == ["elevenlabs-saved_voice.json"]
    saved, problems = customvoices.load(tmp_path)
    assert not problems
    assert saved[0].id == voice_id
    assert key not in saved[0].file.read_text()
    pcm, rate = saved[0].synth("Fresh mushrooms, half price!")
    assert (len(pcm), rate) == (1200, 24000)
    assert sent[-1][1]["text"] == "Fresh mushrooms, half price!"
    assert voice_panel.speech.s["voice"] == saved[0].id

    # A transcript from the live mic still uses a local voice even when typed
    # lines have a designed voice selected.
    ctl = voice_panel.speech.ctl
    monkeypatch.setattr(ctl.tts, "custom", {saved[0].id: saved[0]})
    monkeypatch.setattr(ctl.speaker, "voice", saved[0].id)
    spoken = []
    monkeypatch.setattr(ctl.speaker, "say", lambda *args: spoken.append(args))
    ctl.host = host = object()
    try:
        ctl._event({"type": "final", "text": "private mic line"}, host)
        assert spoken == [("private mic line", "")]
        assert not ctl.say_translated("typed line")
    finally:
        ctl.host = None
