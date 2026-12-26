"""The real calls the animal voices play (voicefx.builtin.animals): the meows,
barks, bleats, quacks, oinks and moos (and the Farm voice's cowbell and donkey), and
the Fart and Drum kit voices' farts and drums (voicefx.builtin.syllables).

They're public-domain (CC0) recordings, downloaded from copies on this project's
website (or, when it can't give one, on its GitHub: packs/voice-sounds) the first time a
voice is used and kept in the app's cache: the app ships no audio of its own. Each file
is pinned to its SHA-256 and cut into single calls at the times listed here, so a file
that changed is never used (the voice keeps its made-up call instead, as it does until
the download is in, or offline).

`fetch(kind)` (any thread but the audio one) starts the download in the background;
`state(kinds)` says whether they're all in, still coming, or failed (a voice goes on
only once they're in: features/voice/effects/voicefxtiles.py); `calls(kind)` (any thread, the
audio one too) is the calls once they're ready, or None. The calls are mono float32
at RATE, each at the same loudness (CALL_RMS).
`stretch_later(kind, length)` (not the audio thread) makes them that many times as
long, at the same pitch, in the background; `calls(kind, length)` hands those over
once they're made (the plain ones until then).
"""
from __future__ import annotations

import contextlib
import http.client
import io
import logging
import threading
import time
import urllib.parse
import weakref
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from soundboard.core.diagnostics import errors

log = logging.getLogger(__name__)

RATE = 48000
CALL_RMS = 0.1          # every call made this loud (about -20 dBFS)
FADE_IN_S, FADE_OUT_S = 0.004, 0.04
TIMEOUT_S = 30
FIRST_S = 10            # ...and for a place that isn't the last one there is to ask
RETRY_S = 1.0           # one more try, after this, for a file that failed on the way
MAX_BYTES = 2 << 20     # the most one file may be (they're all under 1.5 MB)


@dataclass(frozen=True)
class Source:
    url: str
    sha256: str
    cuts: tuple[tuple[float, float], ...]   # (start, end) seconds of each call in it


