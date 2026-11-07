"""High-level 4M GCAD operations on top of the command-line / LISP bridge (gcad_bridge.py).

Drawings are opened, saved and closed with GCAD's own commands (OPEN / QSAVE / SAVEAS / CLOSE) with
FILEDIA=0; when GCAD still shows a file dialog (the 4M building module turns FILEDIA back on when a
drawing opens) the dialog is filled in. Entities are read and written with LISP (entget / entmake /
entmod) — including the 4M building objects (WALL, WINDOW, COLUMN, BEAM: classes Db4MWall …) whose
data lives in their DXF groups and in XDATA of the AUTOBUILD / AUTOBASE applications.
"""

from __future__ import annotations

import math
import re
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from . import gcad_bridge as gb
from . import winapp
from .config import CONFIG

lisp_str, lisp_value = gb.lisp_str, gb.lisp_value


# ------------------------------------------------------------------ status / launch
def status() -> dict[str, Any]:
    from . import gcad_com

    found = gb.instances() if CONFIG.gcad_exe and Path(CONFIG.gcad_exe).is_file() else []
    out = []
    for inst in found:
        entry = inst.to_dict()
        entry["idle"] = gb.is_idle(inst) if inst.prompt else None
        entry["prompt"] = gb.prompt_text(inst).strip() if inst.prompt else None
        entry["dialogs"] = gb.dialogs(inst)
        out.append(entry)
    return {"running": bool(out), "instances": out, "gcad_exe": CONFIG.gcad_exe, "bridge_dir": str(gb.bridge_dir()),
            "com": gcad_com.status(),
            "hint": None if out else "GCAD is not running: gcad_launch starts it (optionally with a drawing)."}


