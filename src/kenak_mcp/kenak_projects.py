"""KENAK projects (μελέτες): module catalog, discovery, overview, backups, creation from a template.

A 4M KENAK project is a folder ``<name>.BLD`` (the same convention as ADAPT). The installation
describes its modules in two cp1253 text files:

* ``kenakData.txt`` — one line per module shown in KENAK Manager:
  ``Ενεργειακά - Κτίριο Αναφοράς|  ENKA| *.enka_bki| .enka_bki|  4|  0| |`` → Greek name, code, main file.
* ``kenaknames.txt`` — the files that belong to each module: a line with the code (``ENKA``), then
  tab-indented patterns where ``%`` is the project name and ``?`` a wildcard (``%.enka_bk?``); the
  last entry of a block without a dot is the module's sub-folder name inside the project (``ENKA``).

Every module is run by ``<kenak>\\ENKA\\Enka.exe "<project>.BLD"`` (verified for ENKA, 04/11/2026).
The project folder also holds the GCAD drawings of the building (*.dwg), the ΤΕΕ-ΚΕΝΑΚ XML export
(``SENARIO_XRHSH_*.xml``), the results tables (``Senaria_Apot*.xml``) and report data (``*.rtf_dat``).
"""

from __future__ import annotations

import ctypes
import fnmatch
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from . import fsutil
from .config import CONFIG

# ------------------------------------------------------------------ module catalog
@dataclass
class Module:
    code: str
    name_el: str
    main_ext: str | None = None
    manager_id: int | None = None
    project_patterns: list[str] = field(default_factory=list)
    subfolder: str | None = None
    launch_verified: bool = False

    def match_score(self, stem: str, filename: str) -> int | None:
        """Literal extension characters of the best matching pattern (more = more specific), None if none matches."""
        low = filename.lower()
        best: int | None = None
        for pattern in self.project_patterns:
            if fnmatch.fnmatch(low, pattern.replace("%", stem).lower()):
                literal = sum(1 for ch in pattern.replace("%", "") if ch not in "?*")
                best = literal if best is None else max(best, literal)
        return best

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "name_el": self.name_el, "main_ext": self.main_ext, "manager_id": self.manager_id,
                "subfolder": self.subfolder, "project_patterns": self.project_patterns, "launch_verified": self.launch_verified}


_KNOWN_NAMES = {"ENAP": "Ενεργειακή Απόδοση (παλαιά ενότητα)", "ENEP": "Ενεργειακή Επιθεώρηση (παλαιά ενότητα)"}


def _read_cp1253(path: Path) -> str:
    try:
        return path.read_bytes().decode("cp1253", errors="replace")
    except OSError:
        return ""


@lru_cache(maxsize=1)
def catalog() -> dict[str, Module]:
    """Modules of the KENAK installation (ENKA, EPKA, ENCY, ENAP, ENEP) with their file patterns."""
    root = Path(CONFIG.kenak_dir)
    mods: dict[str, Module] = {}
    for line in _read_cp1253(root / "kenakData.txt").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 4 and parts[1]:
            manager_id = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else None
            mods[parts[1].upper()] = Module(code=parts[1].upper(), name_el=parts[0], main_ext=parts[3] or None, manager_id=manager_id)
    current: Module | None = None
    for raw in _read_cp1253(root / "kenaknames.txt").splitlines():
        entry = raw.strip()
        if not entry:
            continue
        if not raw.startswith("\t"):
            code = entry.upper()
            current = mods.setdefault(code, Module(code=code, name_el=_KNOWN_NAMES.get(code, code)))
            continue
        if current is None:
            continue
        if "." in entry or "%" in entry or "*" in entry:
            current.project_patterns.append(entry)
        else:
            current.subfolder = entry
    if "ENKA" in mods:
        mods["ENKA"].launch_verified = True
    return mods


def resolve_module(code: str | None) -> Module:
    mods = catalog()
    wanted = (code or "ENKA").strip().upper()
    if wanted in mods:
        return mods[wanted]
    for module in mods.values():
        if wanted.lower() in module.name_el.lower():
            return module
    raise ValueError(f"Unknown KENAK module '{code}'. Modules: {', '.join(f'{m.code} ({m.name_el})' for m in mods.values())}")


