"""Windows' own file window (IFileDialog), run on the thread that asks: never the UI's.
What it shows and gives back is what QFileDialog's does; ui/kit/dialogs/filewindow.py, the
only one to use this, says why that isn't used."""
from __future__ import annotations

import ctypes
import logging
import os
import re
import tempfile
from collections.abc import Callable
from ctypes import POINTER, byref, c_int, c_ulong, c_void_p, c_wchar_p
from pathlib import Path
from typing import Literal

from engine.capture.appcom import CLSCTX_ALL, GUID, Com, ComError

log = logging.getLogger(__name__)

Kind = Literal["file", "files", "save", "folder"]

CLSID_OPEN = GUID.of("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
CLSID_SAVE = GUID.of("C0B4E2F3-BA21-4773-8DBA-335EC946EB8B")
IID_OPEN = GUID.of("D57C7288-D4AD-4768-BE02-9D969532D960")
IID_SAVE = GUID.of("84BCCD23-5FDE-4CDB-AEA4-AF64B83D78AB")
IID_ITEM = GUID.of("43826D1E-E718-42EE-BC55-A1E261C37BFE")
IID_ITEM2 = GUID.of("7E9FB0D3-919F-4307-AB2E-9B1860310C93")
BHID_STREAM = GUID.of("1CEBB3AB-7C10-499A-A417-92CA16C4CB83")
IID_STREAM = GUID.of("0000000C-0000-0000-C000-000000000046")
# the calls' places in IFileDialog, IFileOpenDialog, IShellItemArray, IShellItem,
# IStream, IShellItem2
SHOW, SET_TYPES, SET_OPTIONS, SET_FOLDER, SET_NAME, SET_TITLE, RESULT, SET_EXT = (
    3, 4, 9, 12, 15, 17, 20, 22)
RESULTS, COUNT, ITEM_AT, BIND, DISPLAY_NAME, COPY_TO, STRING = 27, 7, 8, 3, 5, 7, 16
FOS = {"file": 0x1800, "files": 0x1A00,    # the path and the file must exist, (several)
       "save": 0x8802, "folder": 0x1860}   # path, writable, asks to overwrite / real folders
FOS_SHOW_HIDDEN = 0x10000000
NAME_PATH, NAME_SHOWN, NAME_INSIDE = 0x80058000, 0, 0x80018001
CANCELLED = 0x800704C7
STA, STGM_WRITE_NEW = 2, 0x1001
FROM_ADDRESS = 0x6   # the file an address is in, without keeping it loaded


class _Key(ctypes.Structure):
    _fields_ = [("set", GUID), ("id", c_ulong)]


FILE_NAME = _Key(GUID.of("41CF5AE0-F75A-4806-BD87-59C7D9248EB9"), 100)   # System.FileName


class _Type(ctypes.Structure):
    _fields_ = [("name", c_wchar_p), ("spec", c_wchar_p)]


def file_types(patterns: str) -> list[tuple[str, str]]:
    """`Sounds (*.mp3 *.wav);;All files (*)` as Windows wants it: what's shown, `*.mp3;*.wav`."""
    out = []
    for one in filter(None, patterns.split(";;")):
        m = re.search(r"\(([^()]*)\)[^()]*$", one)
        spec = ";".join(re.split(r"[;\s]+", (m.group(1) if m else one).strip())) or "*"
        shown = one if spec.startswith("*.") or not m else one[:m.start()].rstrip()
        out.append((shown, spec))
    return out


def ask(kind: Kind, owner: int = 0, title: str = "", folder: str = "", name: str = "",
        patterns: str = "", replaced: Callable[[], None] = lambda: None) -> list[str]:
    """What was picked ([]: nothing), after the window closed. `owner`: the window it's
    over, switched off meanwhile. `replaced` is called before it opens when it won't be
    Windows' own (_is_windows)."""
    ole = ctypes.WinDLL("ole32")
    ole.CoInitializeEx.argtypes, ole.CoInitializeEx.restype = (c_void_p, c_ulong), ctypes.c_long
    ole.CoCreateInstance.argtypes = (c_void_p, c_void_p, c_ulong, c_void_p, c_void_p)
    ole.CoTaskMemFree.argtypes, ole.CoTaskMemFree.restype = (c_void_p,), None
    started = ole.CoInitializeEx(None, STA) >= 0
    try:
        ptr = c_void_p()
        save = kind == "save"
        hr = ole.CoCreateInstance(byref(CLSID_SAVE if save else CLSID_OPEN), None, CLSCTX_ALL,
                                  byref(IID_SAVE if save else IID_OPEN), byref(ptr))
        if hr < 0:
            raise ComError(hr, "IFileDialog")
        with Com(ptr.value) as dlg:
            if not _is_windows(dlg):
                replaced()
            dlg.call(SET_OPTIONS, (c_ulong,), FOS[kind] | (FOS_SHOW_HIDDEN if _hidden() else 0))
            dlg.call(SET_TITLE, (c_wchar_p,), title)
            if types := file_types(patterns):
                arr = (_Type * len(types))(*types)
                dlg.call(SET_TYPES, (c_ulong, c_void_p), len(types), arr)
                first = re.match(r"\*\.(\w+)", types[0][1])
                if save and first:
                    dlg.call(SET_EXT, (c_wchar_p,), first.group(1))
            if folder:
                _open_at(dlg, folder)
            if name:
                dlg.call(SET_NAME, (c_wchar_p,), name)
            try:
                dlg.call(SHOW, (c_void_p,), owner or None)
            except ComError as e:
                if e.hr == CANCELLED:
                    return []
                raise
            return _picked(dlg, kind, ole)
    finally:
        if started:
            ole.CoUninitialize()


def _is_windows(dlg: Com) -> bool:
    """The code behind it is in Windows' own comdlg32.dll. A file manager can put itself in
    its place for the whole PC: then a window of that program opens, not one of ours."""
    k32 = ctypes.WinDLL("kernel32")
    k32.GetModuleHandleExW.argtypes = (c_ulong, c_void_p, c_void_p)
    k32.GetModuleFileNameW.argtypes = (c_void_p, c_wchar_p, c_ulong)
    module, path = c_void_p(), ctypes.create_unicode_buffer(1024)
    assert dlg.ptr, "the interface was released"
    calls = ctypes.cast(dlg.ptr, POINTER(c_void_p))[0]
    if (not k32.GetModuleHandleExW(FROM_ADDRESS, calls, byref(module))
            or not k32.GetModuleFileNameW(module, path, len(path))):
        return False
    return Path(path.value).name.lower() == "comdlg32.dll"


def _hidden() -> bool:
    """Explorer is set to show hidden files: so does this."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows"
                            r"\CurrentVersion\Explorer\Advanced") as key:
            return winreg.QueryValueEx(key, "Hidden")[0] == 1
    except OSError:
        return False


def _open_at(dlg: Com, folder: str) -> None:
    parse = ctypes.WinDLL("shell32").SHCreateItemFromParsingName
    parse.argtypes, parse.restype = (c_wchar_p, c_void_p, c_void_p, c_void_p), ctypes.c_long
    ptr = c_void_p()
    if parse(os.path.normpath(folder), None, byref(IID_ITEM), byref(ptr)) >= 0 and ptr.value:
        with Com(ptr.value) as item:   # (a folder that's gone: Windows picks one)
            dlg.call(SET_FOLDER, (c_void_p,), item.ptr)


def _picked(dlg: Com, kind: Kind, ole) -> list[str]:
    ptr = c_void_p()
    if kind == "save":
        dlg.call(RESULT, (POINTER(c_void_p),), byref(ptr))
        with Com(ptr.value) as item:
            return [_path(item, ole)]
    dlg.call(RESULTS, (POINTER(c_void_p),), byref(ptr))
    out = []
    with Com(ptr.value) as items:
        n = c_ulong()
        items.call(COUNT, (POINTER(c_ulong),), byref(n))
        for i in range(n.value):
            one = c_void_p()
            items.call(ITEM_AT, (c_ulong, POINTER(c_void_p)), i, byref(one))
            with Com(one.value) as item:
                out.append(_path(item, ole))
    return out


def _name(item: Com, what: int, ole) -> str:
    ptr = c_void_p()
    item.call(DISPLAY_NAME, (c_int, POINTER(c_void_p)), ctypes.c_int(what).value, byref(ptr))
    try:
        return ctypes.wstring_at(ptr.value) if ptr.value else ""
    finally:
        ole.CoTaskMemFree(ptr)


def _file_name(item: Com, ole) -> str:
    """Its name with its extension, which the name shown is without on most PCs (Explorer
    hides them unless told not to)."""
    shown = _name(item, NAME_SHOWN, ole)
    ptr = c_void_p()
    try:
        inside = _name(item, NAME_INSIDE, ole)   # in a zip: the whole name
        if inside.startswith(shown):
            return inside
        with item.qi(IID_ITEM2) as two:   # on a phone that one is a number
            two.call(STRING, (c_void_p, POINTER(c_void_p)), byref(FILE_NAME), byref(ptr))
        return (ctypes.wstring_at(ptr.value) if ptr.value else "") or shown
    except ComError:
        return shown
    finally:
        ole.CoTaskMemFree(ptr)


def _path(item: Com, ole) -> str:
    """The item's path, with / as Qt gives them. One that has none (on a phone, inside a
    zip) is copied to the temporary folder first."""
    try:
        path = _name(item, NAME_PATH, ole)
    except ComError:
        path = _copied(item, _file_name(item, ole))
    return path.replace("\\", "/")


def _copied(item: Com, name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "file"
    path = str(Path(tempfile.mkdtemp(prefix="onionboard-picked-")) / name)
    make = ctypes.WinDLL("shlwapi").SHCreateStreamOnFileW
    make.argtypes, make.restype = (c_wchar_p, c_ulong, c_void_p), ctypes.c_long
    src, dst = c_void_p(), c_void_p()
    item.call(BIND, (c_void_p, c_void_p, c_void_p, POINTER(c_void_p)), None,
              byref(BHID_STREAM), byref(IID_STREAM), byref(src))
    with Com(src.value) as a:
        hr = make(path, STGM_WRITE_NEW, byref(dst))
        if hr < 0:
            raise ComError(hr, "SHCreateStreamOnFile")
        with Com(dst.value) as b:
            a.call(COPY_TO, (c_void_p, ctypes.c_ulonglong, c_void_p, c_void_p),
                   b.ptr, 0x7FFFFFFFFFFFFFFF, None, None)
    return path
