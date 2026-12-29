"""What a mic's driver says about its streams (engine/mic/micdriver.py)."""
import struct
import uuid

import pytest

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