def launch(drawing: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
    """Start GCAD 24 (visible), optionally opening a drawing, close its start page and wait for «Command:»."""
    winapp.require_windows()
    before = {i.pid for i in gb.instances()}
    args = [CONFIG.gcad_exe]
    if drawing:
        args.append(str(CONFIG.resolve_allowed(drawing)))
    proc = subprocess.Popen(args, cwd=CONFIG.gcad_dir)  # noqa: S603 - fixed executable from the config
    deadline = time.time() + timeout
    inst = None
    while time.time() < deadline:
        time.sleep(1.0)
        if proc.poll() is not None and not [i for i in gb.instances() if i.pid not in before]:
            raise gb.BridgeError(f"GCAD exited with code {proc.returncode} during start-up.")
        new = [i for i in gb.instances() if i.pid not in before and i.edit]
        if new:
            inst = new[0]
            break
    if not inst:
        raise gb.BridgeError(f"GCAD did not show its main window within {timeout:.0f}s.")
    closed = gb.dismiss_startup_dialogs(inst)
    idle = gb.wait_idle(gb.get(inst.pid), max(10.0, deadline - time.time()))
    inst = gb.get(inst.pid)
    return {"pid": inst.pid, "title": inst.title, "idle": idle, "closed_startup_dialogs": closed, "dialogs": gb.dialogs(inst),
            "open_drawings": gb.open_drawings(inst)}


# ------------------------------------------------------------------ file dialogs
_FILENAME_IDS = (1148, 1152, 1001)  # ComboBoxEx32 (Vista dialogs), Edit (old style), IntelliCAD custom


def fill_file_dialog(dialog: dict[str, Any], path: str, overwrite: bool = False) -> str:
    """Type *path* into a Windows file dialog and press its OK button (Αποθήκευση / Άνοιγμα)."""
    import win32con
    import win32gui

    controls = winapp.child_controls(dialog["handle"])
    edit = None
    for wanted in _FILENAME_IDS:
        box = next((c for c in controls if c["id"] == wanted and c["visible"]), None)
        if box:
            inner = next((c for c in winapp.child_controls(box["handle"]) if c["class"] == "Edit"), None)
            edit = inner["handle"] if inner else box["handle"] if box["class"] == "Edit" else None
            if edit:
                break
    if not edit:
        edit = next((c["handle"] for c in controls if c["class"] == "Edit" and c["visible"]), None)
    if not edit:
        raise gb.BridgeError(f"File dialog «{dialog['title']}»: file name box not found.")
    winapp.set_window_text(edit, path)
    ok = next((c for c in controls if c["id"] == 1 and c["visible"]), None)
    if ok:
        win32gui.SendMessageTimeout(ok["handle"], win32con.BM_CLICK, 0, 0, win32con.SMTO_ABORTIFHUNG, 3000)
    else:
        win32gui.PostMessage(dialog["handle"], win32con.WM_COMMAND, 1, 0)
    return f"{dialog['title']}: {path}"


def _settle_dialogs(pid: int, path: str | None, overwrite: bool, save_changes: bool | None, timeout: float = 30.0) -> list[str]:
    """Answer the dialogs a file command opens: file dialog → path, «replace?» → overwrite, «save changes?» → save_changes."""
    actions: list[str] = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        inst = gb.get(pid)
        found = gb.blocking_dialogs(inst)
        if not found:
            if gb.is_idle(inst):
                break
            time.sleep(0.3)
            continue
        dialog = found[0]
        text = " ".join(dialog["texts"]).lower()
        buttons = [winapp.norm_caption(b) for b in dialog["buttons"]]
        yes = {winapp.norm_caption(b) for b in ("Ναι", "Yes")}
        no = {winapp.norm_caption(b) for b in ("Όχι", "No")}
        if any(t in ("FolderView", "Όνομα αρ&χείου:", "File &name:") for t in dialog["texts"]) and path:
            actions.append(fill_file_dialog(dialog, path, overwrite))
            path = None  # only once
        elif ("υπάρχει" in text or "exists" in text or "αντικατ" in text or "replace" in text) and yes & set(buttons):
            pick = next(b for b in dialog["buttons"] if winapp.norm_caption(b) in (yes if overwrite else no))
            winapp.press_button(dialog["handle"], pick)
            actions.append(f"{dialog['title']}: {'overwrite' if overwrite else 'keep existing'}")
        elif save_changes is not None and yes & set(buttons) and no & set(buttons):
            pick = next(b for b in dialog["buttons"] if winapp.norm_caption(b) in (yes if save_changes else no))
            winapp.press_button(dialog["handle"], pick)
            actions.append(f"{dialog['title']}: {'save' if save_changes else 'discard changes'} ({' '.join(dialog['texts'])[:80]})")
            save_changes = None
        else:
            raise gb.BridgeError(f"Unexpected GCAD dialog: {dialog}. Answer it with gcad_dialog_respond.")
        time.sleep(0.8)
    return actions


def _quoted(path: str) -> str:
    return '"' + path.replace("\\", "/") + '"'


# ------------------------------------------------------------------ documents
def open_drawing(path: str, pid: int | None = None, timeout: float = 120.0) -> dict[str, Any]:
    file = CONFIG.resolve_allowed(path)
    inst = gb.get(pid)
    already = next((d for d in gb.open_drawings(inst) if Path(d["name"]).name.lower() == file.name.lower()), None)
    gb.eval_lisp('(setvar "FILEDIA" 0)', inst.pid)
    result = gb.command(f"_.OPEN\n{_quoted(str(file))}", inst.pid, timeout=timeout)
    actions = _settle_dialogs(inst.pid, str(file), False, None, timeout) if result["status"] != "done" else []
    inst = gb.get(inst.pid)
    return {"opened": str(file), "active_drawing": inst.active_drawing, "was_already_open": bool(already), "dialog_actions": actions,
            "history": result.get("history", [])[-12:], "open_drawings": gb.open_drawings(inst)}


def new_drawing(pid: int | None = None) -> dict[str, Any]:
    inst = gb.get(pid)
    before = len(gb.open_drawings(inst))
    gb.eval_lisp('(setvar "FILEDIA" 0)', inst.pid)
    result = gb.command("_.NEW", inst.pid, timeout=8)
    history = list(result.get("history", []))
    if result["status"] == "dialog":
        raise gb.BridgeError(f"NEW opened a dialog: {result.get('dialogs')}. Answer it with gcad_dialog_respond.")
    if result["status"] != "done" and len(gb.open_drawings(gb.get(inst.pid))) <= before:
        # with FILEDIA=0 NEW waits for the template name: Enter = default template (Gcad2K_GR.DWG)
        result = gb.command("", inst.pid, timeout=30, cancel_active=False)
        history += result.get("history", [])
    inst = gb.get(inst.pid)
    drawings = gb.open_drawings(inst)
    return {"created": len(drawings) > before, "active_drawing": inst.active_drawing, "history": history[-8:], "open_drawings": drawings}


_VERSION_PROMPT = re.compile(r"Έκδοση αρχείου|file version|version", re.I)
_NAME_PROMPT = re.compile(r"Αποθήκευση αρχείου ως|Save (drawing|file) as|όνομα αρχείου|file name", re.I)
_REPLACE_PROMPT = re.compile(r"αντικατ|replace|υπάρχει ήδη|already exists", re.I)


def save_drawing(path: str | None = None, overwrite: bool = False, pid: int | None = None) -> dict[str, Any]:
    inst = gb.get(pid)
    if path:
        target = CONFIG.resolve_allowed(path, must_exist=False)
        if target.exists() and not overwrite:
            raise ValueError(f"{target} exists. Pass overwrite=true to replace it.")
        gb.eval_lisp('(setvar "FILEDIA" 0)', inst.pid)
        result = gb.command("_.SAVEAS", inst.pid, timeout=20)
        history, answers, actions = list(result.get("history", [])), [], []
        # GCAD asks «Έκδοση αρχείου R2.5/…/A2018 <A2018>:» then «Αποθήκευση αρχείου ως (η επέκταση καθορίσει τον τύπο αρχείου) <…>:»
        for _ in range(6):
            if result["status"] != "waiting_for_input":
                break
            prompt = result.get("prompt", "")
            if _REPLACE_PROMPT.search(prompt):
                answer = "_Y" if overwrite else "_N"
            elif _NAME_PROMPT.search(prompt):
                answer = _quoted(str(target))
            elif _VERSION_PROMPT.search(prompt):
                answer = ""  # default: the newest DWG version offered
            else:
                gb.cancel(gb.get(inst.pid))
                raise gb.BridgeError(f"SAVEAS asked something unexpected: «{prompt}» (cancelled). History: {history[-6:]}")
            answers.append(f"{prompt[:60]} → {answer or 'Enter'}")
            result = gb.command(answer, inst.pid, timeout=60, cancel_active=False)
            history += result.get("history", [])
        if result["status"] not in ("done", "waiting_for_input"):
            actions = _settle_dialogs(inst.pid, str(target), overwrite, None, 60)
        time.sleep(0.5)
        return {"saved_as": str(target), "exists": target.exists(), "answers": answers, "dialog_actions": actions,
                "history": history[-8:], "active_drawing": gb.get(inst.pid).active_drawing}
    if not re.search(r"[\\/]", inst.active_drawing or "") and not gb.eval_lisp('(getvar "DWGTITLED")', inst.pid):
        raise ValueError("The drawing has never been saved: pass a path (save as).")
    gb.eval_lisp('(setvar "FILEDIA" 0)', inst.pid)
    result = gb.command("_.QSAVE", inst.pid, timeout=60)
    actions = _settle_dialogs(inst.pid, None, False, None, 30) if result["status"] != "done" else []
    return {"saved": gb.get(inst.pid).active_drawing, "dialog_actions": actions, "history": result.get("history", [])[-8:]}


def close_drawing(save: bool = False, pid: int | None = None) -> dict[str, Any]:
    inst = gb.get(pid)
    name = inst.active_drawing
    result = gb.command("_.CLOSE", inst.pid, timeout=10)
    actions: list[str] = []
    if result["status"] != "done":
        prompt = result.get("prompt", "")
        if result["status"] == "waiting_for_input" and re.search(r"(Ναι|Yes)", prompt):
            result = gb.command("_Y" if save else "_N", inst.pid, timeout=30, cancel_active=False)
        else:
            actions = _settle_dialogs(inst.pid, None, False, save, 30)
    inst = gb.get(inst.pid)
    return {"closed": name, "saved": save, "dialog_actions": actions, "active_drawing": inst.active_drawing, "open_drawings": gb.open_drawings(inst)}


def activate_drawing(name: str, pid: int | None = None) -> dict[str, Any]:
    """Make one of the open drawings the active one (MDI activation, like clicking its tab)."""
    import win32con
    import win32gui

    inst = gb.get(pid)
    drawings = gb.open_drawings(inst)
    wanted = name.lower()
    hit = next((d for d in drawings if d["name"].lower() == wanted), None) or next((d for d in drawings if wanted in d["name"].lower()), None)
    if not hit:
        raise ValueError(f"No open drawing matches '{name}'. Open: {[d['name'] for d in drawings]}")
    mdi = win32gui.GetParent(hit["handle"])
    win32gui.SendMessage(mdi, win32con.WM_MDIACTIVATE, hit["handle"], 0)
    time.sleep(0.5)
    return {"active_drawing": gb.get(inst.pid).active_drawing, "open_drawings": gb.open_drawings(gb.get(inst.pid))}


# ------------------------------------------------------------------ reading
def info(pid: int | None = None) -> dict[str, Any]:
    data = gb.call("(kmcp:info)", pid, timeout=120)
    data["entity_types"] = dict(sorted(data["entity_types"].items(), key=lambda kv: -int(kv[1])))
    data["entities_by_layer"] = dict(sorted(data["entities_by_layer"].items(), key=lambda kv: -int(kv[1]))[:80])
    return data


def _filter(types: list[str] | None, layers: list[str] | None, space: str | None = "Model") -> str:
    parts = []
    if types:
        parts.append(f"(cons 0 {lisp_str(','.join(t.upper() for t in types))})")
    if layers:
        parts.append(f"(cons 8 {lisp_str(','.join(layers))})")
    if space:
        parts.append(f"(cons 410 {lisp_str(space)})")
    return "(list " + " ".join(parts) + ")" if parts else "nil"


def _groups(dxf: list[list[Any]], code: int) -> list[Any]:
    return [v for c, v in dxf if c == code]


def _first(dxf: list[list[Any]], code: int, default: Any = None) -> Any:
    return next((v for c, v in dxf if c == code), default)


def summarize(entity: dict[str, Any]) -> dict[str, Any]:
    """Readable geometry of an entity from its DXF groups (the full list stays available with raw=true)."""
    dxf, kind = entity.get("dxf", []), entity.get("type")
    out: dict[str, Any] = {"handle": entity["handle"], "type": kind, "layer": entity.get("layer")}
    color = _first(dxf, 62)
    if color is not None:
        out["color"] = color
    if kind == "LINE":
        a, b = _first(dxf, 10), _first(dxf, 11)
        out.update(start=a, end=b, length=round(math.dist(a, b), 6))
    elif kind in ("CIRCLE", "ARC"):
        out.update(center=_first(dxf, 10), radius=_first(dxf, 40))
        if kind == "ARC":
            out.update(start_angle_deg=round(math.degrees(_first(dxf, 50, 0)), 4), end_angle_deg=round(math.degrees(_first(dxf, 51, 0)), 4))
    elif kind in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"):
        out.update(text=_first(dxf, 1), position=_first(dxf, 10), height=_first(dxf, 40), rotation_deg=round(math.degrees(_first(dxf, 50, 0) or 0), 4))
    elif kind == "LWPOLYLINE":
        pts = [p[:2] for p in _groups(dxf, 10)]
        closed = bool((_first(dxf, 70, 0) or 0) & 1)
        length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)) + (math.dist(pts[-1], pts[0]) if closed and len(pts) > 2 else 0)
        out.update(vertices=pts, closed=closed, length=round(length, 6), elevation=_first(dxf, 38))
        if closed and len(pts) > 2:
            out["area"] = round(abs(sum(pts[i][0] * pts[i - 1][1] - pts[i - 1][0] * pts[i][1] for i in range(len(pts)))) / 2, 6)
    elif kind in ("INSERT",):
        out.update(block=_first(dxf, 2), position=_first(dxf, 10), scale=[_first(dxf, 41, 1.0), _first(dxf, 42, 1.0), _first(dxf, 43, 1.0)],
                   rotation_deg=round(math.degrees(_first(dxf, 50, 0) or 0), 4))
    elif kind == "POINT":
        out["position"] = _first(dxf, 10)
    elif kind == "WALL":  # 4M Db4MWall: axis 10→11, group 41 = height (3.0 in the example), 40 = offset of the axis
        a, b = _first(dxf, 10), _first(dxf, 11)
        out.update(start=a, end=b, length=round(math.dist(a[:2], b[:2]), 4) if a and b else None, height=_first(dxf, 41),
                   axis_offset=_first(dxf, 40), note="4M wall (Db4MWall); height = DXF 41 as seen in the 4M example")
    elif kind in ("WINDOW", "DOOR"):
        out.update(block=_first(dxf, 2), position=_first(dxf, 10), codes=[v for v in _groups(dxf, 309) if v][:8])
    elif kind in ("COLUMN", "BEAM"):
        out.update(points=_groups(dxf, 10)[:12])
    if entity.get("xdata"):
        out["xdata_apps"] = list(entity["xdata"])
    return out


