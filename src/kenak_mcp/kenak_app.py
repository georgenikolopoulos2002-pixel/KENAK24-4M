"""Driving 4M KENAK's application (ENKA\\Enka.exe) — the same 4M Delphi framework as ADAPT 23.

Verified live on KENAK 24 (04/11/2026): ``Enka.exe "<project>.BLD"`` opens the project; the main form is
class ``TEnkaServer`` titled «Ενεργειακά - Κτίριο Αναφοράς - [<project>]». The UI is a TMS ribbon:
152 ``TAdvGlowButton`` in 12 pages, grouped by ``TAdvToolBar`` (captions: Στοιχεία, Παράθυρα, Βιβλιοθήκες,
Υπολογισμοί, Διαχείριση Χώρου, Σκαρίφημα …), the «Αρχείο» backstage (``TAdvShapeButton``), data forms
(``CtrlDialogObj`` «Στοιχεία Κτιρίου», «Στοιχεία Θερμικών Γεφυρών» …) and MDI children (``TAdaptChild``:
Φύλλο Υπολογισμού, ΠΕΑ, Τεύχος …). Ribbon buttons are clicked with posted mouse messages, which works
even for buttons on hidden pages and without bringing KENAK to the front (as in adapt-mcp).
"""

from __future__ import annotations

import io
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import kenak_projects, winapp
from .config import CONFIG

MAIN_CLASS = "TEnkaServer"
_BACKED_UP: dict[str, str] = {}


@dataclass
class Session:
    pid: int
    main: int
    title: str

    @property
    def project(self) -> str | None:
        match = re.search(r"\[([^\]]+?\.bld)\]", self.title, re.I)
        return match.group(1) if match else None

    def to_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "main_handle": self.main, "title": self.title, "project": self.project,
                "dialogs": winapp.dialogs_of(self.pid, self.main), "active_window": active_child(self)}


def sessions() -> list[Session]:
    winapp.require_windows()
    out = []
    for pid in winapp.pids_of(CONFIG.enka_exe):
        main = winapp.main_window(pid, MAIN_CLASS)
        if main and main["class"] == MAIN_CLASS:
            out.append(Session(pid, main["handle"], main["title"]))
    return out


def current(pid: int | None = None) -> Session:
    found = sessions()
    if pid:
        found = [s for s in found if s.pid == pid]
    if not found:
        raise winapp.AppError("KENAK (Enka.exe) is not running. Open a project with kenak_open.")
    return found[0]


def active_child(sess: Session) -> dict[str, Any] | None:
    """The active MDI child window (Φύλλο Υπολογισμού, ΠΕΑ …) of KENAK's main form."""
    import win32con
    import win32gui

    mdi = next((c["handle"] for c in winapp.child_controls(sess.main) if c["class"] == "MDIClient"), None)
    if not mdi:
        return None
    child = win32gui.SendMessage(mdi, win32con.WM_MDIGETACTIVE, 0, 0)
    if not child or not win32gui.IsWindowVisible(child):
        return None
    inner = [c["class"] for c in winapp.child_controls(child) if c["visible"]][:6]
    return {"handle": child, "title": win32gui.GetWindowText(child), "class": win32gui.GetClassName(child), "contains": inner}


def mdi_children(sess: Session) -> list[dict[str, Any]]:
    import win32con
    import win32gui

    mdi = next((c["handle"] for c in winapp.child_controls(sess.main) if c["class"] == "MDIClient"), None)
    out = []
    if mdi:
        child = win32gui.GetWindow(mdi, win32con.GW_CHILD)
        while child:
            if win32gui.IsWindowVisible(child):
                out.append({"handle": child, "title": win32gui.GetWindowText(child), "class": win32gui.GetClassName(child)})
            child = win32gui.GetWindow(child, win32con.GW_HWNDNEXT)
    return out


# ------------------------------------------------------------------ open / close
def ensure_backup(folder: Path, reason: str) -> str:
    key = f"{str(folder).lower()}|{reason}"
    if key not in _BACKED_UP:
        _BACKED_UP[key] = kenak_projects.backup_project(folder, reason)["backup"]
    return _BACKED_UP[key]


