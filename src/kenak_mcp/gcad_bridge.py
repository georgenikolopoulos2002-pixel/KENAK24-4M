"""Bridge to a running 4M GCAD (IntelliCAD) through its own command line and LISP.

No COM / registry needed (GCAD's automation type library is not registered by its installer, see
gcad_com.py). Everything goes through what a user would do:

* the command line — the «Γραμμή Εντολών» bar of the main window ``IntelliCADStd8ApplicationWindow``
  holds the history log (an ``Edit``, id 1104) and the prompt/input line (a ``RICHEDIT50W``, id 1103,
  «Command: » when idle). Characters posted to the log (WM_CHAR, no focus, no mouse) go to the input;
  the log is read back to see what a command printed;
* LISP — a request file ``req_<id>.lsp`` is written to the bridge folder and ``(load "…/req_<id>.lsp")``
  is typed; the request loads ``lisp/kmcp.lsp`` once, runs its body under ``vl-catch-all-apply`` and
  writes ``resp_<id>.json`` + ``done_<id>.txt``. Verified on GCAD 24 (IntelliCAD 11.1), 04/11/2026.

A command in progress is cancelled (Esc Esc) before a request is typed, like the ^C^C of a menu macro.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import winapp
from .config import CONFIG

LISP_LIBRARY = Path(__file__).with_name("lisp") / "kmcp.lsp"
_VERSION_RE = re.compile(r'\(setq kmcp:version "([^"]+)"\)')
_IDLE_RE = re.compile(r"^\s*(?:Command|Εντολή)\s*:\s*$", re.I)
_MAIN_CLASS_RE = re.compile(r"^IntelliCAD.*ApplicationWindow$")
_LOCK = threading.RLock()
_COUNTER = itertools.count(1)


class BridgeError(winapp.AppError):
    """GCAD could not be reached or did not answer."""


def bridge_dir() -> Path:
    return CONFIG.sub("gcad_bridge")


def _lisp_path(path: Path) -> str:
    return str(path).replace("\\", "/")


def lisp_str(text: str) -> str:
    """A Python string as a LISP string literal."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "\\n") + '"'


def lisp_value(value: Any) -> str:
    """Python value → LISP expression: str → "…", numbers, bool → T/nil, list/tuple of numbers → (list x y z)."""
    if value is None or value is False:
        return "nil"
    if value is True:
        return "T"
    if isinstance(value, str):
        return lisp_str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(float(value))
    if isinstance(value, (list, tuple)):
        return "(list " + " ".join(lisp_value(v) for v in value) + ")"
    raise ValueError(f"Cannot convert {value!r} to LISP.")


def library_version() -> str:
    match = _VERSION_RE.search(LISP_LIBRARY.read_text(encoding="utf-8"))
    return match.group(1) if match else "0"


# ------------------------------------------------------------------ instances
@dataclass
class Instance:
    pid: int
    main: int
    edit: int | None      # history log (Edit, id 1104) — characters posted here reach the command input
    prompt: int | None    # prompt / input line (RICHEDIT50W, id 1103)
    title: str
    visible: bool

    @property
    def active_drawing(self) -> str | None:
        match = re.search(r"\[(.+?)\]\s*$", self.title)
        return match.group(1) if match else None

    def to_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "main_handle": self.main, "title": self.title, "visible": self.visible,
                "active_drawing": self.active_drawing, "command_line_found": bool(self.edit),
                "open_drawings": open_drawings(self)}


def _controls(main: int) -> tuple[int | None, int | None]:
    edit = prompt = None
    for control in winapp.child_controls(main):
        if control["class"] == "Edit" and control["id"] == 1104:
            edit = control["handle"]
        elif control["class"].upper().startswith("RICHEDIT") and control["id"] == 1103:
            prompt = control["handle"]
    return edit, prompt


def instances() -> list[Instance]:
    """Running GCAD processes with their main window and command-line controls (hidden instances included)."""
    winapp.require_windows()
    found = []
    for pid in winapp.pids_of(CONFIG.gcad_exe):
        mains = [w for w in winapp.windows_of(pid, visible_only=False) if _MAIN_CLASS_RE.match(w["class"])]
        if not mains:
            continue
        mains.sort(key=lambda w: not winapp.is_enabled(w["handle"]))
        main = mains[0]
        edit, prompt = _controls(main["handle"])
        import win32gui

        found.append(Instance(pid, main["handle"], edit, prompt, main["title"], bool(win32gui.IsWindowVisible(main["handle"]))))
    found.sort(key=lambda i: not i.visible)
    return found


def get(pid: int | None = None) -> Instance:
    found = instances()
    if pid:
        found = [i for i in found if i.pid == pid]
        if not found:
            raise BridgeError(f"No GCAD process with pid {pid}. Running: {[i.pid for i in instances()]}")
    if not found:
        raise BridgeError("GCAD is not running. Start it with gcad_launch (or open GCAD 24 yourself) and retry.")
    inst = found[0]
    if not inst.edit:
        raise BridgeError("GCAD's command line was not found (is the «Γραμμή Εντολών» bar hidden? Press Ctrl+9 in GCAD to show it).")
    return inst