def list_entities(types: list[str] | None = None, layers: list[str] | None = None, space: str | None = "Model", limit: int = 50,
                  offset: int = 0, include_xdata: bool = False, raw: bool = False, pid: int | None = None) -> dict[str, Any]:
    data = gb.call(f"(kmcp:list-entities {_filter(types, layers, space)} {int(offset)} {int(limit)} {'T' if include_xdata else 'nil'})", pid, timeout=120)
    entities = data["entities"] if raw else [summarize(e) | ({"xdata": e["xdata"]} if include_xdata and e.get("xdata") else {}) for e in data["entities"]]
    total = int(data["total"])
    return {"total": total, "offset": offset, "count": len(entities), "has_more": offset + len(entities) < total,
            "next_offset": offset + len(entities) if offset + len(entities) < total else None, "entities": entities}


def get_entity(handle: str, include_xdata: bool = True, pid: int | None = None) -> dict[str, Any]:
    data = gb.call(f"(if (setq e (handent {lisp_str(handle)})) (kmcp:ent e {'T' if include_xdata else 'nil'}) (kmcp:json nil))", pid)
    if not data:
        raise ValueError(f"No entity with handle {handle} in the active drawing.")
    return {"summary": summarize(data), "entity": data}


# ------------------------------------------------------------------ writing
def _pt(p: list[float]) -> str:
    p = list(p) + [0.0] * (3 - len(p))
    return f"{float(p[0])!r} {float(p[1])!r} {float(p[2])!r}"


