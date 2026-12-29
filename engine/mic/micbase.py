"""The mic effect's names and places: its COM class, the registry keys and effect
slots it uses on a mic, where its files go. Shared by every part of it (directmic.py
has the whole design)."""
from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path

log = logging.getLogger("engine.mic.directmic")   # one log for the whole mic effect

FLAG = "--direct-mic"
CLSID = "{C55E76FE-6667-4828-81FD-05B393FD649E}"   # obmic.cpp CLSID_OnionMic
DEVICE = "Your mic (no cable)"         # the send "device" for the engine
DLL_NAME = "obmic.dll"
EFFECT_VERSION = 6                                  # obmic.cpp EFFECT_VERSION

STATE_KEY = r"SOFTWARE\OnionBoard\MicPlugin"
ENDPOINTS_KEY = STATE_KEY + r"\Endpoints"
# the mics Windows never started the effect on in their endpoint slot (a value per mic):
# beside the notes, which a repair clears while taking the effect off first
STREAM_ONLY_KEY = r"SOFTWARE\OnionBoard\MicStreamOnly"
STARTED_KEY = r"SOFTWARE\OnionBoard\MicStarted"   # the mics the effect was seen to start on
CAPTURE_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
RENDER_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
FX = "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},%d"   # PKEY_FX_* / PKEY_CompositeFX_*
# On a recording device Windows runs the effects in front of each app's stream: SFX (or
# LFX on drivers that only know the old kind), after the device's own EFX if it has one.
# An app asking for a raw stream (Chrome and Edge whenever the mic offers raw, Discord's
# Studio profile) skips SFX/MFX but not EFX, the endpoint's always-on effect: one copy
# for every app recording the mic. So the effect goes in EFX. Some drivers' mics never
# start an effect there, and only those get SFX (micadmin._starts_in_stream_slot).
LFX, GFX, SFX, MFX, EFX = 1, 2, 5, 6, 7
SLOTS_FX = {"sfx": SFX, "lfx": LFX, "efx": EFX}     # where the effect goes on a mic
MODERN = (SFX, MFX, EFX)
LEGACY = (LFX, GFX)
COMPOSITE_SFX = 13                                  # PKEY_CompositeFX_StreamEffectClsid
COMPOSITE_MFX = 14                                  # PKEY_CompositeFX_ModeEffectClsid
COMPOSITE_EFX = 15                                  # PKEY_CompositeFX_EndpointEffectClsid
COMPOSITE = (COMPOSITE_SFX, COMPOSITE_MFX, COMPOSITE_EFX)   # effect lists: a modern driver
ENDPOINT_SLOTS = (EFX, COMPOSITE_EFX)               # raw streams get these too
OUR_SLOTS = (SFX, LFX, COMPOSITE_SFX, EFX, COMPOSITE_EFX)
# Equalizer APO works like this effect: it takes a slot and runs the effect it replaced,
# noted per mic under EAPO_KEY\<endpoint> as "<FX % pid>" (or "!VALUE": none) plus
# PreMixChild / PostMixChild. Put on the mic after this effect, it runs this one: that
# counts as on the mic, and this effect never wraps it back (obmic.cpp EAPO_*).
EAPO_KEY = r"SOFTWARE\EqualizerAPO\Child APOs"
EAPO_CLSIDS = ("{EACD2258-FCAC-4FF4-B36D-419E924A6D79}",   # its pre-mix effect
               "{EC1CC9CE-FAED-4822-828A-82A81A6F018F}")   # its post-mix effect