def open_drawings(inst: Instance) -> list[dict[str, Any]]:
    """Drawings open in GCAD: the MDI child frames (title = file name, '*' = unsaved changes)."""
    import win32con
    import win32gui

    mdi = next((c["handle"] for c in winapp.child_controls(inst.main) if c["class"] == "MDIClient"), None)
    if not mdi:
        return []
    active = win32gui.SendMessage(mdi, win32con.WM_MDIGETACTIVE, 0, 0)
    out = []
    child = win32gui.GetWindow(mdi, win32con.GW_CHILD)
    while child:
        title = win32gui.GetWindowText(child)
        if title:
            out.append({"name": title.rstrip("*").strip(), "modified": title.endswith("*"), "active": child == active, "handle": child})
        child = win32gui.GetWindow(child, win32con.GW_HWNDNEXT)
    return out


def dialogs(inst: Instance) -> list[dict[str, Any]]:
    """Dialogs GCAD shows (message boxes, the start page …), each marked modal when it disables the main window."""
    modal = not winapp.is_enabled(inst.main)
    return [d | {"modal": modal} for d in winapp.dialogs_of(inst.pid, inst.main) if d["class"] == "#32770" or d["buttons"]]


def blocking_dialogs(inst: Instance) -> list[dict[str, Any]]:
    """Dialogs that block the command line (modal: the main window is disabled while they are open)."""
    return dialogs(inst) if not winapp.is_enabled(inst.main) else []


STARTUP_DIALOGS = (("newer version", "OK"), ("Your projects", "Close"), ("Get started", "Close"))  # notice first: it is modal over the start page


def dismiss_startup_dialogs(inst: Instance, timeout: float = 20.0) -> list[str]:
    """Close GCAD's start page and the «newer version on 4M server» notice (never anything else).

    They appear a few seconds after the main window, the notice modal on top of the start page,
    so this loops until neither has been seen for a while.
    """
    closed: list[str] = []
    deadline, quiet_since = time.time() + timeout, None
    while time.time() < deadline:
        pressed = False
        found = dialogs(inst)
        for marker, button in STARTUP_DIALOGS:
            dialog = next((d for d in found if marker.lower() in " ".join(d["texts"]).lower()
                           and any(winapp.norm_caption(b) == winapp.norm_caption(button) for b in d["buttons"])), None)
            if dialog:
                try:
                    winapp.press_button(dialog["handle"], button)
                    closed.append(f"{dialog['title']}: {button}")
                    pressed = True
                except winapp.AppError:
                    pass
                break
        if pressed:
            quiet_since = None
        else:
            quiet_since = quiet_since or time.time()
            if time.time() - quiet_since > (3.0 if closed else 6.0):
                break
        time.sleep(0.5)
    return closed


# ------------------------------------------------------------------ command line
def history_text(inst: Instance) -> str:
    return winapp.window_text(inst.edit) if inst.edit else ""


def prompt_text(inst: Instance) -> str:
    return winapp.window_text(inst.prompt) if inst.prompt else ""


def is_idle(inst: Instance) -> bool:
    """True when the prompt line shows the bare «Command:» prompt (no command running, nothing typed)."""
    return bool(_IDLE_RE.match(prompt_text(inst)))


def cancel(inst: Instance) -> None:
    """Esc Esc in the command line: cancels a running command (like ^C^C in a menu macro)."""
    for _ in range(2):
        winapp.post_key(inst.edit, "ESC")
        winapp.post_text(inst.edit, "\x1b")
    time.sleep(0.25)


def _refresh(inst: Instance) -> Instance:
    """Same process, current control handles (GCAD may recreate its command bar, e.g. after NEW)."""
    try:
        return get(inst.pid)
    except BridgeError:
        return inst


def wait_idle(inst: Instance, timeout: float = 30.0, settle: float = 0.5) -> bool:
    deadline, since = time.time() + timeout, None
    while time.time() < deadline:
        inst = _refresh(inst)
        if is_idle(inst):
            since = since or time.time()
            if time.time() - since >= settle:
                return True
        else:
            since = None
        time.sleep(0.15)
    return False


_ASKING_RE = re.compile(r"[:?>]\s*$")


def wait_settled(inst: Instance, timeout: float = 30.0, settle: float = 0.5, asking_settle: float = 1.5) -> str:
    """Wait until GCAD is idle («Command:» → 'done') or stays at a question prompt ending in ':' with no new
    history for *asking_settle* s ('waiting_for_input'); 'busy' when the timeout passes first."""
    deadline, idle_since, asking_since, last = time.time() + timeout, None, None, None
    while time.time() < deadline:
        inst = _refresh(inst)
        if not winapp.is_enabled(inst.main) and blocking_dialogs(inst):
            return "dialog"  # a modal dialog (save changes?, file dialog …) waits for an answer
        prompt = prompt_text(inst)
        if _IDLE_RE.match(prompt):
            idle_since = idle_since or time.time()
            if time.time() - idle_since >= settle:
                return "done"
            asking_since = None
        else:
            idle_since = None
            state = (prompt, len(history_text(inst)))
            if _ASKING_RE.search(prompt) and state == last:
                asking_since = asking_since or time.time()
                if time.time() - asking_since >= asking_settle:
                    return "waiting_for_input"
            else:
                asking_since = None
            last = state
        time.sleep(0.15)
    return "busy"