def _common(spec: dict[str, Any]) -> str:
    parts = []
    if spec.get("layer"):
        parts.append(f"(cons 8 {lisp_str(spec['layer'])})")
    if spec.get("color") is not None:
        parts.append(f"(cons 62 {int(spec['color'])})")
    if spec.get("linetype"):
        parts.append(f"(cons 6 {lisp_str(spec['linetype'])})")
    return " ".join(parts)


def _entmake(spec: dict[str, Any]) -> str:
    kind = spec.get("type", "").lower()
    common = _common(spec)
    if kind == "line":
        return f'(list (cons 0 "LINE") {common} (list 10 {_pt(spec["start"])}) (list 11 {_pt(spec["end"])}))'
    if kind == "circle":
        return f'(list (cons 0 "CIRCLE") {common} (list 10 {_pt(spec["center"])}) (cons 40 {float(spec["radius"])!r}))'
    if kind == "arc":
        return (f'(list (cons 0 "ARC") {common} (list 10 {_pt(spec["center"])}) (cons 40 {float(spec["radius"])!r}) '
                f'(cons 50 {math.radians(float(spec["start_angle"]))!r}) (cons 51 {math.radians(float(spec["end_angle"]))!r}))')
    if kind == "point":
        return f'(list (cons 0 "POINT") {common} (list 10 {_pt(spec["position"])}))'
    if kind in ("polyline", "lwpolyline", "rectangle"):
        if kind == "rectangle":
            (x1, y1), (x2, y2) = spec["corner1"][:2], spec["corner2"][:2]
            pts, closed = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]], True
        else:
            pts, closed = spec["points"], bool(spec.get("closed"))
        verts = " ".join(f"(list 10 {float(p[0])!r} {float(p[1])!r})" for p in pts)
        return (f'(list (cons 0 "LWPOLYLINE") (cons 100 "AcDbEntity") {common} (cons 100 "AcDbPolyline") (cons 90 {len(pts)}) '
                f'(cons 70 {1 if closed else 0}) (cons 38 {float(spec.get("elevation", 0.0))!r}) {verts})')
    if kind == "text":
        return (f'(list (cons 0 "TEXT") {common} (list 10 {_pt(spec["position"])}) (cons 40 {float(spec.get("height", 2.5))!r}) '
                f'(cons 1 {lisp_str(spec["text"])}) (cons 50 {math.radians(float(spec.get("rotation", 0)))!r}))')
    if kind == "mtext":
        return (f'(list (cons 0 "MTEXT") (cons 100 "AcDbEntity") {common} (cons 100 "AcDbMText") (list 10 {_pt(spec["position"])}) '
                f'(cons 40 {float(spec.get("height", 2.5))!r}) (cons 41 {float(spec.get("width", 0.0))!r}) (cons 1 {lisp_str(spec["text"])}))')
    if kind in ("insert", "block"):
        s = spec.get("scale", 1.0)
        sx, sy, sz = (s, s, s) if isinstance(s, (int, float)) else (list(s) + [1.0, 1.0])[:3]
        return (f'(list (cons 0 "INSERT") {common} (cons 2 {lisp_str(spec["block"])}) (list 10 {_pt(spec["position"])}) '
                f'(cons 41 {float(sx)!r}) (cons 42 {float(sy)!r}) (cons 43 {float(sz)!r}) (cons 50 {math.radians(float(spec.get("rotation", 0)))!r}))')
    raise ValueError(f"Unknown entity type '{spec.get('type')}'. Use line, polyline, rectangle, circle, arc, point, text, mtext, insert.")


