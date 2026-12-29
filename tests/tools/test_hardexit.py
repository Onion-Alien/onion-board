"""A worker told to end is gone, whatever its other threads hold (tests/hardexit.py)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent.parent

# the main thread holds Windows' loader lock (as in the middle of loading a DLL) and Python's
# lock (PyDLL keeps it during the call), for longer than the test waits
STUCK = """
import ctypes, faulthandler, os, sys, threading, time
sys.path.insert(0, sys.argv[1])
import hardexit
hardexit.AFTER_S = 0.5
nt, k32 = ctypes.PyDLL("ntdll"), ctypes.PyDLL("kernel32")
def hold(ms):
    nt.LdrLockLoaderLock(0, ctypes.byref(ctypes.c_ulong()), ctypes.byref(ctypes.c_size_t()))
    k32.Sleep(ms)
"""


def _ends(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", STUCK + code, str(TESTS)], timeout=30,
                          capture_output=True, text=True, env=dict(os.environ))


@pytest.mark.windows
def test_a_test_over_the_limit_ends_its_worker():
    """The exit faulthandler does by itself waited for the loader lock for good: main's run
    stood still until its 20 minutes were up."""
    r = _ends("hardexit.install()\n"
              "faulthandler.dump_traceback_later(1, exit=True)\n"
              "time.sleep(0.3)\nhold(120_000)")
    assert r.returncode & 0xFF == 1 and "Timeout (0:00:01)!" in r.stderr
    assert "in hold" in r.stderr


@pytest.mark.windows
def test_a_worker_whose_run_is_gone_ends():
    r = _ends("threading.Thread(target=lambda: (time.sleep(1), hardexit.now(1))).start()\n"
              "k32 = ctypes.WinDLL('kernel32')\nhold(120_000)")
    assert r.returncode == 1


@pytest.mark.windows
def test_a_test_that_ends_in_time_ends_nothing():
    r = _ends("hardexit.install()\n"
              "for _ in range(3):\n"
              "    faulthandler.dump_traceback_later(0.3, exit=True)\n"
              "    faulthandler.cancel_dump_traceback_later()\n"
              "time.sleep(1.5)\nprint('still here')")
    assert r.returncode == 0 and "still here" in r.stdout and "Timeout" not in r.stderr
