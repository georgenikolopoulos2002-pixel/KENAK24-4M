"""Driving 4M desktop applications (Enka.exe of KENAK, Icad.exe of GCAD) with plain Win32 calls.

Adapted from adapt-mcp's session.py (verified live on ADAPT 23, the same 4M Delphi framework as
KENAK's Enka.exe: TMS ribbon of TAdvGlowButton, CtrlDialogObj forms, MDI children). Plain pywin32
calls are fast and never hang the way UI Automation can while a Delphi application is starting:

* processes / top-level windows / modal dialogs of an application,
* posted clicks, characters and keys that reach a window without moving the mouse or needing focus,
* the classic Win32 main menu (HMENU) fired with WM_COMMAND,
* the clipboard, window images (PrintWindow) and text of edit / rich-edit controls.

Windows only; imported lazily by the tools so the rest of the server runs anywhere.
"""

from __future__ import annotations

import ctypes
import re
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any


def _make_dpi_aware() -> None:
    """Work in physical pixels: window rects, mouse coordinates and captures must agree (4M PCs often run at 125%)."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]  # per-monitor aware
    except Exception:  # noqa: BLE001 - already set, or older Windows
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


_make_dpi_aware()

LICENSE_RE = re.compile(r"άδει|αδει|licen[cs]e|κλειδ|hasp|sentinel", re.I)
SPLASH_CLASSES = {"TSplashForm", "TApplication", "TPUtilWindow", "TDropDownWindow", "IME", "MSCTFIME UI", "GDI+ Hook Window Class",
                  "TAdvOfficeHintWindow", "THintWindow", "SysShadow", "tooltips_class32", "CPopupList", "ComboLBox"}
DIALOG_CLASSES = {"#32770", "TMessageForm", "TForm", "TDlgForm", "CtrlDialogObj", "AltDialogObj"}  # 4M dialogs report WS_DISABLED while modal


class AppError(Exception):
    """A 4M application could not be started or driven."""


class LicenseError(AppError):
    """The application refused to start because no licence seat is free."""


def require_windows() -> None:
    if sys.platform != "win32":
        raise AppError("Driving 4M applications only works on Windows.")


# ------------------------------------------------------------------ processes
def process_image(pid: int) -> str | None:
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return None
    finally:
        kernel32.CloseHandle(handle)


def all_pids() -> list[int]:
    psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
    arr = (wintypes.DWORD * 8192)()
    needed = wintypes.DWORD()
    psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(needed))
    return [arr[i] for i in range(needed.value // ctypes.sizeof(wintypes.DWORD)) if arr[i]]


def pids_of(exe: str) -> list[int]:
    """Running processes whose image is *exe* (full path, compared case-insensitively), oldest first by pid order."""
    require_windows()
    wanted = str(Path(exe)).lower()
    return [pid for pid in all_pids() if (image := process_image(pid)) and image.lower() == wanted]


def command_line(pid: int) -> str | None:
    try:
        out = subprocess.run(  # noqa: S603,S607 - fixed command, pid is an int
            ["powershell", "-NoProfile", "-Command", f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
            capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out or None


def kill(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)  # noqa: S603,S607


# ------------------------------------------------------------------ windows
def _win32():
    import win32con
    import win32gui
    import win32process

    return win32gui, win32con, win32process


def windows_of(pid: int, visible_only: bool = True) -> list[dict[str, Any]]:
    win32gui, _, win32process = _win32()
    found: list[dict[str, Any]] = []

    def callback(hwnd: int, _: Any) -> bool:
        try:
            if win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
                return True
            if visible_only and not win32gui.IsWindowVisible(hwnd):
                return True
            found.append({"handle": hwnd, "title": win32gui.GetWindowText(hwnd), "class": win32gui.GetClassName(hwnd),
                          "rect": win32gui.GetWindowRect(hwnd), "enabled": bool(win32gui.IsWindowEnabled(hwnd))})
        except Exception:  # noqa: BLE001 - windows come and go
            pass
        return True

    win32gui.EnumWindows(callback, None)
    return found


def child_controls(hwnd: int) -> list[dict[str, Any]]:
    win32gui, _, _ = _win32()
    items: list[dict[str, Any]] = []

    def callback(child: int, _: Any) -> bool:
        try:
            items.append({"handle": child, "class": win32gui.GetClassName(child), "text": win32gui.GetWindowText(child),
                          "visible": bool(win32gui.IsWindowVisible(child)), "enabled": bool(win32gui.IsWindowEnabled(child)),
                          "rect": win32gui.GetWindowRect(child), "id": win32gui.GetDlgCtrlID(child)})
        except Exception:  # noqa: BLE001
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, callback, None)
    except Exception:  # noqa: BLE001 - EnumChildWindows raises when there are no children
        pass
    return items


def is_button(class_name: str) -> bool:
    """Win32 Button, Delphi TButton/TBitBtn, TMS TAdvGlowButton …"""
    return bool(re.search(r"Button|BitBtn|Btn", class_name))


def _uia_texts(hwnd: int) -> list[str]:
    """Texts of a window through UI Automation (TaskDialogs draw their text in a DirectUIHWND with no child windows)."""
    try:
        from pywinauto import Desktop

        win = Desktop(backend="uia").window(handle=hwnd)
        texts = []
        for element in win.descendants():
            text = element.window_text()
            if text and text not in texts and element.element_info.control_type in ("Text", "Pane", "Document", "Edit", "Button"):
                texts.append(text)
        return texts
    except Exception:  # noqa: BLE001 - best effort
        return []


def describe_dialog(hwnd: int) -> dict[str, Any]:
    win32gui, _, _ = _win32()
    controls = child_controls(hwnd)
    buttons = [c["text"].replace("&", "") for c in controls if c["visible"] and is_button(c["class"]) and c["text"]]
    texts = [c["text"] for c in controls if c["visible"] and c["text"] and not is_button(c["class"])]
    if not texts and any(c["class"] == "DirectUIHWND" for c in controls):
        texts = [t for t in _uia_texts(hwnd) if t not in buttons]
    return {"handle": hwnd, "title": win32gui.GetWindowText(hwnd), "class": win32gui.GetClassName(hwnd), "texts": texts, "buttons": buttons}


def is_enabled(hwnd: int) -> bool:
    win32gui, _, _ = _win32()
    try:
        return bool(win32gui.IsWindowEnabled(hwnd))
    except Exception:  # noqa: BLE001
        return False


def dialogs_of(pid: int, main_handle: int | None = None) -> list[dict[str, Any]]:
    """Visible modal dialogs (message boxes, input forms) of an application."""
    out = []
    for win in windows_of(pid):
        if win["handle"] == main_handle or win["class"] in SPLASH_CLASSES:
            continue
        if win["class"] in DIALOG_CLASSES or (win["enabled"] and main_handle and not is_enabled(main_handle)):
            out.append(describe_dialog(win["handle"]))
    return out


def main_window(pid: int, class_name: str | None = None) -> dict[str, Any] | None:
    """The application's main form: the window of class *class_name*, else the biggest titled non-dialog window."""
    wins = [w for w in windows_of(pid) if w["class"] not in SPLASH_CLASSES and w["class"] not in DIALOG_CLASSES and w["title"]]
    if class_name:
        preferred = [w for w in wins if w["class"].lower() == class_name.lower()]
        if preferred:
            return preferred[0]
    if not wins:
        return None
    return max(wins, key=lambda w: (w["rect"][2] - w["rect"][0]) * (w["rect"][3] - w["rect"][1]))