# Byte-for-byte copies on our own site, in a folder per site they came from. The sites'
# own servers can be slow (Freesound's sent a 1.4 MB file in 19 seconds).
_OURS = "https://onionalien.com/voice-sounds/"
_COMMONS = _OURS + "commons/"
_BSB = _OURS + "bigsoundbank/"
_FREESOUND = _OURS + "freesound/"
# The same files in our GitHub repo (packs/voice-sounds), for a network our site can't get
# through to: many of Russia's providers stop everything from its host, Cloudflare, after the
# first 16 KB, so only the smallest files ever came. (BigSoundBank is on Cloudflare too.)
_BACKUP = "https://raw.githubusercontent.com/Onion-Alien/onion-board/main/packs/voice-sounds/"
SOURCES: dict[str, tuple[Source, ...]] = {
    "cat": (
        # Wikimedia Commons, CC0: "Meow of a Siamese cat - freemaster2.wav"
        Source(_COMMONS + "8/81/Meow_of_a_Siamese_cat_-_freemaster2.wav",
               "c5ae80383913b599b697bdb03481807dce908b44497f68583183530c6490f9d4",
               ((0.04, 1.12),)),
        # Wikimedia Commons, CC0: "Black cat sound begging the foods.flac"
        Source(_COMMONS + "7/77/Black_cat_sound_begging_the_foods.flac",
               "4c045e57dc1b8af4fadce9146481f4c5b3b233bcf28d07bf2c567d8dd168739f",
               ((0.02, 0.66), (0.80, 1.56), (2.30, 2.95), (3.43, 3.97), (4.63, 5.40),
                (6.13, 7.08))),
    ),
    "dog": (
        # BigSoundBank #0112 "Barking dog inside", CC0
        Source(_BSB + "0112.ogg",
               "d9779ac6b04dd6d1d7372bb2c9ce1830d5485564749eb03b8c9c25dcdea561ed",
               ((0.06, 0.42), (0.84, 1.22), (1.41, 1.89), (2.07, 2.47), (3.80, 4.19),
                (4.66, 5.07), (6.61, 7.01), (7.51, 7.93), (8.81, 9.21))),
        # BigSoundBank #2954 "Barking dog #2", CC0
        Source(_BSB + "2954.ogg",
               "5663ebf5326cb7f3317ec2bf582e66bd62829491f2eac06f387c1b9356c4df54",
               ((0.05, 0.35), (0.39, 0.66), (2.44, 2.69), (8.02, 8.32), (11.76, 12.00))),
        # BigSoundBank #2955 "Barking dog #3", CC0: one bark (then a long room tail)
        Source(_BSB + "2955.ogg",
               "226a416d51343c71f9ecfc2518720b7cf43a28f8f8616ee730f9aed5b1af886c",
               ((0.02, 0.36),)),
    ),
    "goat": (
        # BigSoundBank #0279 "Bleating goat #1", CC0
        Source(_BSB + "0279.ogg",
               "89a481352ecba48fcfd94e2925758f0a616436f38f83abd3657563067f707c95",
               ((0.24, 0.98),)),
        # BigSoundBank #0280 "Bleating goat #2", CC0
        Source(_BSB + "0280.ogg",
               "bc1f2d566a91c92f0781370b36a8731bca1517d88b5f8e5a29671414e2325ea7",
               ((0.22, 0.86),)),
        # BigSoundBank #0880 "Dwarf goat bleating", CC0
        Source(_BSB + "0880.ogg",
               "c71e6bfe6b2d55879d5b3d0e8ac23ef0cf81370eface6c80b507b023d0362b43",
               ((1.73, 2.32), (3.25, 3.89), (5.03, 5.52), (6.65, 7.26), (8.21, 8.69),
                (10.41, 11.20))),
    ),
    "duck": (
        # BigSoundBank #0276 "Ducks", CC0
        Source(_BSB + "0276.ogg",
               "d0cd046f5b76490884fd17da80c7f12dbf48acf606e712ad754f54d4969b6f42",
               ((0.37, 0.72), (0.78, 1.16), (18.28, 18.46), (18.49, 18.70), (18.73, 18.93),
                (18.96, 19.15), (19.18, 19.37))),
        # Wikimedia Commons, CC0: "Ducks snatching.ogg"
        Source(_COMMONS + "f/f1/Ducks_snatching.ogg",
               "24eefe8a596b6c8a4c99b7942b9a094510df240797278618f9534fca819539ec",
               ((1.43, 1.67), (1.72, 1.95), (1.99, 2.20))),
    ),
    "pig": (
        # Freesound #652361 "Pig grunts.wav" by nomerodin1, CC0 (its preview)
        Source(_FREESOUND + "652/652361_9855978-hq.ogg",
               "8a3347eff6284a7a6560deadd68996a6b217bf11706bd8bb8884abbeaa36c7b5",
               ((2.32, 2.92), (6.95, 7.21), (23.77, 24.23), (27.20, 27.93), (28.13, 28.41))),
        # Freesound #536746 "Pig.ogg" by egomassive, CC0 (its preview)
        Source(_FREESOUND + "536/536746_1415754-hq.ogg",
               "de450f91f1058909c082b36ce7c340151c960a50a3218affb70075b2198493f3",
               ((0.10, 0.32), (0.56, 0.77), (0.94, 1.18))),
        # Freesound #421734 "Pig grunts" by gerainsan, CC0 (its preview)
        Source(_FREESOUND + "421/421734_3577171-hq.ogg",
               "d2b11d833cf19fb1a3712e2d44cee80b65adbad2150299a8c806873ba3eca14e",
               ((8.95, 9.23), (12.08, 12.40))),
    ),
    "sheep": (
        # BigSoundBank #2343, #2344, #2346 to #2349 "Sheep #1" to "#7", CC0: one bleat each
        Source(_BSB + "2343.ogg",
               "88442faf01e307727a6b39ad274fed07be56d1ce52dea299b9d56cf56ec8c405",
               ((0.08, 0.76),)),
        Source(_BSB + "2344.ogg",
               "1ff6674033e9eeba35e67b075c2114459853a8d56f74d17dc69097099fe9d5ce",
               ((0.06, 0.78),)),
        Source(_BSB + "2346.ogg",
               "74515d72d733d6c8f9ab8d087fda80a3a6addf2def9ae3c7684ca5fbb47d17d4",
               ((0.06, 0.76),)),
        Source(_BSB + "2347.ogg",
               "5b22ae7d5be43494794202a95fb8813d376d2336a0a1726615d6effcc0de4772",
               ((0.06, 0.83),)),
        Source(_BSB + "2348.ogg",
               "f43bd3d249687b42d3fd037cb4b17578a12f543f7da8b7733536aca14559bad0",
               ((0.07, 0.81),)),
        Source(_BSB + "2349.ogg",
               "2a6d22b38f24658b0c081b99cf9af3799c4b686c59ff65d8f996b9d5d89eb505",
               ((0.06, 0.84),)),
    ),
    "cow": (
        # BigSoundBank #2382 to #2386 "Cow moos #2" to "#6", CC0: one moo each
        Source(_BSB + "2382.ogg",
               "da8241b7bc3696b808cb352ad2e8d996a4d2c1addbc20865fc3f84bf17e23c1d",
               ((0.80, 2.40),)),
        Source(_BSB + "2383.ogg",
               "31a9633efee6f6ba6c82ea4b847d32a50d168033118bc5db3b4ec4189a65467a",
               ((0.95, 2.66),)),
        Source(_BSB + "2384.ogg",
               "eca42677c4e19c7b5bdbafa0f73826af32bbf04ad309cb3359189a8242e3a91c",
               ((0.81, 2.48),)),
        Source(_BSB + "2385.ogg",
               "b06fb4bbf7076742db6ab8b2d6891a29f0d2b45d8472bec82357f75276103471",
               ((1.48, 3.20),)),
        Source(_BSB + "2386.ogg",
               "e48806d1ddc3858e5856bda3df62dcff9caf1190bb3ad192af3c3ea42ae7c450",
               ((0.44, 2.20),)),
    ),
    # the Farm voice's odd cowbell: Wikimedia Commons, public domain: "Cowbell.ogg"
    "cowbell": (
        Source(_COMMONS + "a/ab/Cowbell.ogg",
               "a888c638bbd2872fb830592faf4e55a834b6d57e1be2b8469546c8f7dadb12a6",
               ((0.00, 0.34), (1.94, 2.32), (2.34, 2.72), (3.98, 4.36), (6.34, 6.72),
                (7.98, 8.40))),
    ),
    # and its odd donkey: BigSoundBank #1549 to #1551 "Donkey, braying #1" to "#3",
    # CC0: a whole hee-haw from each
    "donkey": (
        Source(_BSB + "1549.ogg",
               "749f8b6237d2357ecb9a2e0dea865947fd058ee0062b302df212256c772feb51",
               ((3.46, 7.45),)),
        Source(_BSB + "1550.ogg",
               "e502c4fd73c1bee6e722e362f347a8c3e55034dafccb66908e69b6672b6d0d24",
               ((1.78, 5.60),)),
        Source(_BSB + "1551.ogg",
               "3092e04c514416c0a6d4db8cb698c841b532d3704330c1feca83c63a798fd399",
               ((3.27, 8.30),)),
    ),
    # real farts, CC0: BigSoundBank's "Flatulence #1" to "#4", the rest from
    # Freesound (its preview copies, made from the CC0 uploads named below)
    "fart": (
        Source(_BSB + "0111.ogg",
               "3e0501161f7fad94aca3a9846948706295cb555cff1e1eb6279eb56e2b8fc3d7",
               ((0.0, 1.54),)),
        Source(_BSB + "0240.ogg",
               "0bb93f6948c56f91b6a907c8c877fe72cd98582c44e13e148a5640c4a25b5731",
               ((0.0, 0.38),)),
        Source(_BSB + "0241.ogg",
               "a84d03ca476fd5942b294f01f505859f69a8db5eefd7864eca539bbaf60bb36d",
               ((0.0, 0.23),)),
        Source(_BSB + "1031.ogg",
               "ce8184dfacca397edf836d456df0fb14813891c1f4047f83db38a7ce7a2d7379",
               ((0.11, 1.11),)),
        # Freesound #163386 "Fart 6" (Under7dude)
        Source(_FREESOUND + "163/163386_2943714-hq.ogg",
               "8f6edd945d4ce15947a6de1632264ebe36e299f6f4101b871e8643fe1cfc9bd2",
               ((0.02, 0.62),)),
        # Freesound #183551 "Juicy Fart5" (Zott820)
        Source(_FREESOUND + "183/183551_2558531-hq.ogg",
               "259b4d1325f0fbd60389b45b14fff882a876ec119041258e360b835e94d25854",
               ((0.04, 3.1),)),
        # Freesound #202528 "Farts, loud and flabby x7" (peridactyloptrix)
        Source(_FREESOUND + "202/202528_2737063-hq.ogg",
               "deb09ecea30dcf84f2953077b6131501b4fc680c2423d577c998fe54bab9e007",
               ((0.75, 1.17), (3.19, 3.94), (6.35, 8.12), (8.44, 8.64), (9.19, 9.32),
                (10.61, 12.46), (15.37, 15.87), (15.99, 16.14), (18.54, 19.21),
                (20.83, 21.3))),
        # Freesound #266450 "Chair Fart" (Ezcah)
        Source(_FREESOUND + "266/266450_1900515-hq.ogg",
               "0a83ea3571b1f6ca6e0a62803cb9fdbb9cc966df24e165e65eadb65510511a60",
               ((0.05, 2.69),)),
        # Freesound #610067 "Fart.mp3" (TeddyFerguson)
        Source(_FREESOUND + "610/610067_7376654-hq.ogg",
               "89c829b5f84ede285b4c719c7f265292e61c42adcb3316096b4924a81f3904dd",
               ((0.62, 0.92),)),
        # Freesound #640804 "2 part fart" (DSISStudios)
        Source(_FREESOUND + "640/640804_2628301-hq.ogg",
               "f42fb3c74c673d9e70bd3a075a3d5452e535b8e64faa9ab51497f4c4a02e3c67",
               ((0.0, 0.33), (0.41, 0.61))),
        # Freesound #645339 "Nasty fart" (SamsterBirdies)
        Source(_FREESOUND + "645/645339_5487341-hq.ogg",
               "01a61e387286b7c457d7d4ebb42af676cda9b52c6cf073c5cd144923db6de287",
               ((0.0, 0.53),)),
        # Freesound #732936 "Blubberfreak Fart 23" (Blubberfreak)
        Source(_FREESOUND + "732/732936_15881540-hq.ogg",
               "dbed51553ec22d45f642ca586d5b3fea8420799632768be16525662728ca367d",
               ((0.95, 1.69), (1.93, 2.57))),
        # Freesound #874487 "Fart - Close recording" (Sadiquecat)
        Source(_FREESOUND + "874/874487_5287430-hq.ogg",
               "aaa326536e6db2c31cf3ee6ecd2c6fcaf33d13a02958945ee7bcd719433f94f1",
               ((0.0, 0.19),)),
    ),
    # a real drum kit, CC0: BigSoundBank's recorded kit (snares, closed hi-hats, a 16"
    # crash), and two kicks from Freesound
    "drum-kick": (
        # Freesound #581461 "Fractanimal_Acoustic_Drum_Kit_Kick_7.wav" (johnnydekk)
        Source(_FREESOUND + "581/581461_5790048-hq.ogg",
               "b2f304a57383a89aa81b0c2d9294dd0a99abef5b465834294ea54774e6b72d86",
               ((0.0, 0.4),)),
        # Freesound #860524 "Big Rock Bass Drum 24in One Shot" (lennartgreen)
        Source(_FREESOUND + "860/860524_3661618-hq.ogg",
               "e9c48439aa8d9985c416d5f466a1534f092929fa31cc899bda95ac3633f0762a",
               ((0.0, 0.6),)),
    ),
    "drum-snare": (
        # BigSoundBank #2304, #2308, #2310 "Snare drum #1", "#5", "#7"
        Source(_BSB + "2304.ogg",
               "4bfc9a823faad7b5cbec153af655fba3479bcbe05cdc0f4a978e085bb83a1978",
               ((0.0, 0.4),)),
        Source(_BSB + "2308.ogg",
               "c84d094c1617ab5916c386fa5d181e0c351f26563b0bc73de5d9f84f7f5bf3ad",
               ((0.0, 0.5),)),
        Source(_BSB + "2310.ogg",
               "136212a5d56fcba12605472bc052bfdb66f0c15ef750c33a37c41e1147050438",
               ((0.01, 0.5),)),
    ),
    "drum-hat": (
        # BigSoundBank #2299, #2301 "Hi-hat close #4", "#6"
        Source(_BSB + "2299.ogg",
               "ee571bf9aed41388e80bf9c1045fa491badfee782fe6c6b9a5d1008c451932e3",
               ((0.01, 0.25),)),
        Source(_BSB + "2301.ogg",
               "3e8db91a54bc63486cecc8fb5fd99dc67dd8311ed9dff4ffb809eb64a6110b30",
               ((0.0, 0.22),)),
    ),
    "drum-crash": (
        # BigSoundBank #2311 "Cymbale 16'' #1"
        Source(_BSB + "2311.ogg",
               "962c27f1b121908384cb67fe5792c7f5c98ff2f67c2007113037177ce239ef7d",
               ((0.0, 4.0),)),
    ),
}