def open_project(project: str, module: str = "ENKA", backup: bool = True, timeout: float = 120.0) -> dict[str, Any]:
    folder = kenak_projects.resolve_project(project)
    mod = kenak_projects.resolve_module(module)
    if not mod.launch_verified:
        raise winapp.AppError(f"Starting {mod.code} ({mod.name_el}) directly is not mapped yet (only ENKA is verified). "
                              f"Open it from KENAK Manager ({Path(CONFIG.kenak_dir, 'KENAKMANAGER', 'KENAKManager.exe')}), then use kenak_app_status.")
    for sess in sessions():
        if sess.project and Path(sess.project).resolve() == folder.resolve():
            return {"status": "already_open", **sess.to_dict()}
        raise winapp.AppError(f"KENAK already has another project open ({sess.project}). Close it first (kenak_close) or work on that one.")
    backup_path = ensure_backup(folder, "before_kenak_open") if backup else None
    proc = subprocess.Popen([CONFIG.enka_exe, str(folder)], cwd=str(Path(CONFIG.enka_exe).parent))  # noqa: S603 - exe from the install
    deadline, seen = time.time() + timeout, []
    while time.time() < deadline:
        time.sleep(0.7)
        if proc.poll() is not None:
            texts = " / ".join(t for d in seen for t in d["texts"])
            if winapp.LICENSE_RE.search(texts):
                raise winapp.LicenseError(f"KENAK: «{texts}». No licence available — check the 4M key / network licence.")
            raise winapp.AppError(f"Enka.exe exited with code {proc.returncode}. Dialogs seen: {seen}")
        for dialog in winapp.dialogs_of(proc.pid):
            if dialog not in seen:
                seen.append(dialog)
            if winapp.LICENSE_RE.search(" ".join(dialog["texts"])):
                raise winapp.LicenseError(f"KENAK: «{' '.join(dialog['texts'])}». Close KENAK on another PC or check the licence.")
        main = winapp.main_window(proc.pid, MAIN_CLASS)
        if main and main["class"] == MAIN_CLASS and folder.name.lower() in main["title"].lower():
            sess = current(proc.pid)
            notices: list[str] = []
            buttons = _wait_ribbon(sess, max(10.0, deadline - time.time()), notices)
            return {"status": "opened", "backup": backup_path, "notices": notices, "dialogs_seen": seen, "ribbon_buttons": buttons, **sess.to_dict()}
    raise winapp.AppError(f"KENAK did not show the project within {timeout:.0f}s. Dialogs seen: {seen}")


_OK = {winapp.norm_caption("ΟΚ"), winapp.norm_caption("OK")}


def _dismiss_notices(sess: Session, notices: list[str]) -> None:
    """Close start-up notices that only have an «ΟΚ» button (e.g. «Ενημέρωση: Δε βρέθηκε η μηχανή παραγωγής
    αποτελεσμάτων του ΤΕΕ.» when the ΤΕΕ engine Nomis.exe is not installed) and remember their text.
    Licence messages are never dismissed here (open_project reports them as LicenseError)."""
    for dialog in winapp.dialogs_of(sess.pid, sess.main):
        text = " ".join(dialog["texts"])
        if len(dialog["buttons"]) == 1 and winapp.norm_caption(dialog["buttons"][0]) in _OK and not winapp.LICENSE_RE.search(text):
            winapp.press_button(dialog["handle"], dialog["buttons"][0])
            notices.append(f"{dialog['title']}: {text}".strip(": "))


def _wait_ribbon(sess: Session, timeout: float = 30.0, notices: list[str] | None = None) -> int:
    """KENAK builds its ribbon pages a few seconds after the main form shows (and only once start-up notices are
    closed): wait until the button count is stable."""
    deadline, last, stable = time.time() + timeout, -1, 0
    notices = notices if notices is not None else []
    while time.time() < deadline:
        _dismiss_notices(sess, notices)
        count = len(_ribbon_buttons(sess))
        stable = stable + 1 if count == last and count >= 50 else 0
        if stable >= 2:
            return count
        last = count
        time.sleep(1.0)
    return last