# ------------------------------------------------------------------ discovery
_FILE_ATTRIBUTE_OFFLINE = 0x1000
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_SKIP_DIRS = {"$recycle.bin", "windows", "program files", "program files (x86)", "programdata", "appdata", ".git", "node_modules", ".venv"}


def is_cloud_placeholder(path: Path) -> bool:
    """True if *path* is an online-only cloud file (OneDrive / Dropbox) whose content is not on disk."""
    if sys.platform != "win32":
        return False
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))  # type: ignore[attr-defined]
    if attrs == 0xFFFFFFFF:
        return False
    return bool(attrs & (_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | _FILE_ATTRIBUTE_RECALL_ON_OPEN | _FILE_ATTRIBUTE_OFFLINE))


def search_roots() -> list[Path]:
    """Folders searched for *.BLD projects: KENAK.INI PROJECTSPATH + projects_roots + <work>/projects."""
    raws = [CONFIG.kenak_projects_path, *CONFIG.projects_roots, str(Path(CONFIG.work_dir, "projects"))]
    seen: set[str] = set()
    roots: list[Path] = []
    for raw in raws:
        if not raw:
            continue
        path = Path(raw).expanduser()
        if str(path).lower() in seen or not path.is_dir():
            continue
        seen.add(str(path).lower())
        roots.append(path)
    return roots


def _walk_bld(root: Path, max_depth: int) -> Iterable[Path]:
    if root.suffix.lower() == ".bld":
        yield root
        return
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.name.lower().endswith(".bld"):
                yield Path(entry.path)
            elif depth < max_depth and entry.name.lower() not in _SKIP_DIRS:
                stack.append((Path(entry.path), depth + 1))


def project_stem(folder: Path) -> str:
    return folder.name[:-4] if folder.name.lower().endswith(".bld") else folder.name


def find_projects(max_depth: int = 4, roots: list[Path] | None = None) -> list[Path]:
    found: dict[str, Path] = {}
    for root in roots or search_roots():
        for bld in _walk_bld(root, max_depth):
            found.setdefault(str(bld).lower(), bld)
    return sorted(found.values(), key=lambda p: str(p).lower())


def resolve_project(raw: str) -> Path:
    """Accept a full path (folder or a file inside it), or a bare project name found under the search roots."""
    candidate = Path(raw).expanduser()
    if candidate.is_absolute() or os.sep in raw or "/" in raw:
        folder = CONFIG.resolve_allowed(raw)
        if folder.is_file():
            folder = folder.parent
        if not folder.is_dir():
            raise ValueError(f"Not a project folder: {folder}")
        return folder
    wanted = raw.lower().removesuffix(".bld")
    hits = [p for p in find_projects() if project_stem(p).lower() == wanted]
    if not hits:
        raise ValueError(f"Project '{raw}' not found under {', '.join(map(str, search_roots()))}. Use kenak_find_projects, or pass the full path.")
    if len(hits) > 1:
        raise ValueError(f"Project name '{raw}' is ambiguous: {', '.join(map(str, hits))}. Pass the full path.")
    return CONFIG.resolve_allowed(str(hits[0]))


def _assign_files(folder: Path, stem: str) -> dict[str, list[Path]]:
    """Map every project file (root + module sub-folders) to the module whose pattern fits best."""
    mods = catalog()
    candidates: list[tuple[Path, str | None]] = []
    try:
        for entry in folder.iterdir():
            if entry.is_file():
                candidates.append((entry, None))
            elif entry.is_dir():
                owner = next((m.code for m in mods.values() if m.subfolder and m.subfolder.lower() == entry.name.lower()), None)
                if owner:
                    candidates.extend((sub, owner) for sub in entry.iterdir() if sub.is_file())
    except OSError:
        pass
    assigned: dict[str, list[Path]] = {}
    for path, owner in candidates:
        if path.suffix.lower() == ".dwg":
            continue  # drawings are listed apart: every module declares %.dwg
        best: tuple[int, str] | None = None
        for module in mods.values():
            score = module.match_score(stem, path.name)
            if score is None:
                continue
            score += 100 if module.code == owner else 0
            if best is None or score > best[0]:
                best = (score, module.code)
        if best:
            assigned.setdefault(best[1], []).append(path)
    return assigned


