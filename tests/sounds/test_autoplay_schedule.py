"""Autoplay time rules work without a window or a running timer."""
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from soundboard.features.autoplay import schedule
from soundboard.features.autoplay.model import Autoplay


@pytest.mark.parametrize("value", ["24:00", "12:60", "bad", None, 12])
def test_bad_clock(value):
    assert schedule.clock(value) is None


@pytest.mark.parametrize("days, times, delay", [
    ([0], ["15:00", "bad", "12:00", "13:00"], timedelta(hours=1)),
    ([0], ["12:00"], timedelta(days=7)),
    ([1], ["00:00"], timedelta(hours=12)),
])
def test_next_occurrence(days, times, delay):
    now = datetime(2024, 1, 1, 12)  # Monday
    a = Autoplay("Test", when="times", days=days, times=times)
    assert schedule.next_time(now, days, times) == a.next_time(now) == now + delay


@pytest.mark.parametrize("days, times", [([], ["12:00"]), ([0], ["bad"])])
def test_no_occurrence_preserves_seconds(days, times):
    now = datetime(2024, 1, 1, 12, 0, 17, 123)
    a = Autoplay("Test", when="times", days=days, times=times)
    assert schedule.next_time(now, days, times) == a.next_time(now) == now + timedelta(days=7)


@pytest.mark.parametrize("hours, allowed", [
    (("12:00", "15:00"), True), (("09:00", "12:00"), False),
    (("22:00", "12:00"), False), (("22:00", "12:01"), True),
    (("09:00", "09:00"), True),
])
def test_hours_boundaries(hours, allowed):
    now = datetime(2024, 1, 1, 12)
    a = Autoplay("Test", rules={"hours": hours})
    assert schedule.in_hours(now, hours) is allowed
    assert a.in_hours(now) is allowed


def test_model_and_schedule_without_qt():
    code = """
import sys
sys.modules["PySide6"] = None
from soundboard.features.autoplay import schedule
from soundboard.features.autoplay.model import Autoplay
from datetime import datetime
a = Autoplay.from_raw({"name": "Morning", "times": ["09:30"], "days": [0]})
assert a.next_time(datetime(2024, 1, 1)) == datetime(2024, 1, 1, 9, 30)
assert a.to_raw()["times"] == ["09:30"]
assert schedule.clock("09:30") == (9, 30)
"""
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
                   check=True, timeout=30)
