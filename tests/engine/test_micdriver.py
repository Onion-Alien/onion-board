"""What a mic's driver says about its streams (engine/mic/micdriver.py)."""
import struct
import threading
import time
import uuid

import pytest

from engine.mic import directmic as dm
from engine.mic import micdriver as md

RAW = "{9E90EA20-B493-4FD1-A1A8-7E1361A956CF}"


def _pins(monkeypatch, pins):
    """A driver with `pins`: (data flow, communication, kinds of stream or error)."""
    class Filter:
        def __init__(self, path):
            pass

        def number(self, prop, pin):
            return len(pins) if prop == md._CTYPES else pins[pin][0 if prop == md._DATAFLOW else 1]

        def get(self, prop_set, prop, pin):
            got = pins[pin][2]
            if isinstance(got, int):
                return b"", got
            return (struct.pack("<2I", 8 + 16 * len(got), len(got))
                    + b"".join(uuid.UUID(g).bytes_le for g in got)), 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass
    monkeypatch.setattr(md, "_Filter", Filter)


@pytest.mark.parametrize("pins, want", [
    ([(2, 1, 1170), (1, 0, 1170)], []),           # doesn't know the question: old-style
    ([(2, 1, [RAW]), (1, 0, 1170)], [RAW]),       # (the side facing the device isn't asked)
    ([(2, 1, 1170), (2, 3, [RAW])], [RAW]),
    ([(2, 1, 5)], None),                          # refused: that says nothing
    ([(1, 1, 1170)], None), ([], None)])          # nothing here records
def test_modes(monkeypatch, pins, want):
    _pins(monkeypatch, pins)
    assert md._ask(["a filter"]) == want


def test_an_answer_is_kept_and_a_failure_is_none(monkeypatch):
    monkeypatch.setattr(md, "_kept", {})
    asked = []
    monkeypatch.setattr(md, "_filters", lambda guid: asked.append(guid) or 1 / 0)
    assert md.modes("{G}") is None and not md.old_style("{g}")
    assert asked == ["{g}"]


@pytest.fixture
def stuck(monkeypatch):
    """A driver that doesn't answer until `answer` is set; `asked`: each question put to it."""
    class Stuck:
        answer, asked = threading.Event(), []
    monkeypatch.setattr(md, "_kept", {})
    monkeypatch.setattr(md, "KEEP_S", 0.0)   # (an answer is old at once: each look may ask)
    monkeypatch.setattr(md, "_filters", lambda guid: Stuck.asked.append(guid) or
                        Stuck.answer.wait(20) and [])
    monkeypatch.setattr(md, "_ask", lambda paths: [])
    yield Stuck
    Stuck.answer.set()


def test_the_window_never_waits_for_a_driver(monkeypatch, stuck):
    """status()'s first answer is worked out on the window's own thread: a driver that
    never answers stopped it for ANSWER_S."""
    monkeypatch.setattr(dm, "_status", lambda mic: "outdated" if md.old_style("{G}") else "ready")
    dm.forget_status()
    t = time.monotonic()
    assert dm.status("A mic") == "ready"
    assert time.monotonic() - t < md.ANSWER_S / 2
    dm.forget_status()


def test_a_driver_that_never_answers_is_asked_once(monkeypatch, stuck):
    """Each look after KEEP_S left one more stuck thread, and waited all over again."""
    monkeypatch.setattr(md, "ANSWER_S", 0.2)
    assert [md.modes("{G}") for _ in range(4)] == [None] * 4
    assert stuck.asked == ["{g}"]
    monkeypatch.setattr(md, "KEEP_S", 600.0)
    answered = md._out["{g}"][1]   # it answers after all: kept, and nothing is out any more
    stuck.answer.set()
    assert answered.wait(10) and md.old_style("{G}") and "{g}" not in md._out