def draw(entities: list[dict[str, Any]], pid: int | None = None) -> dict[str, Any]:
    """Create entities with entmake in the active drawing's model space; returns one handle (or error) per entity."""
    if not entities:
        raise ValueError("No entities given.")
    if len(entities) > 500:
        raise ValueError("At most 500 entities per call.")
    items = []
    for spec in entities:
        try:
            items.append(f"(if (entmake {_entmake(spec)}) (kmcp:json-str (cdr (assoc 5 (entget (entlast))))) \"null\")")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Entity {spec}: {exc}") from None
    body = '(strcat "[" (kmcp:join (list ' + " ".join(items) + ') ",") "]")'
    handles = gb.call(body, pid, timeout=120)
    failed = [entities[i] for i, h in enumerate(handles) if h is None]
    return {"created": len([h for h in handles if h]), "handles": handles, "failed": failed,
            "hint": "A failed entity usually names a layer/block/text style that does not exist; create it first (gcad_layer)." if failed else None}


def modify(handles: list[str], layer: str | None = None, color: int | None = None, text: str | None = None,
           move: list[float] | None = None, delete: bool = False, pid: int | None = None) -> dict[str, Any]:
    if not handles:
        raise ValueError("No handles given.")
    ops = []
    for handle in handles:
        h = lisp_str(handle)
        if delete:
            ops.append(f"(if (setq e (handent {h})) (progn (entdel e) \"deleted\") \"not found\")")
            continue
        steps = []
        if layer is not None:
            steps.append(f"(setq d (subst (cons 8 {lisp_str(layer)}) (assoc 8 d) d))")
        if color is not None:
            steps.append(f"(setq d (if (assoc 62 d) (subst (cons 62 {int(color)}) (assoc 62 d) d) (append d (list (cons 62 {int(color)})))))")
        if text is not None:
            steps.append(f"(if (assoc 1 d) (setq d (subst (cons 1 {lisp_str(text)}) (assoc 1 d) d)))")
        mod = f"(entmod d) " if steps else ""
        mv = f'(command "_.MOVE" e "" (list 0.0 0.0 0.0) (list {_pt(move)}))' if move else ""
        ops.append(f"(if (setq e (handent {h})) (progn (setq d (entget e)) {' '.join(steps)} {mod}{mv} \"ok\") \"not found\")")
    body = '(strcat "[" (kmcp:join (mapcar (quote kmcp:json-str) (list ' + " ".join(ops) + ')) ",") "]")'
    results = gb.call(body, pid, timeout=120)
    return {"results": dict(zip(handles, results))}


