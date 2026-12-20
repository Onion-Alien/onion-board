"""Installing Windows voices: what the elevated scripts' answers mean (nothing runs)."""
import pytest

from soundboard.speech.voices import winvoices


def test_locale_for_a_language():
    assert winvoices.locale_for("zh") == "zh-CN"
    assert winvoices.locale_for("pt") == "pt-BR"
    assert winvoices.locale_for("zh-TW") == "zh-TW"
    assert winvoices.locale_for("xx") == "xx-XX"


def test_installer_answers():
    assert winvoices.outcome(0, "", "OK Language.TextToSpeech~~~zh-CN~0.0.1.0") == "ok"
    assert winvoices.outcome(0, "", "RESTART x  ") == "restart"
    assert winvoices.outcome(0, "", "ALREADY x") == "already"
    with pytest.raises(RuntimeError, match="0x800f0954"):
        winvoices.outcome(1, "", "ERR Add-WindowsCapability failed. 0x800f0954")
    with pytest.raises(winvoices.Cancelled):
        winvoices.outcome(1223, "The operation was canceled by the user.", "")
    with pytest.raises(RuntimeError, match="without saying why"):
        winvoices.outcome(5, "", "")


def test_a_uac_no_is_known_by_its_code_not_its_words():
    with pytest.raises(winvoices.Cancelled):              # a German Windows
        winvoices.outcome(1223, "Der Vorgang wurde vom Benutzer abgebrochen.", "")
    with pytest.raises(RuntimeError, match="not found"):  # any other failure to start
        winvoices.outcome(1, "powershell.exe was not found", "")
    assert "NativeErrorCode -eq 1223" in winvoices._OUTER


def test_paths_with_an_apostrophe_stay_inside_their_quotes():
    assert winvoices._ps_quote(r"D:\Sounds\O'Brien\x.txt") == r"D:\Sounds\O''Brien\x.txt"
    assert "$Out = '__OUT__'" in winvoices._ELEVATED   # filled in with _ps_quote
    assert "__SCRIPT__" not in winvoices._OUTER   # no script file: handed over encoded


def test_fingerprint_is_a_set_of_names():
    fp = winvoices.fingerprint()
    assert isinstance(fp, frozenset) and all(isinstance(n, str) for n in fp)