def close(save: bool = False, pid: int | None = None, timeout: float = 60.0) -> dict[str, Any]:
    """Close KENAK (WM_CLOSE), answering its save prompt with Ναι (save=True) or Όχι."""
    import win32con
    import win32gui

    sess = current(pid)
    project = sess.project
    win32gui.PostMessage(sess.main, win32con.WM_CLOSE, 0, 0)
    answered, deadline = [], time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.6)
        if not winapp.pids_of(CONFIG.enka_exe) or sess.pid not in winapp.pids_of(CONFIG.enka_exe):
            return {"status": "closed", "project": project, "answered": answered}
        for dialog in winapp.dialogs_of(sess.pid, sess.main):
            buttons = [winapp.norm_caption(b) for b in dialog["buttons"]]
            want = "Ναι" if save else "Όχι"
            if winapp.norm_caption(want) in buttons:
                winapp.press_button(dialog["handle"], want)
                answered.append(f"{dialog['title'] or ' '.join(dialog['texts'])[:80]}: {want}")
            elif len(buttons) == 1:
                winapp.press_button(dialog["handle"], dialog["buttons"][0])
                answered.append(f"{' '.join(dialog['texts'])[:80]}: {dialog['buttons'][0]}")
    return {"status": "still_running", "project": project, "answered": answered, "dialogs": winapp.dialogs_of(sess.pid, sess.main)}


# ------------------------------------------------------------------ ribbon
def _ribbon_buttons(sess: Session) -> list[dict[str, Any]]:
    import win32gui

    out = []
    for control in winapp.child_controls(sess.main):
        if control["class"] not in ("TAdvGlowButton", "TAdvGlowMenuButton", "TAdvToolBarButton"):
            continue
        caption = winapp.control_caption(control["text"])
        if not caption:
            continue
        group = win32gui.GetParent(control["handle"])
        out.append({"caption": caption, "group": winapp.control_caption(win32gui.GetWindowText(group)), "visible": control["visible"],
                    "enabled": control["enabled"], "handle": control["handle"]})
    return out


def ribbon(pid: int | None = None, include_hidden: bool = True) -> dict[str, Any]:
    sess = current(pid)
    buttons = [b for b in _ribbon_buttons(sess) if include_hidden or b["visible"]]
    groups: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str]] = set()
    for b in buttons:
        key = (b["group"], b["caption"])
        if key in seen:
            continue  # the same toolbar exists once per page (e.g. Διαμόρφωση); list it once
        seen.add(key)
        groups.setdefault(b["group"] or "(χωρίς ομάδα)", []).append({k: b[k] for k in ("caption", "visible", "enabled")})
    return {"groups": groups, "button_count": len(seen),
            "note": "kenak_ribbon_click works for hidden buttons too (pages shown only for some windows)."}


def _norm(text: str) -> str:
    return winapp.norm_menu(winapp.control_caption(text))


def ribbon_click(caption: str, group: str | None = None, pid: int | None = None, settle: float = 2.0) -> dict[str, Any]:
    sess = current(pid)
    wanted = _norm(caption)
    buttons = [b for b in _ribbon_buttons(sess) if (not group or _norm(group) in _norm(b["group"]))]
    hits = [b for b in buttons if _norm(b["caption"]) == wanted] or [b for b in buttons if _norm(b["caption"]).startswith(wanted)] \
        or [b for b in buttons if wanted in _norm(b["caption"])]
    if not hits:
        raise winapp.AppError(f"No ribbon button «{caption}»" + (f" in group «{group}»" if group else "") + ". Use kenak_ribbon to list them.")
    hits.sort(key=lambda b: (not b["enabled"], not b["visible"]))
    target = hits[0]
    if not target["enabled"]:
        raise winapp.AppError(f"Ribbon button «{target['caption']}» is disabled right now.")
    before_windows = {w["handle"] for w in winapp.windows_of(sess.pid)}
    before_children = {c["handle"] for c in mdi_children(sess)}
    winapp.virtual_click(target["handle"])
    time.sleep(settle)
    new_windows = [w for w in winapp.windows_of(sess.pid) if w["handle"] not in before_windows and w["class"] not in winapp.SPLASH_CLASSES]
    new_children = [c for c in mdi_children(sess) if c["handle"] not in before_children]
    return {"clicked": target["caption"], "group": target["group"], "new_windows": [{k: w[k] for k in ("handle", "title", "class")} for w in new_windows],
            "new_mdi_children": new_children, "active_window": active_child(sess), "dialogs": winapp.dialogs_of(sess.pid, sess.main)}