def layer(action: str, name: str | None = None, color: int | None = None, linetype: str | None = None, pid: int | None = None) -> Any:
    action = action.lower()
    if action == "list":
        return gb.call("(kmcp:layers)", pid)
    if not name:
        raise ValueError("Layer name required.")
    n = lisp_str(name)
    if action in ("create", "ensure"):
        body = (f'(progn (if (not (tblsearch "LAYER" {n})) (entmake (list (cons 0 "LAYER") (cons 100 "AcDbSymbolTableRecord") '
                f'(cons 100 "AcDbLayerTableRecord") (cons 2 {n}) (cons 70 0) (cons 62 {int(color or 7)}) (cons 6 {lisp_str(linetype or "Continuous")})))) '
                f'(kmcp:json (if (tblsearch "LAYER" {n}) {n})))')
    elif action == "set_current":
        body = f'(progn (setvar "CLAYER" {n}) (kmcp:json (getvar "CLAYER")))'
    elif action in ("on", "off", "freeze", "thaw", "lock", "unlock"):
        opt = {"on": "_ON", "off": "_OFF", "freeze": "_F", "thaw": "_T", "lock": "_LO", "unlock": "_U"}[action]
        body = f'(progn (command "_.-LAYER" "{opt}" {n} "") (kmcp:json {n}))'
    elif action == "color":
        body = f'(progn (command "_.-LAYER" "_C" "{int(color or 7)}" {n} "") (kmcp:json {n}))'
    else:
        raise ValueError("action: list, create, set_current, on, off, freeze, thaw, lock, unlock, color.")
    return {"layer": gb.call(body, pid), "layers": gb.call("(kmcp:layers)", pid)}


