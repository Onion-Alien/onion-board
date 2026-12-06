"""soundboard.win.covered: anything it can't tell counts as not covered."""
import sys

import pytest

from soundboard.win import covered


def test_no_window_or_a_closed_one_is_never_covered():
    assert covered.covered(0) is False
    assert covered.covered(0x7FFF0001) is False   # no such window


def test_not_on_windows_nothing_is_covered(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert covered.covered(1234) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own windows")
def test_the_window_in_front_doesnt_cover_itself():
    u, _d, _l = covered._load()
    front = u.GetForegroundWindow()
    if not front:
        pytest.skip("no window in front (a service desktop)")
    assert covered.covered(front) is False
