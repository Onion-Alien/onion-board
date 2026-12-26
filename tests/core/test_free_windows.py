"""The tests' own clean-up (tests/leftovers.py): a window that can't be closed is deleted all
the same, and so are the others. A main window left half deleted failed 38 later tests."""
import pytest
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

import leftovers


class WontClose(QWidget):
    def closeEvent(self, ev):   # noqa: N802 - Qt API
        raise TypeError("closing failed")


@pytest.mark.parametrize("at", [0, 1, 2])
def test_a_window_that_fails_to_close_is_deleted_with_the_rest(qapp, at):
    windows = [QWidget(), QWidget()]
    windows.insert(at, WontClose())
    with pytest.raises(TypeError, match="closing failed"):
        leftovers.free_windows(windows)
    assert not any(isValid(w) for w in windows)


def test_one_already_gone_is_passed_over(qapp):
    gone, other = QWidget(), QWidget()
    leftovers.free_windows([gone])
    leftovers.free_windows([gone, other])
    assert not isValid(other)