def _new_lines(before: str, after: str) -> list[str]:
    """Lines added to the history log between two reads (the log may drop its oldest lines as it grows)."""
    anchor = before[-200:]
    if not before:
        tail = after
    elif len(after) >= len(before) and after[len(before) - len(anchor):len(before)] == anchor:
        tail = after[len(before):]
    elif anchor and (pos := after.find(anchor)) >= 0:
        tail = after[pos + len(anchor):]
    else:
        tail = after[-2000:]
    return [line.rstrip() for line in tail.replace("\r", "\n").split("\n") if line.strip()]


def command(text: str, pid: int | None = None, timeout: float = 30.0, cancel_active: bool = True) -> dict[str, Any]:
    """Type one or more command-line inputs (lines separated by '\\n'; an empty line is a bare Enter) and wait
    for the «Command:» prompt.

    Returns the new history lines; when the command is still waiting for input, status='waiting_for_input'
    with the prompt, so the next call can answer it (e.g. a point «100,50» or an option «_Y»). 'busy' means
    GCAD was still working when the timeout passed.
    """
    with _LOCK:
        inst = get(pid)
        if blocking_dialogs(inst):
            raise BridgeError(f"GCAD shows a dialog; answer it first (gcad_dialog_respond): {blocking_dialogs(inst)}")
        before = history_text(inst)
        if cancel_active and not is_idle(inst):
            cancel(inst)
            before = history_text(inst)
        winapp.post_text(inst.edit, text if text.endswith("\n") else text + "\n")
        time.sleep(0.3)
        state = wait_settled(inst, timeout)
        inst = _refresh(inst)
        lines = _new_lines(before, history_text(inst))
        result: dict[str, Any] = {"status": state, "history": lines[-60:]}
        if state != "done":
            result["prompt"] = prompt_text(inst).strip()
            found = blocking_dialogs(inst)
            if found:
                result["status"], result["dialogs"] = "dialog", found
        return result


# ------------------------------------------------------------------ LISP requests
def _read_response(path: Path) -> Any:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("mbcs" if os.name == "nt" else "cp1253", errors="replace")
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"ok": False, "error": "GCAD wrote an answer that is not valid JSON", "raw": text[:4000]}


def call(body: str, pid: int | None = None, timeout: float = 60.0, cancel_active: bool = True) -> Any:
    """Evaluate *body* (a LISP expression that returns a JSON string built with kmcp:* helpers) inside GCAD."""
    with _LOCK:
        inst = get(pid)
        if blocking_dialogs(inst):
            raise BridgeError(f"GCAD shows a dialog; answer it first (gcad_dialog_respond): {blocking_dialogs(inst)}")
        if not is_idle(inst):
            if not cancel_active:
                raise BridgeError("A GCAD command is in progress (the command line is not at «Command:»). Retry with cancel_active=true.")
            cancel(inst)
            wait_idle(inst, 5.0, 0.2)
        folder = bridge_dir()
        rid = f"{os.getpid()}_{next(_COUNTER)}_{int(time.time() * 1000) % 100000}"
        req, resp, done = folder / f"req_{rid}.lsp", folder / f"resp_{rid}.json", folder / f"done_{rid}.txt"
        version = library_version()
        source = (f'(progn (if (/= kmcp:version "{version}") (load {lisp_str(_lisp_path(LISP_LIBRARY))}))\n'
                  f' (kmcp:run {lisp_str(_lisp_path(folder))} "{rid}" (function (lambda () {body})))\n (princ))\n')
        req.write_text(source, encoding="mbcs" if os.name == "nt" else "cp1253", errors="replace")
        before = history_text(inst)
        winapp.post_text(inst.edit, f"(load {lisp_str(_lisp_path(req))})\n")
        deadline = time.time() + timeout
        while time.time() < deadline and not done.exists():
            time.sleep(0.05)
        if not done.exists():
            lines = _new_lines(before, history_text(inst))
            raise BridgeError(f"GCAD did not answer within {timeout:.0f}s. Command history: {lines[-8:]}. Dialogs: {dialogs(inst)}")
        time.sleep(0.05)
        answer = _read_response(resp)
        for path in (req, resp, done):
            try:
                path.unlink()
            except OSError:
                pass
        if not answer.get("ok"):
            raise BridgeError(f"LISP error in GCAD: {answer.get('error')}" + (f" — {answer.get('raw')}" if answer.get("raw") else ""))
        return answer.get("result")


def eval_lisp(expression: str, pid: int | None = None, timeout: float = 60.0) -> Any:
    """Value of an arbitrary LISP expression (as JSON: numbers, strings, lists, entity handles)."""
    return call(f"(kmcp:json {expression})", pid, timeout)
