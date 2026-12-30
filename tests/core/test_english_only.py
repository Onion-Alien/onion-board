"""Messages people see are said in the app's language, not only in English: the ones that
once weren't, and a scan of the source for the next one."""
import ast
import logging
import re
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from soundboard import i18n

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def german():
    was = i18n._lang, i18n._catalog
    assert i18n.set_language("de") == "de"
    yield
    i18n._lang, i18n._catalog = was


@pytest.mark.windows   # Windows' named mutex
def test_already_running_is_said_in_the_apps_language(qapp, german, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from soundboard.core.startup import singleinstance as si
    boxes = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a: boxes.append(a)))
    monkeypatch.setattr(si, "take_lock", lambda: False)   # another copy has it...
    monkeypatch.setattr(si, "INSTANCE_NAME", "onionboard-test-nobody-listens")   # ...and hangs
    monkeypatch.setattr(si, "CONNECT_SECONDS", 0.1)
    assert not si.claim_single_instance()
    (_parent, title, text), = boxes
    assert title == "Onion Board läuft schon"
    assert text.startswith("Onion Board ist schon offen") and "Task-Manager" in text


def test_a_tor_without_bridges_is_said_in_the_apps_language(german):
    from soundboard.online.network import tor
    with pytest.raises(ValueError, match="diese Tor-Version hat keine obfs4-Brücken"):
        tor.bridge_config("obfs4", {})


def test_why_remote_control_is_off_is_said_in_the_apps_language(qapp, german):
    from soundboard.control.api.remote import RemoteControl
    ctl = RemoteControl(lambda *_a: (200, {}))
    assert not ctl.start(70000, "k")
    assert ctl.error == "70000 ist kein gültiger Port, nimm einen von 1024 bis 65535"
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert not ctl.start(port, "k")
    assert ctl.error == f"Port {port} wird schon benutzt, nimm einen anderen"


@pytest.mark.parametrize("sent, said", [
    (True, "● AN: ein Sender läuft, andere hören ihn"),
    (False, "● AN: ein Sender läuft (nur du hörst ihn)")])
def test_the_radio_tabs_tip_is_in_the_apps_language(german, sent, said):
    from soundboard.features.radio.radiopanel import RadioPanel
    assert RadioPanel.live_tip(SimpleNamespace(engine=SimpleNamespace(radio_live=sent))) == said


def test_a_helper_that_ended_is_said_in_the_apps_language_and_logged_in_english(german, caplog):
    from soundboard.speech.realtime.service import ServiceHost
    events, ended = [], threading.Event()

    def on_event(ev):
        events.append(ev)
        if ev["type"] == "stopped":
            ended.set()
    h = ServiceHost([sys.executable, "-c", "import sys; sys.exit(2)"], on_event, name="x")
    with caplog.at_level(logging.WARNING):
        h.start()
        try:
            assert ended.wait(30)
        finally:
            h.stop()
    assert events[-1]["text"] == "x wurde vor dem Verbinden beendet (Code 2)"
    assert "x: x exited before connecting (code 2)" in caplog.text


def test_a_helper_that_cant_start_is_said_in_the_apps_language(german, tmp_path):
    from soundboard.speech.realtime.service import ServiceHost
    with pytest.raises(RuntimeError, match="x konnte nicht starten: "):
        ServiceHost([str(tmp_path / "nothing.exe")], lambda _e: None, name="x").start()


# ------------------------------------------------------------------ the next one
# calls that put their text on the screen
SHOWN_BY = {"setText", "setToolTip", "setTabToolTip", "setPlaceholderText", "setWindowTitle",
            "setAccessibleName", "setAccessibleDescription", "setInformativeText", "QLabel",
            "QPushButton", "QCheckBox", "QRadioButton", "toast", "titled", "say", "warn",
            "information", "question", "critical"}
# sentences that stay English: (file, how it starts) -> why
STAYS_ENGLISH = {
    ("addons/modules.py", "entry file X"): "a mistake in an add-on, for whoever wrote it",
    ("addons/modules.py", "unknown kind X"): "the same",
    ("addons/modules.py", "needs a language code"): "the same",
    ("addons/modules.py", "its voice needs https"): "the same",
}
_SENTENCE = re.compile(r"\b[A-Za-z][a-z']*(?:,? [A-Za-z][a-z']*){2}")


def _texts(node):
    """The bare texts a value can be: a literal, an f-string ("X" for its changing parts),
    either side of an `if` / `or` / `+`. Nothing inside a call: _() is one."""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            yield node.value
    elif isinstance(node, ast.JoinedStr):
        yield "".join(str(v.value) if isinstance(v, ast.Constant) else "X" for v in node.values)
    elif isinstance(node, ast.IfExp):
        yield from _texts(node.body)
        yield from _texts(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for v in node.values:
            yield from _texts(v)
    elif isinstance(node, ast.BinOp):
        yield from _texts(node.left)
        yield from _texts(node.right)


def _bare_sentences(tree):
    """(line, text) of each sentence shown as it's written: given to one of SHOWN_BY, or kept
    as an `error` for the window to show."""
    for n in ast.walk(tree):
        values = []
        if isinstance(n, ast.Call):
            if getattr(n.func, "attr", getattr(n.func, "id", "")) in SHOWN_BY:
                values += n.args
            values += [k.value for k in n.keywords if k.arg == "error"]
        elif isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Attribute) and t.attr == "error" for t in n.targets):
            values.append(n.value)
        for v in values:
            for text in _texts(v):
                if _SENTENCE.search(re.sub(r"<[^<>]*>", " ", text)):
                    yield n.lineno, text


def test_the_scan_finds_a_bare_sentence_and_not_a_wrapped_one():
    found = sorted(_bare_sentences(ast.parse(
        "a.setText('It did not work')\n"
        "a.setText(_('It did not work'))\n"
        "self.error = f'port {p} is taken' if p else _('It did not work')\n"
        "log.warning('It did not work')\n"
        "warn(f'{name} is off: {why}.')\n"
        "a.setStyleSheet('color of the text')\n"
        "Info(error='could not read it')\n")))
    assert [line for line, _text in found] == [1, 3, 5, 7]


def test_every_sentence_put_on_the_screen_is_wrapped_for_translation():
    left, used = [], set()
    for f in sorted((ROOT / "soundboard").rglob("*.py")):
        name = f.relative_to(ROOT / "soundboard").as_posix()
        for line, text in _bare_sentences(ast.parse(f.read_text(encoding="utf-8"))):
            why = next((k for k in STAYS_ENGLISH if k[0] == name and text.startswith(k[1])), None)
            if why is None:
                left.append(f"{name}:{line}: {text[:90]!r}")
            used.add(why)
    assert left == [], ("wrap these in _() and translate them (docs/TRANSLATING.md), or list "
                        "them in STAYS_ENGLISH with the reason:\n" + "\n".join(left))
    assert set(STAYS_ENGLISH) <= used, "gone from the code: take them out of STAYS_ENGLISH"