EAPO_NONE = "!VALUE"
# the effect Clownfish Voice Changer puts on every mic
CLOWNFISH = "{80E0C6D1-9465-43B2-9BD5-27A3A56CF1B3}"
# Microsoft's proxy that only tells apps which effects a Bluetooth headset has itself. It
# can't start as an effect (0x80070057, on every mic seen). A hands-free mic's driver lists
# it as an endpoint effect with no processing modes, so Windows never starts it.
FX_PROXY = "{889C03C8-ABAD-4004-BF0A-BC7BB825E166}"
DISABLE_SYSFX = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5"   # "Audio enhancements: off"
# Which set of effects Windows runs on the mic (its Properties key), chosen with Sound
# settings' "Audio enhancements": the mic's own ("Device Default Effects") or a set that
# replaces them, like Windows' "Voice Clarity". With that one Windows never reads the
# mic's own effect slots, so an effect in them doesn't start.
EFFECT_SET = "{c876062a-a276-4ed6-b15b-3962e69007f8},2"       # the chosen one (may be missing)
EFFECT_SET_NOW = "{c876062a-a276-4ed6-b15b-3962e69007f8},3"   # the one in use (raw bytes)
OWN_EFFECTS = "{00D5B26C-4D0F-4A83-BB69-C2F12DC5FB10}"        # "Device Default Effects"
VOICE_CLARITY = "{348C62B2-0B77-466D-A7DB-E2AB84498212}"
RAW_OFFERED = "{8943b373-388c-4395-b557-bc6dbaffafdb},2"      # RawProcessingSupported (Properties)
MODES_KEY = "{d3993a3f-99c2-4402-b5ec-a92a0367664b},%d"     # PKEY_*_ProcessingModes_...
MODE_DEFAULT = "{C18E2F7E-933D-4965-B7D1-1EEF228D2AF3}"     # AUDIO_SIGNALPROCESSINGMODE_DEFAULT
# The kinds of stream Windows runs an effect in the stream slot for, on a mic whose driver
# lists none. With only the default one, an app that opens the mic as a voice call (what
# voice chats do) or as game chat got the plain mic, on a test PC's virtual mic: the set-up
# said done and nobody heard the sounds. Raw isn't one: Windows never runs it there.
STREAM_MODES = (MODE_DEFAULT,
                "{98951333-B9CD-48B1-A0A3-FF40682D73F7}",    # ..._COMMUNICATIONS
                "{FC1CFC9B-B9D6-4CFA-B5E0-4BB2166878B2}",    # ..._SPEECH
                "{4780004E-7133-41D8-8C74-660DADD2C0EE}")    # ..._MEDIA (game chat)
NAME_DESC = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"       # "Microphone"
NAME_IFACE = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"      # "Realtek Audio"
NAME_ENUM = "{a45c254e-df1c-4efd-8020-67d146a850e0},24"      # "USB", "BTHHFENUM" (Bluetooth)
UNPLUGGED_STATES = (4, 8)   # DEVICE_STATE_NOTPRESENT, _UNPLUGGED (2 is switched off by hand)
_GUID = re.compile(r"\{[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                   r"[0-9a-fA-F]{12}\}")
_CREATE_NO_WINDOW = 0x08000000


_PROGRAM_DATA = "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}"    # FOLDERID_ProgramData
_PROGRAM_FILES = "{905e63b6-c1bf-494e-b29c-65b732d3d21a}"   # FOLDERID_ProgramFiles


_shell = None   # (shell32, ole32), set up once: the mic effect's status is asked
# every few seconds, and each WinDLL made a function class of its own (garbage that
# piled up between the app's full collections)


def known_folder(folder_id: str, default: str) -> Path:
    """A system folder as Windows itself says (SHGetKnownFolderPath), never from an
    environment variable: the admin step and the SYSTEM helper run with what the account
    that started them set, so %ProgramData% could point them at a folder of its own.
    `default` only off Windows, or if Windows can't say."""
    global _shell
    if os.name == "nt":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes
            if _shell is None:
                shell = ctypes.WinDLL("shell32")
                ole = ctypes.WinDLL("ole32")
                shell.SHGetKnownFolderPath.restype = ctypes.HRESULT
                shell.SHGetKnownFolderPath.argtypes = [ctypes.c_char_p, wintypes.DWORD,
                                                       wintypes.HANDLE,
                                                       ctypes.POINTER(ctypes.c_wchar_p)]
                ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
                _shell = (shell, ole)
            shell, ole = _shell
            out = ctypes.c_wchar_p()
            shell.SHGetKnownFolderPath(uuid.UUID(folder_id).bytes_le, 0, None,
                                       ctypes.byref(out))   # (raises on a failed HRESULT)
            try:
                if out.value:
                    return Path(out.value)
            finally:
                ole.CoTaskMemFree(out)
        except (AttributeError, OSError, ValueError):
            logging.getLogger(__name__).warning("Windows didn't say where %s is", folder_id)
    return Path(default)


def program_data() -> Path:
    return known_folder(_PROGRAM_DATA, r"C:\ProgramData")


def program_files() -> Path:
    return known_folder(_PROGRAM_FILES, r"C:\Program Files")


def data_dir() -> Path:
    return program_data() / "OnionBoard" / "MicPlugin"


def ring_path() -> Path:
    return data_dir() / "ring2.bin"   # (ring.bin: the first test build's layout)


def install_dir() -> Path:
    return program_files() / "Onion Board Mic"


def _old_install_dirs() -> list[Path]:
    """Where the first test builds put the effect (removed on install / uninstall)."""
    return [install_dir().parent / "Onion Board Mic Plugin"]


def bundled_dll() -> Path:
    """This app's own copy of the effect: next to the frozen app, or the one
    tools/directmic/build_directmic.py built when run from source."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "directmic" / DLL_NAME
    return Path(__file__).resolve().parents[2] / "build" / "directmic" / DLL_NAME
