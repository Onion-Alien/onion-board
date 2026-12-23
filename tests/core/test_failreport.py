"""A mic failure's short code, and the GitHub issue a sent report offers
(core/community/feedback.py)."""
from soundboard import __version__
from soundboard.core.community import feedback


def test_the_error_code_keeps_only_numbers():
    text = ("Error opening InputStream: Unanticipated host error [PaErrorCode -9999]: "
            "'Access denied.' [Windows WASAPI error -2147024891] X:/audio/mic")
    assert feedback.mic_error("mic-open", text) == "mic-open-9999-80070005"
    assert feedback.mic_error("mic-open", "no numbers here, Headset (Someone's)") == "mic-open"
    assert len(feedback.mic_error("x" * 80, text)) <= 60


def test_a_github_issue_gets_the_words_and_the_number():
    url = feedback.problem_url(__version__, "Onion Pocket 1", said="it broke & stopped" * 500,
                               ref="ABCD2345")
    title, body = feedback.issue_words(url)
    assert title == "Onion Pocket: " and "ABCD2345" in body and __version__ in body
    assert "it broke & stopped" in body and len(url) < 8000   # a browser opens it
    assert "title" not in feedback.problem_url("1.0")
    assert feedback.issue_words("") == ("", "")


def test_windows_version_is_major_and_build(monkeypatch):
    class V:
        build = 22631
    monkeypatch.setattr(feedback.sys, "getwindowsversion", lambda: V, raising=False)
    assert feedback.windows_version() == "11-22631"
    V.build = 19045
    assert feedback.windows_version() == "10-19045"