# Greek capitals that look like Latin ones: 4M's «ΟΚ» button is Omicron+Kappa, not O+K.
_LOOKALIKE = str.maketrans("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧΆΈΉΊΌΎΏ", "ABEZHIKMNOPTYXAEHIOYΩ")


def norm_caption(text: str) -> str:
    return text.replace("&", "").strip().upper().translate(_LOOKALIKE).rstrip(".").strip()


def press_button(dialog_handle: int, button_text: str) -> str:
    """Press a button of a dialog by (partial, case-insensitive) caption, via BM_CLICK (or a posted click for TMS buttons)."""
    win32gui, win32con, _ = _win32()
    wanted = norm_caption(button_text)
    buttons = [c for c in child_controls(dialog_handle) if c["visible"] and c["text"] and is_button(c["class"])]
    exact = [c for c in buttons if norm_caption(c["text"]) == wanted]
    partial = [c for c in buttons if wanted and wanted in norm_caption(c["text"])]
    for control in exact or partial:
        if control["class"] in ("Button", "TButton", "TBitBtn"):
            win32gui.SendMessageTimeout(control["handle"], win32con.BM_CLICK, 0, 0, win32con.SMTO_ABORTIFHUNG, 3000)
        else:
            virtual_click(control["handle"])
        return control["text"]
    raise AppError(f"No button '{button_text}' in window {dialog_handle}. Buttons: {describe_dialog(dialog_handle)['buttons']}")


