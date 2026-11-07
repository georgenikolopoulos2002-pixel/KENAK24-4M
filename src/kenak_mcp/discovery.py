"""Discovery helpers: KENAK / GCAD installations, file reading, snapshot and diff of project folders.

The snapshot → change ONE value in KENAK → snapshot → diff cycle (from adapt-mcp) is how a binary
project field gets mapped without documentation. Everything here is read-only except snapshotting,
which only copies a project folder into <work>\\snapshots.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from . import fsutil
from .config import CONFIG, read_ini

SNAPSHOT_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\.]{1,64}$")
_MANIFEST = ".kenak_snapshot.json"


# ------------------------------------------------------------ installation
def _file_version(path: Path) -> str | None:
    if sys.platform != "win32" or not path.is_file():
        return None
    try:
        import win32api

        info = win32api.GetFileVersionInfo(str(path), "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:  # noqa: BLE001 - no version resource
        return None


def find_installation() -> dict[str, Any]:
    """What is installed: KENAK (exe, ini, modules, libraries, docs) and GCAD (exe, COM registration, building module)."""
    from . import kenak_projects

    kenak, gcad = Path(CONFIG.kenak_dir), Path(CONFIG.gcad_dir)
    enka = Path(CONFIG.enka_exe)
    out: dict[str, Any] = {
        "kenak": {
            "dir": str(kenak), "exists": kenak.is_dir(),
            "enka_exe": str(enka), "enka_version": _file_version(enka),
            "manager_exe": str(kenak / "KENAKMANAGER" / "KENAKManager.exe"),
            "ini": CONFIG.kenak_ini.get("CONFIG", {}),
            "modules": [m.to_dict() for m in kenak_projects.catalog().values()],
            "template_project": str(kenak / "KENAK.BLD"),
            "libraries_dir": CONFIG.kenak_libs_path,
            "firebird_dir": CONFIG.kenak_firebird_path,
            "help": [str(p) for p in [kenak / "ENKA" / "EnkaHelp.chm", kenak / "EDITHELP.chm"] if p.is_file()],
        },
        "gcad": {
            "dir": str(gcad), "exists": gcad.is_dir(),
            "icad_exe": CONFIG.gcad_exe, "icad_version": _file_version(Path(CONFIG.gcad_exe)),
            "automation_typelib": str(gcad / "IcadAuto.dll"),
            "building_module": [str(p) for p in sorted((gcad / "GCAD").glob("*.irx"))],
            "autogcad_ini": read_ini(gcad / "GCAD" / "Autogcad.ini"),
            "manuals": [str(p) for p in sorted(gcad.glob("*.pdf"))],
        },
    }
    return out


# ------------------------------------------------------------ files
def read_file(path: Path, mode: str = "text", offset: int = 0, length: int = 4096, encoding: str | None = None) -> dict[str, Any]:
    """Text (auto-detected encoding: utf-8 / cp1253 / utf-16) or hex dump of a slice of a file."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(max(0, offset))
        data = handle.read(max(1, min(length, 1_000_000)))
    if mode == "hex":
        return {"file": str(path), "size": size, "offset": offset, "length": len(data), "hex": fsutil.hexdump(data, offset)}
    enc = encoding or fsutil.detect_encoding(data) or "cp1253"
    return {"file": str(path), "size": size, "offset": offset, "length": len(data), "encoding": enc,
            "text": data.decode(enc, errors="replace"), "truncated": offset + len(data) < size}


# ------------------------------------------------------------ snapshots
def snapshots_root() -> Path:
    return CONFIG.sub("snapshots")


def snapshot_project(folder: Path, name: str | None) -> dict[str, Any]:
    name = name or f"{folder.name}_{datetime.now():%Y%m%d_%H%M%S}"
    if not SNAPSHOT_NAME_RE.match(name):
        raise ValueError("Snapshot name may only contain letters, digits, '_', '-', '.' (max 64 chars).")
    dest = snapshots_root() / name
    if dest.exists():
        raise ValueError(f"Snapshot '{name}' already exists. Choose another name or omit it for an automatic one.")
    shutil.copytree(folder, dest)
    manifest = {"name": name, "source": str(folder), "created": datetime.now().isoformat(timespec="seconds"),
                "file_count": len(list(fsutil.walk_files(dest, max_files=20000)))}
    (dest / _MANIFEST).write_text(fsutil.to_json(manifest), encoding="utf-8")
    return manifest