_calls: dict[str, tuple[np.ndarray, ...]] = {}
_busy: set[str] = set()
_failed: dict[str, str] = {}   # kind -> why its last fetch got no calls at all
_done: dict[str, int] = {}     # kind -> files finished (read or failed) while it fetches
_lock = threading.Lock()
_users: weakref.WeakSet = weakref.WeakSet()   # live effects that play calls (use)
_chains: weakref.WeakSet = weakref.WeakSet()   # the voice chains (use_chain)
# the calls made longer or shorter: one length a kind (the last one asked for, so a
# dragged slider never piles copies up): {kind: (length, calls)}
_stretched: dict[str, tuple[float, tuple[np.ndarray, ...]]] = {}
_want: dict[str, float] = {}        # the length each kind was last asked for
_stretching: set[str] = set()
STRETCH_STEP = 0.1                  # lengths are made in these steps


def step(length) -> float:
    """A call length as it's made: in STRETCH_STEP steps."""
    return round(round(float(length) / STRETCH_STEP) * STRETCH_STEP, 2)


def calls(kind: str, length: float = 1.0) -> tuple[np.ndarray, ...] | None:
    """The calls for one of SOURCES ("cat", "cow", "fart", "drum-kick" ...), once
    downloaded and cut; None until then.
    With a `length`: made that many times as long, once stretch_later has made them
    (the plain ones until then)."""
    t = step(length)
    if t != 1.0:
        got = _stretched.get(kind)
        if got is not None and got[0] == t:
            return got[1]
    return _calls.get(kind)


