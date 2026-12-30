"""The performance suite's board plays on real native lanes (miniaudio's null device). Its
stand-in for the engine's open() once fell behind the real one: every output stayed closed,
nothing was mixed, and the run still passed with numbers that were too low."""
import sys
from types import SimpleNamespace

import pytest

from engine.playback.nativeengine import LANES
from tools.perf import child_board, runner


@pytest.mark.skipif(sys.platform != "win32", reason="the suite measures Windows processes")
def test_the_measured_board_starts_with_its_outputs_open(tmp_path):
    args = runner.parse_args([])
    tier = {"sounds": 1, "secs": 0.2, "leak_iterations": 1, "timeout_s": 90}
    run, info = runner.board_run("board", tmp_path, args, tier, 1e9, ["idle_front"])
    log = run.log.read_text(encoding="utf-8", errors="replace")[-3000:]
    assert "idle_front" in run.scenarios, (info["errors"], log)
    assert set(child_board.OUTPUTS) <= set(run.scenarios["idle_front"]["outputs_open"]), log
    assert not [e for e in info["errors"] if "outputs not open" in e], log


def _engine(*lanes):
    nat = SimpleNamespace(is_open=lambda k: k in lanes, alive=lambda k: k in lanes)
    return SimpleNamespace(native=nat, errors={"mon": "won't open"})


def test_a_closed_output_is_a_problem_of_the_run():
    assert child_board.closed_problem(_engine(LANES["main"], LANES["mon"])) is None
    said = child_board.closed_problem(_engine(LANES["main"]))
    assert said and "mon" in said and "won't open" in said
    assert child_board.closed_problem(SimpleNamespace(native=None, errors={}))
