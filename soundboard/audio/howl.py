"""The howl stopper: catches the squeal of a mic hearing its own speakers.

"Hear what they hear" plays your mic back to the headphones output. When that output
is a speaker, the mic picks the speaker up again, and past a certain volume the loop
feeds itself: one note grows until it squeals. Voice chat apps cancel the echo; this
path doesn't, so the engine runs every mic block through a `HowlGuard` while the mic
is played back, and stops playing it back once the guard says it's howling.

A howl looks like nothing else the mic hears: one loud, pure note that keeps exactly
the same pitch, block after block. Talking moves its pitch and spreads its energy over
many harmonics; a whistle or a sung note wobbles. The guard wants all three (loud, one
note holding most of the energy, the same frequency bin) for 0.7 s in a row, or the
mic pinned loud and dense near full scale for 2 s (a loop that saturates instead of ringing).

The guard is C++ (obvoice.cpp's Howl: fixed buffers, one small FFT per hop, no locks);
`HowlGuard` holds one for the engine's mic callback. The mic pump has its own.

`is_speaker` says whether the headphones output is really a speaker, so turning
Hear what they hear on can warn first (the UI asks Windows on a thread).
"""
from __future__ import annotations

from typing import Any

import numpy as np


class HowlGuard:
    """Feed it the mic (mono float32 at `rate`); `feed` returns True once it howls.
    `reset()` after acting on it, or when the playback stops. `nat`: the native engine
    (nativeengine.NativeEngine) whose C++ guard it runs."""

    def __init__(self, nat: Any, rate: int):
        self.rate = int(rate)
        self._lib = nat.hold
        self._h = self._lib.ob_howl_new(self.rate)
        if not self._h:
            raise ValueError(f"no howl guard at {rate} Hz")

    def feed(self, x: np.ndarray) -> bool:
        """Add a block of mic samples; True when the last stretch was a howl."""
        x = np.ascontiguousarray(x, np.float32).ravel()
        return bool(self._lib.ob_howl_feed(self._h, x.ctypes.data, len(x)))

    def reset(self):
        self._lib.ob_howl_reset(self._h)

    def __del__(self):
        h, self._h = getattr(self, "_h", None), None
        if h:
            self._lib.ob_howl_free(h)

SPEAKERS, DISPLAY_AUDIO = 1, 9   # EndpointFormFactor values that play into the room
# Many USB headsets tell Windows they're speakers (form factor 1), so the name has the
# last word: Windows calls them "Headphones (...)" or "Speakers (... Headset)"
EAR_HINTS = ("headphone", "headset", "earphone", "earbud", "buds", "airpods", "hands-free",
             "handsfree", "in-ear")


def is_speaker(name: str | None, form_factors: dict[str, int]) -> bool:
    """Does the output `name` (as PortAudio lists it: MME cuts it at 31 characters)
    play into the room, where the mic can hear it? `form_factors`: from
    appaudio.output_form_factors(). False when it can't tell."""
    if not name:
        return False
    low = name.lower()
    if any(h in low for h in EAR_HINTS):
        return False
    squash = " ".join(low.split())
    for full, ff in form_factors.items():
        f = " ".join(full.lower().split())
        if f == squash or f.startswith(squash) or squash.startswith(f):
            return ff in (SPEAKERS, DISPLAY_AUDIO) and not any(h in f for h in EAR_HINTS)
    return False