def use(effect) -> None:
    """`effect` plays calls (its type's `downloads`): release_unused keeps them while it's
    alive."""
    _users.add(effect)


def use_chain(chain) -> None:
    """`chain` (a VoiceChain) may have a voice on whose effects aren't made yet: they are
    at the mic's first block, on the audio thread, which can't read files. release_unused
    keeps the calls of the voice it's set to (its `calls_wanted`)."""
    _chains.add(chain)


def release_unused() -> int:
    """Let go of the calls no voice that's on plays (Release RAM): read again from the cache on
    disk when a voice that plays them is made (its `prepare` fetches them). How many kinds
    were let go."""
    keep: set[str] = set()
    for e in list(_users):
        keep.update(type(e).downloads(e.p))
    for c in list(_chains):
        keep.update(c.calls_wanted())
    with _lock:
        drop = [k for k in _calls if k not in keep and k not in _busy and k not in _stretching]
        for k in drop:
            del _calls[k]
            _stretched.pop(k, None)
            _done.pop(k, None)
    return len(drop)


def stretch_later(kind: str, length: float):
    """Make `kind`'s calls `length` times as long (same pitch) in the background, as
    soon as they're downloaded."""
    t = step(length)
    if kind not in SOURCES or t == 1.0:
        return
    with _lock:
        _want[kind] = t
        if kind not in _calls or kind in _stretching:
            return            # (the download, or the stretch already going, does it)
        _stretching.add(kind)
    threading.Thread(target=_stretch_all, args=(kind,), name=f"voice-calls-{kind}-length",
                     daemon=True).start()


