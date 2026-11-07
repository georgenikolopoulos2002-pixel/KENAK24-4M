"""Configuration for kenak_mcp.

Read from a JSON file (explicit paths), overridable by environment variables. Every path has a
sensible default discovered from the 4M installation itself (KENAK.INI, GCAD\\Autogcad.ini), so the
server works with an empty config on a standard install (C:\\4M\\KENAK24, C:\\4M\\GCAD24).

Lookup order for the config file:
    1. KENAK_MCP_CONFIG environment variable (full path to a .json file)
    2. <project root>/kenak_config.json   (next to pyproject.toml)
    3. <current working directory>/kenak_config.json

Keys (all optional):
    kenak_dir       KENAK installation folder (default C:\\4M\\KENAK24).
    gcad_dir        GCAD installation folder (default C:\\4M\\GCAD24).
    work_dir        Working folder: backups, snapshots, exports, caches, GCAD bridge (default: parent of kenak-mcp).
    projects_roots  More folders searched for *.BLD projects (KENAK.INI PROJECTSPATH is always searched).
    allowed_roots   Extra folders the server may read/write. ["*"] allows any path.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_FILENAME = "kenak_config.json"
PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # .../kenak-mcp


class PathNotAllowed(Exception):
    """Raised when a path is outside the configured allowed roots."""


def read_ini(path: Path) -> dict[str, dict[str, str]]:
    """Tiny tolerant INI reader (cp1253 / utf-8, duplicate keys allowed, comments with ';')."""
    sections: dict[str, dict[str, str]] = {}
    try:
        raw = path.read_bytes()
    except OSError:
        return sections
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1253", errors="replace")
    current = sections.setdefault("", {})
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1].strip().upper(), {})
        elif "=" in line:
            key, value = line.split("=", 1)
            current[key.strip().upper()] = value.strip()
    return sections


@dataclass
class Config:
    kenak_dir: str = r"C:\4M\KENAK24"
    gcad_dir: str = r"C:\4M\GCAD24"
    work_dir: str = str(PACKAGE_ROOT.parent)
    projects_roots: list[str] = field(default_factory=list)
    allowed_roots: list[str] = field(default_factory=list)
    config_file: str | None = None

    # ------------------------------------------------------------------ derived paths
    @property
    def kenak_ini(self) -> dict[str, dict[str, str]]:
        return read_ini(Path(self.kenak_dir, "KENAK.INI"))

    @property
    def kenak_projects_path(self) -> str | None:
        return self.kenak_ini.get("CONFIG", {}).get("PROJECTSPATH") or str(Path(self.kenak_dir, "PROJECTS"))

    @property
    def kenak_libs_path(self) -> str:
        return self.kenak_ini.get("CONFIG", {}).get("LIBSPATH") or str(Path(self.kenak_dir, "LIBS", "DATAF"))

    @property
    def kenak_firebird_path(self) -> str:
        return self.kenak_ini.get("CONFIG", {}).get("FIREBIRDPATH") or str(Path(self.kenak_dir, "FIREBIRD"))

    @property
    def enka_exe(self) -> str:
        return str(Path(self.kenak_dir, "ENKA", "Enka.exe"))

    @property
    def gcad_exe(self) -> str:
        return str(Path(self.gcad_dir, "Icad.exe"))

    def sub(self, name: str) -> Path:
        """A sub-folder of the working folder (created on demand): backups, snapshots, exports, libcache, gcad_bridge …"""
        path = Path(self.work_dir, name)
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ------------------------------------------------------------------ roots
    def effective_roots(self) -> list[Path]:
        """All folders the server is allowed to read/write."""
        roots: list[Path] = []
        for raw in [self.work_dir, self.kenak_dir, self.gcad_dir, self.kenak_projects_path, *self.projects_roots, *self.allowed_roots]:
            if not raw or raw == "*":
                continue
            try:
                roots.append(Path(raw).expanduser().resolve())
            except OSError:
                continue
        return roots

    def allow_any_path(self) -> bool:
        return "*" in self.allowed_roots

    def resolve_allowed(self, raw_path: str, *, must_exist: bool = True) -> Path:
        """Resolve *raw_path* and check it lies inside an allowed root (PathNotAllowed with an actionable message otherwise)."""
        if "\x00" in raw_path:
            raise PathNotAllowed("Path contains a null byte.")
        path = Path(raw_path).expanduser()
        try:
            resolved = path.resolve(strict=must_exist)
        except FileNotFoundError:
            raise PathNotAllowed(f"Path does not exist: {raw_path}. Use kenak_find_projects / kenak_project_overview to find the right path.") from None
        if self.allow_any_path():
            return resolved
        for root in self.effective_roots():
            if resolved == root or root in resolved.parents:
                return resolved
        allowed = "; ".join(str(r) for r in self.effective_roots())
        raise PathNotAllowed(f"Path is outside the allowed folders: {resolved}. Allowed: {allowed}. "
                             f"Add the folder to 'allowed_roots' in kenak_config.json if access is intended.")

    def to_public_dict(self) -> dict:
        return {
            "config_file": self.config_file,
            "kenak_dir": self.kenak_dir,
            "enka_exe": self.enka_exe,
            "kenak_projects_path": self.kenak_projects_path,
            "kenak_libs_path": self.kenak_libs_path,
            "gcad_dir": self.gcad_dir,
            "gcad_exe": self.gcad_exe,
            "work_dir": self.work_dir,
            "projects_roots": self.projects_roots,
            "allowed_roots": self.allowed_roots,
            "effective_roots": [str(r) for r in self.effective_roots()],
            "platform": sys.platform,
        }


def _find_config_file() -> Path | None:
    candidates = []
    if env_path := os.environ.get("KENAK_MCP_CONFIG"):
        candidates.append(Path(env_path))
    candidates.append(PACKAGE_ROOT / CONFIG_FILENAME)
    candidates.append(Path.cwd() / CONFIG_FILENAME)
    return next((c for c in candidates if c.is_file()), None)


def load_config() -> Config:
    cfg = Config()
    config_file = _find_config_file()
    if config_file is not None:
        try:
            data = json.loads(config_file.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[kenak_mcp] Could not read {config_file}: {exc}", file=sys.stderr)
            data = {}
        cfg.config_file = str(config_file)
        for key in ("kenak_dir", "gcad_dir", "work_dir"):
            if data.get(key):
                setattr(cfg, key, str(data[key]))
        for key in ("projects_roots", "allowed_roots"):
            if isinstance(data.get(key), list):
                setattr(cfg, key, [str(x) for x in data[key]])
    for env_key, attr in {"KENAK_DIR": "kenak_dir", "GCAD_DIR": "gcad_dir", "KENAK_WORK_DIR": "work_dir"}.items():
        if value := os.environ.get(env_key):
            setattr(cfg, attr, value)
    if extra := os.environ.get("KENAK_ALLOWED_ROOTS"):
        cfg.allowed_roots.extend(p for p in extra.split(";") if p)
    return cfg


CONFIG: Config = load_config()
