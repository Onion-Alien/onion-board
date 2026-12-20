"""The built app's stand-in for scipy.special (build.ps1's --runtime-hook: runs first).

The app doesn't use scipy; scipy.fft and scipy.ndimage ship for the Onion Watch add-on
(see build.ps1). Both import scipy.special as they load, for four small functions, and
that brings scipy.linalg and a second 20 MB copy of OpenBLAS: 11 MB of the installer for
code nobody runs. So the build leaves both packages out and this takes their place:

- cosdg and sindg (scipy.ndimage.rotate): here, with numpy
- loggamma and poch (scipy.fft.fht, the Hankel transform): not in the app, and they say so

Only a module object is made at start-up: numpy loads with the first call.
"""
import sys
import types


def _degrees(fn: str):
    def f(x):
        import numpy as np
        # (exact at the quarter turns, as scipy's are: cos(90°) is 0, not 6e-17)
        x = np.remainder(np.asarray(x, np.float64), 360.0)
        quarter = {"cos": (1.0, 0.0, -1.0, 0.0), "sin": (0.0, 1.0, 0.0, -1.0)}[fn]
        y = getattr(np, fn)(np.deg2rad(x))
        for k, v in enumerate(quarter):
            y = np.where(x == 90.0 * k, v, y)
        return y[()]
    return f


def _missing(name: str):
    def f(*_a, **_k):
        raise NotImplementedError(f"scipy.special.{name} isn't in the built Onion Board")
    return f


def install() -> types.ModuleType:
    m = types.ModuleType("scipy.special", __doc__)
    m.cosdg, m.sindg = _degrees("cos"), _degrees("sin")
    m.loggamma, m.poch = _missing("loggamma"), _missing("poch")
    sys.modules["scipy.special"] = m
    return m


install()