def list_snapshots() -> list[dict[str, Any]]:
    out = []
    for child in sorted(snapshots_root().iterdir()):
        manifest = child / _MANIFEST
        if child.is_dir() and manifest.is_file():
            try:
                out.append(json.loads(manifest.read_text(encoding="utf-8")))
            except Exception:  # noqa: BLE001
                out.append({"name": child.name})
    return out


def _resolve_snapshot_or_folder(ref: str) -> Path:
    candidate = snapshots_root() / ref
    if SNAPSHOT_NAME_RE.match(ref) and candidate.is_dir():
        return candidate
    return CONFIG.resolve_allowed(ref)


def _positional_ranges(old: bytes, new: bytes, max_ranges: int, context: int) -> list[dict[str, Any]]:
    ranges: list[dict[str, Any]] = []
    i, n = 0, len(old)
    while i < n and len(ranges) < max_ranges:
        if old[i] == new[i]:
            i += 1
            continue
        start = i
        while i < n and (old[i] != new[i] or (i + 1 < n and old[i + 1] != new[i + 1]) or (i + 2 < n and old[i + 2] != new[i + 2])):
            i += 1
        ranges.append({"op": "replace", "offset": start, "length": i - start,
                       "old_bytes": old[max(0, start - context): i + context].hex(" "), "new_bytes": new[max(0, start - context): i + context].hex(" ")})
    return ranges


def _binary_diff_ranges(old: bytes, new: bytes, max_ranges: int = 20, context: int = 8) -> list[dict[str, Any]]:
    if len(old) == len(new):
        return _positional_ranges(old, new, max_ranges, context)
    if max(len(old), len(new)) > 16_384:
        return [{"op": "resized", "old_len": len(old), "new_len": len(new), "note": "Different sizes and too large to align; use kenak_read_file mode='hex'."}]
    ranges = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            ranges.append({"op": tag, "old_offset": i1, "new_offset": j1, "old_bytes": old[max(0, i1 - context): i2 + context].hex(" "),
                           "new_bytes": new[max(0, j1 - context): j2 + context].hex(" ")})
            if len(ranges) >= max_ranges:
                break
    return ranges


def diff_snapshots(ref_a: str, ref_b: str, max_text_lines: int = 200, max_binary_bytes: int = 2_000_000) -> dict[str, Any]:
    a, b = _resolve_snapshot_or_folder(ref_a), _resolve_snapshot_or_folder(ref_b)
    files_a = {str(p.relative_to(a)): p for p in fsutil.walk_files(a, max_files=20000) if p.name not in (_MANIFEST, ".kenak_backup.json")}
    files_b = {str(p.relative_to(b)): p for p in fsutil.walk_files(b, max_files=20000) if p.name not in (_MANIFEST, ".kenak_backup.json")}
    changed: list[dict[str, Any]] = []
    unchanged = 0
    for rel in sorted(set(files_a) & set(files_b)):
        pa, pb = files_a[rel], files_b[rel]
        if pa.stat().st_size == pb.stat().st_size and fsutil.sha256_of(pa) == fsutil.sha256_of(pb):
            unchanged += 1
            continue
        entry: dict[str, Any] = {"file": rel, "size_before": pa.stat().st_size, "size_after": pb.stat().st_size}
        data_a, data_b = pa.read_bytes(), pb.read_bytes()
        enc = fsutil.detect_encoding(data_a) or fsutil.detect_encoding(data_b)
        if enc and data_a.count(0) < 8 and data_b.count(0) < 8:
            diff = list(difflib.unified_diff(data_a.decode(enc, "replace").splitlines(), data_b.decode(enc, "replace").splitlines(), lineterm="", n=2))
            entry.update(kind="text", encoding=enc, diff="\n".join(diff[:max_text_lines]), diff_truncated=len(diff) > max_text_lines)
        elif len(data_a) > max_binary_bytes or len(data_b) > max_binary_bytes:
            entry.update(kind="binary", note=f"Larger than {max_binary_bytes} bytes; byte diff skipped.")
        else:
            entry.update(kind="binary", changed_ranges=_binary_diff_ranges(data_a, data_b))
        changed.append(entry)
    return {"a": str(a), "b": str(b), "added": sorted(set(files_b) - set(files_a)), "removed": sorted(set(files_a) - set(files_b)),
            "unchanged_count": unchanged, "changed": changed,
            "hint": "Strings in 4M files are Delphi ShortStrings (1 length byte + cp1253 text, e.g. 05 '0.398'); numbers are often stored as such text."}