def focus(hwnd: int) -> None:
    """Bring *hwnd*'s window to the foreground (AttachThreadInput, no Alt trick that would toggle a Delphi menu bar)."""
    win32gui, win32con, win32process = _win32()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        foreground = win32gui.GetForegroundWindow()
        target_pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if foreground and win32process.GetWindowThreadProcessId(foreground)[1] == target_pid:
            return
        fg_thread = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else 0
        my_thread = ctypes.windll.kernel32.GetCurrentThreadId()  # type: ignore[attr-defined]
        attached = bool(fg_thread) and fg_thread != my_thread and user32.AttachThreadInput(my_thread, fg_thread, True)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(my_thread, fg_thread, False)
    except Exception:  # noqa: BLE001 - focusing is best effort
        pass


def is_foreground(pid: int) -> bool:
    win32gui, _, win32process = _win32()
    try:
        return win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] == pid
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ posted input (no mouse, no focus needed)
def control_caption(text: str) -> str:
    """TMS captions use a literal backslash-n for line breaks («Φύλλο\\nΥπολογισμού»): make them one line."""
    return " ".join(text.replace("\\n", " ").split())


def virtual_click(hwnd: int, x: int | None = None, y: int | None = None, double: bool = False) -> None:
    """Click a window by posting mouse messages to it (client coordinates; default: its centre).

    The real cursor does not move and the window need not be visible or in front — a hidden ribbon
    button (TAdvGlowButton on an inactive tab) still runs its command (verified on ADAPT 23).
    """
    win32gui, win32con, _ = _win32()
    if x is None or y is None:
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        x, y = (left + right) // 2, (top + bottom) // 2
    lparam = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)
    if double:
        win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDBLCLK, win32con.MK_LBUTTON, lparam)
        win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)


def deepest_child_at(top_hwnd: int, screen_x: int, screen_y: int) -> int:
    """Deepest visible child of *top_hwnd* under a screen point (ignores other programs covering it)."""
    win32gui, _, _ = _win32()
    hwnd = top_hwnd
    for _ in range(30):
        cx, cy = win32gui.ScreenToClient(hwnd, (screen_x, screen_y))
        child = win32gui.ChildWindowFromPointEx(hwnd, (cx, cy), 0x0001 | 0x0004)  # CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT
        if not child or child == hwnd:
            return hwnd
        hwnd = child
    return hwnd