def _file_info(path: Path, folder: Path) -> dict[str, Any]:
    stat = path.stat()
    return {"name": str(path.relative_to(folder)), "size": stat.st_size, "modified": fsutil.utc_iso(stat.st_mtime),
            "online_only": is_cloud_placeholder(path)}


def _is_tee_xml(path: Path) -> bool:
    try:
        head = path.read_bytes()[:400]
    except OSError:
        return False
    return b"<BUILDING" in head or b"<ENR_IN" in head or b"<EPA_NR_PROJECT" in head


def overview(folder: Path) -> dict[str, Any]:
    """What a project contains: modules with data, GCAD drawings, ΤΕΕ-ΚΕΝΑΚ XML, results tables, reports, sub-folders."""
    stem = project_stem(folder)
    mods = catalog()
    assigned = _assign_files(folder, stem)
    modules_out = []
    for code, files in assigned.items():
        module = mods[code]
        main = [f for f in files if module.main_ext and f.name.lower() == (stem + module.main_ext).lower()]
        modules_out.append({"code": code, "name_el": module.name_el, "has_main_file": bool(main), "file_count": len(files),
                            "last_modified": fsutil.utc_iso(max(f.stat().st_mtime for f in files)),
                            "files": [_file_info(f, folder) for f in sorted(files)]})
    modules_out.sort(key=lambda m: m["last_modified"], reverse=True)
    top = [p for p in folder.iterdir() if p.is_file()]
    drawings = sorted([p for p in folder.rglob("*.dwg")], key=lambda p: str(p).lower())
    xmls = [p for p in top if p.suffix.lower() == ".xml"]
    tee = [p for p in xmls if _is_tee_xml(p)]
    results = [p for p in xmls if p.name.lower().startswith("senaria_apot")]
    reports = [p for p in top if p.suffix.lower() in (".rtf", ".rtf_dat", ".pdf", ".xls", ".xlsx", ".docx")]
    subfolders = [p.name for p in folder.iterdir() if p.is_dir()]
    online = [p for p in top if is_cloud_placeholder(p)]
    return {
        "project": stem,
        "path": str(folder),
        "modules": modules_out,
        "drawings": [_file_info(p, folder) for p in drawings],
        "tee_kenak_xml": [_file_info(p, folder) for p in tee],
        "results_tables": [_file_info(p, folder) for p in results],
        "other_xml": [_file_info(p, folder) for p in xmls if p not in tee and p not in results],
        "reports": [_file_info(p, folder) for p in reports],
        "sketches": [p.name for p in top if p.suffix.lower() in (".wmf", ".bmp", ".emf")],
        "subfolders": subfolders,
        "online_only_files": len(online),
        "hints": [
            "kenak_read_tee_xml reads the building model (zones, envelope, systems) from the ΤΕΕ-ΚΕΝΑΚ XML.",
            "kenak_read_results reads Senaria_Apot*.xml; kenak_read_report reads RTF reports / *.rtf_dat.",
            "gcad_open_drawing opens one of the drawings in GCAD.",
        ],
    }


def summary(folder: Path) -> dict[str, Any]:
    info = overview(folder)
    last = max([m["last_modified"] for m in info["modules"]] or [fsutil.utc_iso(folder.stat().st_mtime)])
    return {"project": info["project"], "path": info["path"],
            "modules": [m["code"] + ("" if m["has_main_file"] else " (partial)") for m in info["modules"]],
            "drawings": len(info["drawings"]), "tee_kenak_xml": len(info["tee_kenak_xml"]), "last_modified": last,
            "online_only_files": info["online_only_files"]}


# ------------------------------------------------------------------ backups
_SAFE_RE = re.compile(r"[^A-Za-z0-9_\-\.]+")
_MANIFEST = ".kenak_backup.json"


def backups_root() -> Path:
    return CONFIG.sub("backups")