# ------------------------------------------------------------------ windows, forms, dialogs
def windows(pid: int | None = None) -> dict[str, Any]:
    sess = current(pid)
    tops = [{k: w[k] for k in ("handle", "title", "class", "enabled")} for w in winapp.windows_of(sess.pid)
            if w["class"] not in winapp.SPLASH_CLASSES and w["handle"] != sess.main]
    return {"main": sess.to_dict(), "top_level": tops, "mdi_children": mdi_children(sess)}


def window_controls(handle: int, visible_only: bool = True) -> dict[str, Any]:
    import win32gui

    controls = [{k: c[k] for k in ("handle", "class", "text", "enabled", "rect")} for c in winapp.child_controls(handle)
                if (c["visible"] or not visible_only)]
    for c in controls:
        if c["class"] in ("Edit", "TEdit", "CEdit4M", "TMemo", "RichEdit20W", "TRichEdit") and not c["text"]:
            c["text"] = winapp.window_text(c["handle"])
    return {"handle": handle, "title": win32gui.GetWindowText(handle), "class": win32gui.GetClassName(handle),
            "controls": [c for c in controls if c["text"] or c["class"] not in ("TPanel", "TAdvPanel", "TScrollBar")][:400]}


def _field_kind(class_name: str) -> str | None:
    if "CheckBox" in class_name:
        return "checkbox"
    if "RadioButton" in class_name:
        return "radio"
    if "ComboBox" in class_name or "LookupCombo" in class_name:
        return "combo"
    if "Edit" in class_name or "Memo" in class_name or "LookupSpin" in class_name:
        return "edit"
    return None


def _target_window(sess: Session, handle: int | None) -> int:
    if handle:
        return handle
    dialogs = winapp.dialogs_of(sess.pid, sess.main)
    return dialogs[0]["handle"] if dialogs else sess.main


def form_fields(handle: int | None = None, pid: int | None = None) -> dict[str, Any]:
    """Input controls of a form/dialog with their values and the OCR'd label left of / above each (as in adapt-mcp)."""
    import win32con
    import win32gui

    from . import ocr

    sess = current(pid)
    target = _target_window(sess, handle)
    fields = []
    for control in winapp.child_controls(target):
        kind = _field_kind(control["class"])
        if not kind or not control["visible"]:
            continue
        parent = win32gui.GetParent(control["handle"])
        if kind == "edit" and parent and "ComboBox" in win32gui.GetClassName(parent):
            continue
        value: Any = control["text"] or (winapp.window_text(control["handle"]) if kind == "edit" else "")
        if kind in ("checkbox", "radio"):
            value = bool(win32gui.SendMessage(control["handle"], win32con.BM_GETCHECK, 0, 0))
        fields.append({"handle": control["handle"], "kind": kind, "class": control["class"], "rect": list(control["rect"]), "value": value,
                       "caption": control["text"] if kind in ("checkbox", "radio") else None, "enabled": control["enabled"]})
    buffer = io.BytesIO()
    winapp.capture(target).save(buffer, format="PNG")
    left, top = win32gui.GetWindowRect(target)[:2]
    lines = []
    for line in ocr.recognize(buffer.getvalue()):
        lines.append([{"text": w["text"], "rect": [w["x"] + left, w["y"] + top, w["x"] + w["w"] + left, w["y"] + w["h"] + top]} for w in line["words"]])

    def overlap_y(a: list[float], b: list[float]) -> bool:
        return min(a[3], b[3]) - max(a[1], b[1]) > 0.3 * min(a[3] - a[1], b[3] - b[1])

    for field in fields:
        if field["caption"]:
            field["label"] = field["caption"]
            continue
        rect = field["rect"]
        row = sorted([w for ws in lines for w in ws if overlap_y(w["rect"], rect) and w["rect"][2] <= rect[0] + 4], key=lambda w: w["rect"][0])
        label = None
        if row:
            run = [row[-1]]
            for word in reversed(row[:-1]):
                if run[0]["rect"][0] - word["rect"][2] > 40:
                    break
                run.insert(0, word)
            if rect[0] - run[-1]["rect"][2] < 250:
                label = " ".join(w["text"] for w in run)
        if not label:
            above = [ws for ws in lines if ws and max(w["rect"][3] for w in ws) <= rect[1] + 2
                     and min(w["rect"][0] for w in ws) < rect[2] and max(w["rect"][2] for w in ws) > rect[0] - 200]
            if above:
                nearest = max(above, key=lambda ws: max(w["rect"][3] for w in ws))
                if rect[1] - max(w["rect"][3] for w in nearest) < 40:
                    label = " ".join(w["text"] for w in nearest)
        field["label"] = label
    return {"window": target, "title": win32gui.GetWindowText(target), "fields": fields, "buttons": winapp.describe_dialog(target)["buttons"]}