def _stretch_all(kind: str):
    """Make the length last asked for, then again if another was asked for meanwhile."""
    try:
        while True:
            with _lock:
                t = _want.get(kind, 1.0)
                if t == 1.0 or _stretched.get(kind, (None,))[0] == t:
                    _stretching.discard(kind)
                    return
            _stretched[kind] = (t, tuple(stretch(c, t) for c in _calls[kind]))
    except Exception:
        with _lock:
            _stretching.discard(kind)
        raise


def stretch(x: np.ndarray, length: float) -> np.ndarray:
    """`x` made `length` times as long at the same pitch (WSOLA: 40 ms pieces laid
    half over each other, each taken from near where it should be, at the spot
    that lines up best with how the last one goes on, so the waves join without a
    beat)."""
    if length == 1.0 or len(x) == 0:
        return x
    win = int(0.04 * RATE)
    hop = win // 2
    search = int(0.012 * RATE)
    total = int(len(x) * length)
    src = np.concatenate([x, np.zeros(win + 2 * search, np.float32)])
    out = np.zeros(total + win, np.float32)
    weight = np.zeros(total + win, np.float32)
    w = np.hanning(win).astype(np.float32)
    last = 0
    for k, at in enumerate(range(0, total, hop)):
        want = int(k * hop / length)
        start = min(want, len(src) - win)
        if k:
            nat = src[last + hop:last + 2 * hop]       # how the last piece would go on
            lo, hi = max(0, want - search), min(len(src) - win, want + search)
            if hi > lo:
                start = lo + int(np.argmax(np.correlate(src[lo:hi + hop], nat, "valid")))
        out[at:at + win] += src[start:start + win] * w
        weight[at:at + win] += w
        last = start
    out = out[:total] / np.maximum(weight[:total], 0.05)
    fade = min(int(FADE_OUT_S * RATE), total)
    out[total - fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
    return np.ascontiguousarray(out, np.float32)


def cache_dir() -> Path:
    from soundboard.sounds.paths import CACHE_DIR
    return CACHE_DIR / "voice-calls"


def fetch(kind: str):
    """Get `kind`'s calls ready in the background (once; a failed try is tried
    again the next time the voice is picked)."""
    if kind not in SOURCES:
        return
    with _lock:
        if kind in _calls or kind in _busy:
            return
        _busy.add(kind)
        _failed.pop(kind, None)   # tried again
        _done[kind] = 0
    threading.Thread(target=_load, args=(kind,), name=f"voice-calls-{kind}",
                     daemon=True).start()


READY, LOADING, FAILED = "ready", "loading", "failed"


def state(kinds) -> str:
    """All of `kinds` in (READY), any still coming (LOADING), else FAILED: one of them
    got no calls at all on its last try (fetch tries it again). A kind not fetched yet
    counts as LOADING: fetch it first."""
    kinds = [k for k in kinds if k in SOURCES]
    if all(k in _calls for k in kinds):
        return READY
    if any(k in _busy or (k not in _calls and k not in _failed) for k in kinds):
        return LOADING
    return FAILED


def error(kinds) -> str:
    """Why a kind of `kinds` failed ("" when none did)."""
    return next((_failed[k] for k in kinds if k in _failed and k not in _calls), "")


def progress(kinds) -> float:
    """How much of `kinds` is in, 0 to 1 (by files)."""
    kinds = [k for k in kinds if k in SOURCES]
    total = sum(len(SOURCES[k]) for k in kinds)
    if not total:
        return 1.0
    done = sum(len(SOURCES[k]) if k in _calls else _done.get(k, 0) for k in kinds)
    return min(1.0, done / total)


# why a file couldn't be had that the next one from the same place can't be either: no
# connection, a proxy that's down, a secure connection that's refused or a site that doesn't
# answer. Asking for each of 13 files then took up to 30 seconds a file, and logged each
_ALL_FAIL = frozenset(("offline", "proxy", "tls", "timeout"))
# ...and what asking the same place again can't change ("stalled": it stopped partway, as it
# will again, but a smaller file may still come)
_NO_RETRY = _ALL_FAIL | {"stalled", "changed", "403", "gone"}
_backup_first = False         # our site couldn't give a file and the backup could, this run
_backup: dict[str, str] = {}  # {kind: why our site couldn't give it, but the backup could}


class Changed(RuntimeError):
    """Not the file this version of the app was made with."""


class Stalled(TimeoutError):
    """The file started to come, then nothing more did."""
    dl_why = "stalled"


def _why(ex: BaseException) -> str:
    """Why a file couldn't be used, as one of usagelog.EXTRA's words."""
    from soundboard.online.network import net
    if isinstance(ex, net.FeatureOff):
        return "switched-off"
    if isinstance(ex, Changed):
        return "changed"
    if isinstance(ex, PermissionError):   # (a virus scanner still reading the new file)
        return "no-access"
    if type(ex).__name__ == "LibsndfileError":
        return "damaged"
    if isinstance(getattr(ex, "reason", ex), (ConnectionResetError, ConnectionAbortedError)):
        return "cut-off"   # (it got through: another try can too)
    return errors.download_reason(ex)


def _say(ex: BaseException) -> str:
    """The same in plain words, with what may be behind it."""
    return errors.web_blocked() if _why(ex) in ("tls", "changed") else errors.plain(ex)


def backup_why(kinds) -> str:
    """Why our site couldn't give a kind of `kinds` that the backup could ("" when it did)."""
    return next((_backup[k] for k in kinds if k in _backup), "")


def _places(src: Source) -> list[str]:
    """Where the file is, the one to ask first first."""
    if not src.url.startswith(_OURS):
        return [src.url]
    both = [src.url, _BACKUP + src.url[len(_OURS):]]
    return both[::-1] if _backup_first else both


def _load(kind: str):
    why, word, lost = "", "", 0
    down: dict[str, Exception] = {}   # the places that can't give any file, and why
    unkept: OSError | None = None
    try:
        cut: list[np.ndarray] = []
        for src in SOURCES[kind]:
            try:
                data = _cached(src)
                if data is None:
                    data = _file(src, kind, down)
                    unkept = _keep(src, data) or unkept
                cut += _cut(_read(data), src.cuts)
            except Exception as ex:  # noqa: BLE001 - the others may still do
                why, word = _say(ex), _why(ex)
                lost += 1
            _done[kind] = _done.get(kind, 0) + 1
        if lost:   # (once for them all, not once a file)
            log.log(logging.INFO if word == "switched-off" else logging.WARNING,
                    "%s sounds: %d of %d files couldn't be used: %s", kind, lost,
                    len(SOURCES[kind]), why, extra={"why": word})
        if unkept is not None:
            log.warning("%s sounds: not kept for next time: %s", kind, errors.plain(unkept),
                        extra={"why": _why(unkept)})
        if cut:
            _calls[kind] = tuple(cut)   # one write: the audio thread sees all or none
            log.info("%s sounds ready: %d calls", kind, len(cut))
    except Exception as ex:  # noqa: BLE001 - said as the voice's failure, not lost
        why = errors.plain(ex)
        raise
    finally:
        with _lock:
            if kind not in _calls:
                _failed[kind] = why or "no sounds in the files"
            _busy.discard(kind)
    if kind in _calls and kind in _want:      # a length was asked for while it came
        stretch_later(kind, _want[kind])


def _path(src: Source) -> Path:
    return cache_dir() / (src.sha256[:16] + Path(src.url).suffix)


def _cached(src: Source) -> bytes | None:
    """The source's file from the cache; None when it isn't there, or isn't whole (it's
    downloaded again then)."""
    import hashlib
    try:
        data = _path(src).read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == src.sha256 else None


def _keep(src: Source, data: bytes) -> OSError | None:
    """Put the file in the cache for next time. What stopped it, if something did (a full
    disk, a virus scanner holding the new file): the voice works without."""
    dest = _path(src)
    tmp = dest.with_name(dest.name + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        tmp.replace(dest)
    except OSError as ex:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return ex
    return None


def _file(src: Source, kind: str, down: dict[str, Exception]) -> bytes:
    """The source's file, downloaded and checked: from our site, else the backup, and once
    more round when it only failed on the way (a connection cut off)."""
    global _backup_first
    places = _places(src)
    failed: Exception | None = next(reversed(down.values()), None)
    ours = ""   # why our site couldn't
    for again in (False, True):
        retry = False
        for url in places:
            site = urllib.parse.urlsplit(url).netloc
            if site in down:
                continue
            try:
                data = _download(url, src.sha256, TIMEOUT_S if url == places[-1] else FIRST_S)
            except Exception as ex:  # noqa: BLE001 - the next place may do, or raised
                failed, word = ex, _why(ex)
                if word == "switched-off":   # (it won't be for the next file either)
                    down.update((urllib.parse.urlsplit(p).netloc, ex) for p in places)
                    raise
                log.info("%s failed (%s): %s", url, word, errors.plain(ex))
                if word in _ALL_FAIL:
                    down[site] = ex
                if url == src.url:
                    ours = word
                retry = retry or word not in _NO_RETRY
            else:
                if url != src.url and ours:
                    _backup_first = True
                    _backup.setdefault(kind, ours)
                return data
        if again or not retry:
            break
        time.sleep(RETRY_S)
    assert failed is not None   # (every place was tried, or is in `down`)
    raise failed


def _download(url: str, sha256: str, timeout: float) -> bytes:
    from soundboard.online.network import net
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "OnionBoard"})
    out = io.BytesIO()
    with net.urlopen(req, timeout=timeout, feature="voices") as r:
        try:
            got = net.read_capped(r, out, MAX_BYTES)
        except TimeoutError as ex:
            raise Stalled(*ex.args) from ex
        missing = net.content_length(r.headers) - out.tell()
    if missing > 0:   # (a connection closed early reads as the end of the file)
        raise http.client.IncompleteRead(b"", missing)
    if got != sha256:
        raise Changed("the file has changed since this version of the app was made")
    return out.getvalue()


