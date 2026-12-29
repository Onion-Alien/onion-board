"""A download's temp folder is deleted on a worker: on a slow drive it took 7 seconds,
and the window stood still for as long."""
import shutil
import tempfile
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from soundboard.features.sounds import linkbar, tempdrop
from soundboard.features.sounds.imports import packdownloads
from soundboard.online.youtube import ytsites
from soundboard.sounds.library import Config

URL = "https://www.youtube.com/watch?v=abc"
OTHER = "https://www.youtube.com/watch?v=other"
AUDIO = np.zeros((480, 2), np.int16)


def _until(fn, secs=10.0):
    end = time.monotonic() + secs
    while not fn() and time.monotonic() < end:
        time.sleep(0.01)
    return fn()


@pytest.fixture(autouse=True)
def nothing_left_over():
    yield
    assert _until(lambda: tempdrop._job is None)
    tempdrop._stuck.clear()


@pytest.fixture
def slow_drive(monkeypatch):
    """Deleting a folder takes until the gate opens (3 s at most, so code that deletes on
    the window's thread fails instead of hanging). `on`: the threads that deleted."""
    gate, on, real = threading.Event(), [], shutil.rmtree

    def rmtree(path, *a, **k):
        on.append(threading.current_thread())
        gate.wait(3)
        real(path, *a, **k)
    monkeypatch.setattr(shutil, "rmtree", rmtree)
    yield types.SimpleNamespace(gate=gate, on=on)
    gate.set()


def _download(prefix=ytsites.TEMP_PREFIX) -> Path:
    path = ytsites.temp_folder(prefix) / "a.m4a"
    path.write_bytes(b"x")
    return path


def _bar():
    eng = types.SimpleNamespace(play=lambda *a, **k: object(), stop=lambda sid: None,
                                playing=dict)
    bar = linkbar.LinkBar(engine=eng, cfg=Config(), color_for=lambda: "#fff", known_for=dict)
    bar.set_text(URL)
    return bar


def _another_link(bar, path):
    bar._got = (URL, path, AUDIO, 1.0)
    bar.open(OTHER, "Other")


def _closing(bar, path):
    bar._got = (URL, path, AUDIO, 1.0)
    bar.shutdown()


def _play_after_another(bar, path):
    bar._got = (OTHER, path, AUDIO, 1.0)
    bar._work = lambda *a: None
    bar._start("play")


def _cancelled(bar, path):
    bar._dropped.add(7)
    bar._on_msg("play", URL, (path, AUDIO, 1.0), 7)


def _another_card_showing(bar, path):
    bar._busy = "play"
    bar._on_msg("play", OTHER, (path, AUDIO, 1.0))


@pytest.mark.parametrize("does", [_another_link, _closing, _play_after_another, _cancelled,
                                  _another_card_showing])
def test_a_slow_delete_never_holds_the_window(qapp, slow_drive, does):
    bar, path = _bar(), _download()
    does(bar, path)
    assert not slow_drive.gate.is_set() and path.exists()   # back already, still deleting
    assert _until(lambda: slow_drive.on)
    assert threading.main_thread() not in slow_drive.on
    new = _download()   # one that comes meanwhile has a folder of its own
    slow_drive.gate.set()
    assert _until(lambda: not path.parent.exists())
    assert new.exists()


def test_a_free_packs_folder_goes_off_the_window_too(qapp, slow_drive):
    d = packdownloads.Downloads()
    p = types.SimpleNamespace(id="p", name="P")
    path = _download(tempdrop.PACK_PREFIX)
    d._some["p"] = (lambda *a: None, path.parent)
    d._on_fetched(p, None, "offline", 0)
    assert path.exists()
    assert _until(lambda: slow_drive.on)
    assert threading.main_thread() not in slow_drive.on
    slow_drive.gate.set()
    assert _until(lambda: not path.parent.exists())


def test_only_our_own_folder_in_the_temp_folder_is_deleted(tmp_path):
    temp = Path(tempfile.gettempdir())
    others = temp / "someone-elses"
    deeper = temp / "someone-elses" / "sb-ytdl-1-abc"
    outside = tmp_path / "sb-ytdl-1-abc"
    deeper.mkdir(parents=True)
    outside.mkdir()
    for folder in (others, deeper, outside, temp):
        tempdrop.drop(folder)
    assert _until(lambda: tempdrop._job is None)
    assert deeper.exists() and outside.exists() and not tempdrop._stuck


def test_a_folder_in_use_goes_with_the_next_one(monkeypatch):
    """Its file is still open in the player or a scanner: not left behind for good."""
    held, free, real = _download(), _download(), shutil.rmtree
    in_use = {held.parent.resolve()}
    monkeypatch.setattr(shutil, "rmtree", lambda path, *a, **k: (
        None if Path(path) in in_use else real(path, *a, **k)))
    tempdrop.drop(held.parent)
    assert _until(lambda: tempdrop._job is None) and held.exists()
    in_use.clear()
    tempdrop.drop(free.parent)
    assert _until(lambda: tempdrop._job is None)
    assert not held.parent.exists() and not free.parent.exists()
