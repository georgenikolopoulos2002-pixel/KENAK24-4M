"""GCAD's COM automation (Icad.Application) — status and the one-time per-user type-library registration.

GCAD 24 registers the class ``Icad.Application`` (LocalServer32 = Icad.exe) but its installer does NOT
register the IntelliCAD type library («IntelliCAD 11.1 Object Library», LIBID
{77E49E57-976B-11CF-8CCB-00A0245B09EB}, inside IcadAuto.dll). Without it every late-bound call fails
with TYPE_E_LIBNOTREGISTERED ("Η βιβλιοθήκη δεν έχει καταχωρηθεί") and cross-process interfaces cannot be
marshalled. Registering it for the current user only (HKCU\\Software\\Classes, no administrator rights,
undone by unregister) makes the standard AutoCAD-style automation work.

Note: a process that runs inside a sandbox may have its registry writes virtualized; GCAD then still
does not see them. The MCP server runs as a normal process, so registering from it reaches GCAD.
The kenak-mcp tools do not need COM (they use the LISP bridge); COM is an optional extra.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import HRESULT, byref, c_void_p, wintypes
from pathlib import Path
from typing import Any

from .config import CONFIG

LIBID = "{77E49E57-976B-11CF-8CCB-00A0245B09EB}"
IID_APPLICATION = "{8011C101-7E36-11D1-BC5A-0060089608A4}"
PROGID = "Icad.Application"


def typelib_path() -> Path:
    return Path(CONFIG.gcad_dir) / "IcadAuto.dll"


def _registered_path() -> str | None:
    import winreg

    for hive, base in ((winreg.HKEY_CURRENT_USER, r"Software\Classes\TypeLib"), (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes\TypeLib")):
        try:
            with winreg.OpenKey(hive, rf"{base}\{LIBID}\1.0\0\win64") as key:
                return winreg.QueryValue(key, None)
        except OSError:
            continue
    return None


def _class_registered() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{PROGID}\CLSID"):
            return True
    except OSError:
        return False


def probe() -> dict[str, Any]:
    """Ask a running GCAD for its name through COM (needs the type library registered)."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        app = win32com.client.GetActiveObject(PROGID)
    except pythoncom.com_error:
        return {"ok": False, "error": "No running GCAD registered for automation (start GCAD first)."}
    try:
        return {"ok": True, "name": app.Name, "version": app.Version, "documents": app.Documents.Count,
                "active_document": app.ActiveDocument.FullName or app.ActiveDocument.Name}
    except (AttributeError, pythoncom.com_error) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "hint": "TYPE_E_LIBNOTREGISTERED / AttributeError: register the type library (gcad_com_setup action='register')."}


def status(run_probe: bool = False) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"available": False, "reason": "Windows only"}
    out: dict[str, Any] = {"progid_registered": _class_registered(), "typelib_file": str(typelib_path()),
                           "typelib_file_exists": typelib_path().is_file(), "typelib_registered": _registered_path(),
                           "needed_for_tools": False, "note": "kenak-mcp drives GCAD through its command line and LISP; COM is optional."}
    if run_probe:
        out["probe"] = probe()
    return out


def _oleaut32():
    oleaut32 = ctypes.WinDLL("oleaut32")
    oleaut32.LoadTypeLibEx.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(c_void_p)]
    oleaut32.LoadTypeLibEx.restype = HRESULT
    oleaut32.RegisterTypeLibForUser.argtypes = [c_void_p, wintypes.LPCWSTR, wintypes.LPCWSTR]
    oleaut32.RegisterTypeLibForUser.restype = HRESULT
    oleaut32.UnRegisterTypeLibForUser.argtypes = [ctypes.c_void_p, wintypes.WORD, wintypes.WORD, wintypes.DWORD, ctypes.c_int]
    oleaut32.UnRegisterTypeLibForUser.restype = HRESULT
    return oleaut32


def register() -> dict[str, Any]:
    """Register IcadAuto.dll's type library for the current user (HKCU only, no admin)."""
    path = typelib_path()
    if not path.is_file():
        raise FileNotFoundError(f"{path} not found (is GCAD 24 installed in {CONFIG.gcad_dir}?)")
    oleaut32 = _oleaut32()
    tlib = c_void_p()
    oleaut32.LoadTypeLibEx(str(path), 2, byref(tlib))  # REGKIND_NONE
    try:
        oleaut32.RegisterTypeLibForUser(tlib, str(path), str(path.parent))
    finally:
        vtbl = ctypes.cast(tlib, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtbl[2])(tlib)  # IUnknown::Release
    return {"registered": _registered_path(), "scope": "current user (HKCU\\Software\\Classes)",
            "undo": "gcad_com_setup action='unregister'", "probe": probe()}


def unregister() -> dict[str, Any]:
    import uuid

    oleaut32 = _oleaut32()
    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(LIBID).bytes_le)
    oleaut32.UnRegisterTypeLibForUser(ctypes.addressof(guid), 1, 0, 0, 3)  # SYS_WIN64
    return {"registered": _registered_path()}