def _read(data: bytes) -> np.ndarray:
    """The file as mono float32 at RATE."""
    import soundfile
    x, rate = soundfile.read(io.BytesIO(data), dtype="float32", always_2d=True)
    x = x.mean(axis=1)
    if rate != RATE:
        import soxr
        x = soxr.resample(x, rate, RATE)
    return np.ascontiguousarray(x, np.float32)


def _cut(x: np.ndarray, cuts) -> list[np.ndarray]:
    """Each call cut out, faded in and out, and made CALL_RMS loud."""
    out = []
    fin, fout = int(FADE_IN_S * RATE), int(FADE_OUT_S * RATE)
    for a, b in cuts:
        c = x[int(a * RATE):int(b * RATE)].copy()
        if len(c) < fin + fout:
            continue
        c -= c.mean()
        c[:fin] *= np.linspace(0, 1, fin, dtype=np.float32)
        c[-fout:] *= np.linspace(1, 0, fout, dtype=np.float32)
        rms = float(np.sqrt(np.mean(c * c)))
        if rms > 1e-5:
            c *= np.float32(CALL_RMS / rms)
            peak = float(np.max(np.abs(c)))
            if peak > 0.95:          # a spiky one: its peak kept under full scale
                c *= np.float32(0.95 / peak)
            out.append(c)
    return out