def set_form_fields(values: dict[str, Any], handle: int | None = None, pid: int | None = None) -> dict[str, Any]:
    """Fill fields by label (accent/case-insensitive prefix) or by control handle ('#123456'), with real input
    (click + Ctrl+A + typing + Tab), so KENAK validates and recalculates exactly as for a user."""
    import win32con
    import win32gui
    from pywinauto import mouse
    from pywinauto.keyboard import send_keys as _send

    from . import ocr

    sess = current(pid)
    info = form_fields(handle, pid)
    done, missing = [], []
    for key, value in values.items():
        field = None
        if str(key).startswith("#"):
            field = next((f for f in info["fields"] if f["handle"] == int(str(key)[1:])), None)
        else:
            wanted = ocr.norm(str(key))
            candidates = [f for f in info["fields"] if f.get("label") and ocr.norm(f["label"]).startswith(wanted)] \
                or [f for f in info["fields"] if f.get("label") and wanted in ocr.norm(f["label"])]
            field = candidates[0] if candidates else None
        if not field:
            missing.append(key)
            continue
        x0, y0, x1, y1 = field["rect"]
        if not winapp.is_foreground(sess.pid):
            winapp.focus(info["window"])
            time.sleep(0.2)
        if field["kind"] == "edit":
            mouse.click(coords=((x0 + x1) // 2, (y0 + y1) // 2))
            time.sleep(0.1)
            text = str(value).replace("{", "{{}").replace("}", "{}}").replace("+", "{+}").replace("^", "{^}").replace("%", "{%}").replace("~", "{~}")
            _send("^a{BACKSPACE}" + text + "{TAB}", with_spaces=True, pause=0.02)
        elif field["kind"] == "combo":
            index = win32gui.SendMessage(field["handle"], win32con.CB_FINDSTRING, -1, str(value))
            if index < 0:
                missing.append(f"{key}: '{value}' is not in the list")
                continue
            win32gui.SendMessage(field["handle"], win32con.CB_SETCURSEL, index, 0)
            ctrl_id = win32gui.GetDlgCtrlID(field["handle"])
            win32gui.SendMessage(win32gui.GetParent(field["handle"]), win32con.WM_COMMAND, (win32con.CBN_SELCHANGE << 16) | (ctrl_id & 0xFFFF), field["handle"])
        elif field["kind"] in ("checkbox", "radio") and bool(value) != bool(field["value"]):
            mouse.click(coords=(x0 + 8, (y0 + y1) // 2))
        time.sleep(0.2)
        done.append({"label": field.get("label"), "kind": field["kind"], "value": value})
    after = form_fields(handle or info["window"], pid) if done else info
    return {"set": done, "not_found": missing, "fields_now": [{"label": f.get("label"), "value": f["value"]} for f in after["fields"]]}


def respond_dialog(button: str, handle: int | None = None, edit_text: str | None = None, pid: int | None = None) -> dict[str, Any]:
    sess = current(pid)
    dialogs = winapp.dialogs_of(sess.pid, sess.main)
    target = next((d for d in dialogs if d["handle"] == handle), None) if handle else (dialogs[0] if dialogs else None)
    if not target:
        raise winapp.AppError("No dialog is open in KENAK." if not handle else f"No dialog {handle}. Open: {dialogs}")
    if edit_text is not None:
        edit = next((c for c in winapp.child_controls(target["handle"]) if c["visible"] and _field_kind(c["class"]) == "edit"), None)
        if edit:
            winapp.set_window_text(edit["handle"], edit_text)
    pressed = winapp.press_button(target["handle"], button)
    time.sleep(0.8)
    return {"pressed": pressed, "dialog": target, "dialogs_now": winapp.dialogs_of(sess.pid, sess.main)}


# ------------------------------------------------------------------ backstage («Αρχείο»)
def _ocr_window(handle: int) -> list[dict[str, Any]]:
    import win32gui

    from . import ocr

    buffer = io.BytesIO()
    winapp.capture(handle).save(buffer, format="PNG")
    left, top = win32gui.GetWindowRect(handle)[:2]
    return [{"text": line["text"], "x": line["rect"][0] + left, "y": line["rect"][1] + top,
             "cx": (line["rect"][0] + line["rect"][2]) // 2 + left, "cy": (line["rect"][1] + line["rect"][3]) // 2 + top} for line in ocr.recognize(buffer.getvalue())]


def _backstage_frame(sess: Session) -> dict[str, Any] | None:
    return next((w for w in winapp.windows_of(sess.pid) if w["class"] == "TFrameWindow"), None)


def _backstage_panes(frame: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """OCR of the backstage window: left pane (commands, x < 430 px) and right pane (sub-commands / recent files)."""
    left_edge = frame["rect"][0]
    lines = [t for t in _ocr_window(frame["handle"]) if len(t["text"].strip()) > 1]
    return [t for t in lines if t["x"] - left_edge < 430], [t for t in lines if t["x"] - left_edge >= 430]


def _pick(lines: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    from . import ocr

    key = ocr.norm(wanted)
    return (next((t for t in lines if ocr.norm(t["text"]) == key), None) or next((t for t in lines if ocr.norm(t["text"]).startswith(key)), None)
            or next((t for t in lines if key in ocr.norm(t["text"])), None))


def backstage(item: str | None = None, sub_item: str | None = None, close: bool = False, pid: int | None = None) -> dict[str, Any]:
    """The «Αρχείο» backstage of KENAK (a TFrameWindow over the main form).

    Verified 05/11/2026: it opens only with a real click on «Αρχείο» (KENAK comes to the front); its entries —
    Νέα Μελέτη, Επιλογή Μελέτης, Αποθήκευση Μελέτης (Ως), Ενημέρωση από Σχέδιο, Δημιουργία σεναρίου, Εισαγωγή
    στοιχείων ταυτότητας κτηρίου από XML, Έξοδος Σε (→ Αρχείο XML Κτηρίου, Αρχείο Εξοικονομώ …), Εκτύπωση,
    Εξαγωγή, Έξοδος — react to posted clicks, read with OCR.
    """
    from pywinauto import mouse

    sess = current(pid)
    frame = _backstage_frame(sess)
    if close:
        if frame:
            winapp.post_key(frame["handle"], "ESC")
            time.sleep(0.6)
            if _backstage_frame(sess):
                winapp.virtual_click(frame["handle"], 30, 10)
        return {"closed": not bool(_backstage_frame(sess))}
    if not frame:
        shape = next((c for c in winapp.child_controls(sess.main) if c["class"] == "TAdvShapeButton"), None)
        if not shape:
            raise winapp.AppError("The «Αρχείο» button was not found.")
        x0, y0, x1, y1 = shape["rect"]
        winapp.focus(sess.main)
        time.sleep(0.3)
        mouse.click(coords=((x0 + x1) // 2, (y0 + y1) // 2))
        for _ in range(20):
            time.sleep(0.2)
            frame = _backstage_frame(sess)
            if frame:
                break
        if not frame:
            raise winapp.AppError("The «Αρχείο» backstage did not open (is a dialog open in KENAK?).")
        time.sleep(0.6)
    left, right = _backstage_panes(frame)
    clicked = []
    for wanted, pane in ((item, "left"), (sub_item, "right")):
        if not wanted:
            continue
        lines = left if pane == "left" else right
        hit = _pick(lines, wanted)
        if not hit:
            raise winapp.AppError(f"No backstage entry «{wanted}» in the {pane} pane. Entries: {[t['text'] for t in lines]}")
        before = {w["handle"] for w in winapp.windows_of(sess.pid)}
        winapp.virtual_click_screen(frame["handle"], hit["cx"], hit["cy"])
        time.sleep(1.5)
        clicked.append(hit["text"])
        frame = _backstage_frame(sess)
        if not frame:  # the command ran and closed the backstage (dialog, save …)
            new = [w for w in winapp.windows_of(sess.pid) if w["handle"] not in before]
            return {"clicked": clicked, "backstage_open": False, "new_windows": [{k: w[k] for k in ("handle", "title", "class")} for w in new],
                    "dialogs": winapp.dialogs_of(sess.pid, sess.main)}
        left, right = _backstage_panes(frame)
    return {"clicked": clicked, "backstage_open": True, "entries": [t["text"] for t in left], "right_pane": [t["text"] for t in right],
            "dialogs": winapp.dialogs_of(sess.pid, sess.main),
            "note": "item = left entry, sub_item = right-pane entry (e.g. item='Έξοδος Σε', sub_item='Αρχείο XML Κτηρίου'); close=true leaves."}


# ------------------------------------------------------------------ property grids («Στοιχεία Κτιρίου» …)
def property_grid(handle: int | None = None, pid: int | None = None) -> dict[str, Any]:
    """Rows «label | value» of a 4M property-grid form (e.g. «Στοιχεία Κτιρίου»: Πόλη, Αριθμός Θερμικών Ζωνών,
    Κλιματική Ζώνη …) by OCR of the window image (PrintWindow: works even when covered). Ported from adapt-mcp."""
    import win32gui

    from . import ocr

    sess = current(pid)
    target = _target_window(sess, handle)
    controls = winapp.child_controls(target)
    grids = [c for c in controls if c["visible"] and ("Grid" in c["class"] or c["class"].endswith(("Obj", "ObjNoTMS")))]
    left, top = win32gui.GetWindowRect(target)[:2]
    image = winapp.capture(target)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    lines = ocr.recognize(buffer.getvalue())
    grid = max(grids, key=lambda c: (c["rect"][2] - c["rect"][0]) * (c["rect"][3] - c["rect"][1])) if grids else None
    gx0, gy0, gx1, gy1 = (grid["rect"][0] - left, grid["rect"][1] - top, grid["rect"][2] - left, grid["rect"][3] - top) if grid \
        else (0, 0, image.width, image.height)
    inside = [l for l in lines if gy0 <= (l["rect"][1] + l["rect"][3]) / 2 <= gy1 and gx0 <= l["rect"][0] <= gx1]
    starts = sorted(l["rect"][0] for l in inside)
    split = None
    if len(starts) > 1:
        gaps = [(starts[i + 1] - starts[i], (starts[i] + starts[i + 1]) / 2) for i in range(len(starts) - 1)]
        split = max(gaps)[1]
    rows: dict[int, dict[str, Any]] = {}
    for line in sorted(inside, key=lambda l: (l["rect"][1], l["rect"][0])):
        cy = (line["rect"][1] + line["rect"][3]) // 2
        key = next((k for k in rows if abs(k - cy) <= 8), cy)
        row = rows.setdefault(key, {"label": "", "value": "", "y": cy + top})
        side = "label" if split is None or line["rect"][0] < split else "value"
        row[side] = (row[side] + " " + line["text"]).strip()
    items = [r for r in sorted(rows.values(), key=lambda r: r["y"]) if r["label"]]
    tabs = [c["text"] for c in controls if c["class"] in ("TTabSheet", "TAdvOfficePage") and c["text"]]
    return {"window": target, "title": win32gui.GetWindowText(target), "rows": [{"label": r["label"], "value": r["value"]} for r in items],
            "_row_y": [r["y"] for r in items], "tabs": tabs, "buttons": winapp.describe_dialog(target)["buttons"],
            "note": "Visible rows only (scroll for more). Checkboxes and colours are not text: check them on kenak_screenshot."}


def set_property(values: dict[str, Any], handle: int | None = None, pid: int | None = None) -> dict[str, Any]:
    """Type values into a property-grid form: click the value cell of the row whose label matches, type, ↓ (Enter
    would press the form's default Ok). Rows with a «…» picker or a list take their own choice — reported, not typed."""
    import win32gui
    from pywinauto import mouse
    from pywinauto.keyboard import send_keys as _send

    from . import ocr

    sess = current(pid)
    info = property_grid(handle, pid)
    target = info["window"]
    grids = [c for c in winapp.child_controls(target) if c["visible"] and ("Grid" in c["class"] or c["class"].endswith(("Obj", "ObjNoTMS")))]
    grid_rect = max(grids, key=lambda c: c["rect"][2] - c["rect"][0])["rect"] if grids else win32gui.GetWindowRect(target)
    done, missing = [], []
    for key, value in values.items():
        wanted = ocr.norm(str(key))
        index = next((i for i, r in enumerate(info["rows"]) if ocr.norm(r["label"]).startswith(wanted)), None)
        if index is None:
            index = next((i for i, r in enumerate(info["rows"]) if wanted in ocr.norm(r["label"])), None)
        if index is None:
            missing.append(key)
            continue
        x = grid_rect[0] + int((grid_rect[2] - grid_rect[0]) * 0.62)
        winapp.focus(target)
        time.sleep(0.2)
        mouse.click(coords=(x, info["_row_y"][index]))
        time.sleep(0.3)
        text = str(value).replace("{", "{{}").replace("}", "{}}").replace("+", "{+}").replace("^", "{^}").replace("%", "{%}").replace("~", "{~}")
        _send("^a" + text + "{DOWN}", with_spaces=True, pause=0.03)
        time.sleep(0.4)
        done.append({"label": info["rows"][index]["label"], "value": value})
    after = property_grid(target, pid)
    after.pop("_row_y", None)
    return {"set": done, "not_found": missing, "rows_now": after["rows"], "dialogs": winapp.dialogs_of(sess.pid, sess.main)}


# ------------------------------------------------------------------ zone / level / space tree (Φύλλο Υπολογισμού)
def tree(select: str | None = None, pid: int | None = None) -> dict[str, Any]:
    """Items of the tree of the active window (Φύλλο Υπολογισμού: κτίριο → ζώνες / επίπεδα → χώροι), and with
    *select* make an item current (TVM_SELECTITEM, no mouse). Item texts are «α/α \\b name \\b value» in 4M trees."""
    from pywinauto.controls.common_controls import TreeViewWrapper

    sess = current(pid)
    trees = [c for c in winapp.child_controls(sess.main) if c["visible"] and c["class"] in ("TMultiTreeView", "TTreeView")]
    if not trees:
        raise winapp.AppError("No tree is visible: open «Φύλλο Υπολογισμού» first (kenak_ribbon_click).")
    handle = trees[0]["handle"]
    items: list[dict[str, Any]] = []

    def walk(element: Any, depth: int) -> None:
        parts = [p.strip() for p in element.text().split("\x08")]
        entry = {"name": parts[1] if len(parts) > 1 else parts[0], "depth": depth, "selected": element.is_selected(), "_elem": element}
        if len(parts) > 1:
            entry["number"] = parts[0]
        if len(parts) > 2:
            entry["value"] = parts[2]
        items.append(entry)
        for child in element.children():
            walk(child, depth + 1)

    for root in TreeViewWrapper(handle).roots():
        walk(root, 0)
    if select:
        from . import ocr

        key = ocr.norm(select)
        hit = next((i for i in items if ocr.norm(i["name"]) == key or i.get("number") == select), None) \
            or next((i for i in items if key in ocr.norm(i["name"])), None)
        if not hit:
            raise winapp.AppError(f"No tree item «{select}». Items: {[i['name'] for i in items]}")
        hit["_elem"].select()
        time.sleep(0.8)
        return tree(None, pid) | {"selected_now": hit["name"]}
    return {"tree": handle, "items": [{k: v for k, v in i.items() if k != "_elem"} for i in items]}


def screenshot(handle: int | None = None, pid: int | None = None) -> bytes:
    sess = current(pid)
    return winapp.screenshot(handle or sess.main)