def backup_project(folder: Path, reason: str = "manual") -> dict[str, Any]:
    """Copy the whole project folder to <work>/backups/<stem>_<timestamp>_<reason>. Never touches the project."""
    stem = _SAFE_RE.sub("_", project_stem(folder)) or "project"
    dest = backups_root() / f"{stem}_{datetime.now():%Y%m%d_%H%M%S}_{_SAFE_RE.sub('_', reason)[:30]}"
    offline = [p for p in fsutil.walk_files(folder, max_files=20000) if is_cloud_placeholder(p)]
    if offline:
        raise ValueError(f"{len(offline)} files of {folder} are online-only cloud placeholders (e.g. {offline[0].name}); "
                         f"download them before backing up or editing.")
    shutil.copytree(folder, dest)
    files = list(fsutil.walk_files(dest, max_files=20000))
    manifest = {"backup": str(dest), "source": str(folder), "reason": reason, "created": datetime.now().isoformat(timespec="seconds"),
                "file_count": len(files), "size": fsutil.human_size(sum(f.stat().st_size for f in files))}
    (dest / _MANIFEST).write_text(fsutil.to_json(manifest), encoding="utf-8")
    return manifest


def list_backups(name_filter: str | None = None) -> list[dict[str, Any]]:
    out = []
    for child in sorted(backups_root().iterdir(), reverse=True):
        manifest = child / _MANIFEST
        if child.is_dir() and manifest.is_file() and (not name_filter or name_filter.lower() in child.name.lower()):
            try:
                out.append(json.loads(manifest.read_text(encoding="utf-8")))
            except Exception:  # noqa: BLE001
                out.append({"backup": str(child)})
    return out


def restore_backup(backup: str, confirm: bool = False) -> dict[str, Any]:
    """Put a backup back in place of its source project (the current state is backed up first)."""
    path = Path(backup)
    if not path.is_absolute():
        path = backups_root() / backup
    path = CONFIG.resolve_allowed(str(path))
    manifest = json.loads((path / _MANIFEST).read_text(encoding="utf-8"))
    source = Path(manifest["source"])
    plan = {"backup": str(path), "restores_to": str(source), "backup_created": manifest.get("created")}
    if not confirm:
        return {**plan, "status": "dry_run", "note": "Nothing changed. Call again with confirm=true (KENAK must not have the project open)."}
    safety = backup_project(source, "before_restore")["backup"] if source.exists() else None
    if source.exists():
        shutil.rmtree(source)
    shutil.copytree(path, source, ignore=shutil.ignore_patterns(_MANIFEST))
    return {**plan, "status": "restored", "previous_state_backup": safety}


# ------------------------------------------------------------------ creation
def create_project(name: str, template: str | None = None, dest_root: str | None = None) -> dict[str, Any]:
    """New project = copy of a template project with its files renamed <template>* → <name>*.

    Default template: the empty <kenak>\\KENAK.BLD that the installation ships. Open the result once in
    KENAK (kenak_open) to confirm it loads before relying on it.
    """
    if not re.match(r"^[A-Za-z0-9_\-\. ]{1,60}$", name):
        raise ValueError("Project name: Latin letters, digits, space, '_', '-', '.' (max 60).")
    source = resolve_project(template) if template else Path(CONFIG.kenak_dir, "KENAK.BLD")
    if not source.is_dir():
        raise ValueError(f"Template not found: {source}")
    root = CONFIG.resolve_allowed(dest_root or CONFIG.kenak_projects_path or str(source.parent))
    dest = root / f"{name}.BLD"
    if dest.exists():
        raise ValueError(f"{dest} already exists.")
    old = project_stem(source)
    shutil.copytree(source, dest)
    renamed = []
    for path in sorted(dest.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if not path.is_file():
            continue
        low = path.name.lower()
        if low.startswith(old.lower()) and len(path.name) > len(old) and (path.name[len(old)] in "._" or path.name[len(old)].isdigit()):
            target = path.with_name(name + path.name[len(old):])
            path.rename(target)
            renamed.append(str(target.relative_to(dest)))
    return {"created": str(dest), "template": str(source), "renamed_files": len(renamed), "examples": renamed[:12],
            "note": "Copied from the template; open it with kenak_open to confirm KENAK loads it."}