# ------------------------------------------------------------------ 4M building model
_FLOOR_RE = re.compile(r"_FL(\d{3})_", re.I)


def building_summary(pid: int | None = None, max_items: int = 200) -> dict[str, Any]:
    """The 4M building objects of the active drawing grouped by floor (from layer names BUILD_FL###_*):
    walls with axis, length and height, openings with their block and codes, columns, beams."""
    out: dict[str, Any] = {}
    floors: dict[str, Counter] = defaultdict(Counter)
    walls, openings = [], []
    for kind in ("WALL", "WINDOW", "DOOR", "COLUMN", "BEAM"):
        data = list_entities([kind], None, "Model", max_items, 0, False, False, pid)
        for e in data["entities"]:
            m = _FLOOR_RE.search(e.get("layer") or "")
            floor = f"FL{m.group(1)}" if m else "?"
            floors[floor][kind] += 1
            if kind == "WALL":
                walls.append({"floor": floor, **{k: e.get(k) for k in ("handle", "start", "end", "length", "height")}})
            elif kind in ("WINDOW", "DOOR"):
                openings.append({"floor": floor, **{k: e.get(k) for k in ("handle", "block", "position", "codes")}})
        out[kind.lower() + "_total"] = data["total"]
    by_floor = {f: dict(c) for f, c in sorted(floors.items())}
    wall_length = defaultdict(float)
    for w in walls:
        wall_length[w["floor"]] += w["length"] or 0.0
    return {"by_floor": by_floor, "wall_length_by_floor": {k: round(v, 3) for k, v in sorted(wall_length.items())},
            "walls": walls, "openings": openings, **out,
            "note": "Floors come from 4M layer names (BUILD_FL001_… = 1st level). Thermal bridges are on layers *_BRIDGES, "
                    "shading/sun data in HLIASMOS_* blocks; read them with gcad_list_entities (layers filter)."}


def screenshot(pid: int | None = None) -> bytes:
    inst = gb.get(pid)
    import win32gui

    if not win32gui.IsWindowVisible(inst.main):
        raise gb.BridgeError("This GCAD instance is hidden (started by automation); nothing to capture.")
    return winapp.screenshot(inst.main)
