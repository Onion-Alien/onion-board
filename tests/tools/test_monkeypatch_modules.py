"""conftest's patching of modules that hand out names they don't hold themselves."""
import sys
import types

import pytest


@pytest.mark.parametrize("dotted", [False, True])
def test_undoing_a_patch_puts_a_handed_out_name_back(monkeypatch, dotted):
    """pytest 9.2 deleted it instead, and a module that can't hand it out twice (engine.py's
    parts) had lost it for every later test."""
    mod = types.ModuleType("ob_handing_out")
    mod.__getattr__ = {"WAIT_S": 5}.__getitem__
    monkeypatch.setitem(sys.modules, "ob_handing_out", mod)
    with pytest.MonkeyPatch.context() as m:
        if dotted:
            m.setattr("ob_handing_out.WAIT_S", 1)
        else:
            m.setattr(mod, "WAIT_S", 1)
        assert mod.WAIT_S == 1
    assert vars(mod)["WAIT_S"] == 5


def test_a_name_the_module_never_had_goes_again():
    mod = types.ModuleType("ob_empty")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mod, "NEW", 1, raising=False)
        assert mod.NEW == 1
    assert not hasattr(mod, "NEW")