def virtual_click_screen(top_hwnd: int, screen_x: int, screen_y: int, double: bool = False) -> int:
    """Post a click at a screen point to the app's own window there; returns the window clicked."""
    win32gui, _, _ = _win32()
    target = deepest_child_at(top_hwnd, screen_x, screen_y)
    cx, cy = win32gui.ScreenToClient(target, (screen_x, screen_y))
    virtual_click(target, cx, cy, double)
    return target


VK = {"ENTER": 0x0D, "RETURN": 0x0D, "ESC": 0x1B, "ESCAPE": 0x1B, "TAB": 0x09, "BACKSPACE": 0x08, "DELETE": 0x2E, "DEL": 0x2E,
      "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "HOME": 0x24, "END": 0x23, "PGUP": 0x21, "PGDN": 0x22,
      "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79}


def post_key(hwnd: int, name: str, times: int = 1) -> None:
    """Post a key press (WM_KEYDOWN/WM_KEYUP) to a control."""
    win32gui, win32con, _ = _win32()
    code = VK[name.upper()]
    for _ in range(times):
        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, code, 0)
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, code, 0xC0000000)


def post_text(hwnd: int, text: str) -> None:
    """Post characters (WM_CHAR, UTF-16 code units) to a control; '\\n' is sent as Enter (CR)."""
    win32gui, win32con, _ = _win32()
    for ch in text.replace("\r\n", "\n"):
        win32gui.PostMessage(hwnd, win32con.WM_CHAR, 13 if ch == "\n" else ord(ch), 0)


def window_text(hwnd: int, timeout_ms: int = 2000) -> str:
    """Full text of a window/control (edit, rich edit …) via WM_GETTEXT, without hanging on a busy application."""
    win32gui, win32con, _ = _win32()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    result = ctypes.c_size_t(0)
    if not user32.SendMessageTimeoutW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0, win32con.SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)):
        return ""
    length = result.value
    buffer = ctypes.create_unicode_buffer(length + 2)
    user32.SendMessageTimeoutW(hwnd, win32con.WM_GETTEXT, length + 1, buffer, win32con.SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))
    return buffer.value


def set_window_text(hwnd: int, text: str, timeout_ms: int = 2000) -> None:
    win32gui, win32con, _ = _win32()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    result = ctypes.c_size_t(0)
    user32.SendMessageTimeoutW(hwnd, win32con.WM_SETTEXT, 0, ctypes.c_wchar_p(text), win32con.SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))


# ------------------------------------------------------------------ Win32 menus
def menu_tree(hwnd: int, max_depth: int = 4) -> list[dict[str, Any]]:
    """The main menu as a tree of {text, id, enabled, checked, children}. Empty if the form has no Win32 menu."""
    win32gui, win32con, _ = _win32()
    root = win32gui.GetMenu(hwnd)
    if not root:
        return []

    def walk(hmenu: int, depth: int) -> list[dict[str, Any]]:
        items = []
        for pos in range(max(win32gui.GetMenuItemCount(hmenu), 0)):
            buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetMenuStringW(hmenu, pos, buf, 256, win32con.MF_BYPOSITION)  # type: ignore[attr-defined]
            state = ctypes.windll.user32.GetMenuState(hmenu, pos, win32con.MF_BYPOSITION)  # type: ignore[attr-defined]
            sub = win32gui.GetSubMenu(hmenu, pos)
            item_id = ctypes.windll.user32.GetMenuItemID(hmenu, pos)  # type: ignore[attr-defined]
            if state & win32con.MF_SEPARATOR and not sub:
                continue
            entry: dict[str, Any] = {"text": buf.value.replace("&", "").split("\t")[0].strip(), "id": None if sub else item_id, "pos": pos,
                                     "enabled": not (state & (win32con.MF_GRAYED | win32con.MF_DISABLED)), "checked": bool(state & win32con.MF_CHECKED)}
            if sub and depth < max_depth:
                entry["children"] = walk(sub, depth + 1)
            items.append(entry)
        return items

    return walk(root, 0)


def norm_menu(text: str) -> str:
    text = text.replace("&", "").split("\t")[0].strip().lower().rstrip(".…").strip()
    return text.translate(str.maketrans("άέήίόύώϊϋΐΰς", "αεηιουωιυιυσ"))


def find_menu_item(tree: list[dict[str, Any]], path: list[str]) -> dict[str, Any]:
    level = tree
    item: dict[str, Any] | None = None
    for depth, part in enumerate(path):
        wanted = norm_menu(part)
        matches = [i for i in level if norm_menu(i["text"]) == wanted] or [i for i in level if wanted in norm_menu(i["text"])]
        if not matches:
            raise AppError(f"Menu item '{part}' not found at level {depth + 1}. Available: {[i['text'] for i in level]}")
        item = matches[0]
        level = item.get("children", [])
    assert item is not None
    return item


def invoke_menu(hwnd: int, path: list[str]) -> dict[str, Any]:
    """Fire a main-menu command by its text path with a posted WM_COMMAND (safe when it opens a modal dialog)."""
    win32gui, win32con, _ = _win32()
    tree = menu_tree(hwnd)
    if not tree:
        raise AppError("The window has no classic Win32 menu (KENAK uses a ribbon: use kenak_ribbon / kenak_ribbon_click).")
    item = find_menu_item(tree, path)
    if item.get("children"):
        raise AppError(f"'{' -> '.join(path)}' is a sub-menu; choose one of: {[c['text'] for c in item['children']]}")
    if not item["enabled"]:
        raise AppError(f"Menu item '{' -> '.join(path)}' is disabled right now.")
    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, item["id"], 0)
    return {"invoked": " -> ".join(path), "menu_text": item["text"], "id": item["id"]}


# ------------------------------------------------------------------ clipboard
def clipboard_get_text() -> str:
    import win32clipboard

    for _ in range(10):
        try:
            win32clipboard.OpenClipboard()
            break
        except Exception:  # noqa: BLE001 - another app holds the clipboard
            time.sleep(0.1)
    else:
        raise AppError("Clipboard is busy.")
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_TEXT):
            raw = win32clipboard.GetClipboardData(win32clipboard.CF_TEXT)
            return raw.decode("cp1253", errors="replace") if isinstance(raw, bytes) else str(raw)
        return ""
    finally:
        win32clipboard.CloseClipboard()


# ------------------------------------------------------------------ keyboard (real input, needs focus)
def send_keys(hwnd: int, keys: str, pause: float = 0.03) -> None:
    from pywinauto.keyboard import send_keys as _send

    focus(hwnd)
    time.sleep(0.2)
    _send(keys, with_spaces=True, pause=pause)


# ------------------------------------------------------------------ images
def capture(hwnd: int):
    """Image of one window via PrintWindow — correct even when other windows cover it. Returns a PIL image."""
    import win32ui
    from PIL import Image

    win32gui, _, _ = _win32()
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = max(right - left, 1), max(bottom - top, 1)
    window_dc = win32gui.GetWindowDC(hwnd)
    src = win32ui.CreateDCFromHandle(window_dc)
    mem = src.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(src, width, height)
    mem.SelectObject(bitmap)
    try:
        ok = ctypes.windll.user32.PrintWindow(hwnd, mem.GetSafeHdc(), 2)  # type: ignore[attr-defined]  # PW_RENDERFULLCONTENT
        info = bitmap.GetInfo()
        image = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1)
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        mem.DeleteDC()
        src.DeleteDC()
        win32gui.ReleaseDC(hwnd, window_dc)
    if not ok:
        from PIL import ImageGrab

        image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
    return image


def screenshot(hwnd: int, max_width: int = 1600) -> bytes:
    """PNG of a window, scaled down to *max_width* pixels so it stays readable but small."""
    import io

    image = capture(hwnd)
    if image.width > max_width:
        image = image.resize((max_width, int(image.height * max_width / image.width)))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
