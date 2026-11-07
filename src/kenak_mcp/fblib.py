"""(Adapted from adapt-mcp.) Read-only access to KENAK's Firebird libraries (LIBS\\DATAF\\DB*.FDB: building
materials, building elements, openings, climate data …).

KENAK ships the Firebird 4 client with its embedded engine (FIREBIRD\\64\\fbclient.dll + plugins\\engine13.dll).
This module calls that client directly through its C API (no Python driver to install). An embedded attachment
needs a user name but no password. Databases are always read from COPIES in a cache folder, because even a
read-only attachment updates the database header: KENAK's own files are never opened.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
from ctypes import POINTER, Structure, byref, c_char, c_char_p, c_double, c_float, c_int, c_short, c_uint, c_ushort, c_void_p
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import CONFIG

CACHE_DIR = Path(CONFIG.work_dir) / "libcache"
_META_TABLES = {"COLUMNPOSITIONS", "FLAGSTABLE", "WIDTHSTABLE", "CATEGORIES", "POSITIONS", "EXTRACOLUMNS", "EXTRADETAILCOLUMNS"}
_HIDDEN_COLUMNS = {"PICTURE", "PICTUREKIND", "FROZEN"}

_STATUS = ctypes.c_ssize_t * 20  # ISC_STATUS_ARRAY (intptr_t)
_HANDLE = c_uint  # FB_API_HANDLE

SQL_VARYING, SQL_TEXT, SQL_DOUBLE, SQL_FLOAT, SQL_LONG, SQL_SHORT = 448, 452, 480, 482, 496, 500
SQL_TIMESTAMP, SQL_BLOB, SQL_D_FLOAT, SQL_TYPE_TIME, SQL_TYPE_DATE, SQL_INT64 = 510, 520, 530, 560, 570, 580
SQL_INT128, SQL_BOOLEAN, SQL_NULL = 32752, 32764, 32766
_ISC_SEGMENT, _ISC_SEGSTR_EOF = 335544366, 335544367
_DPB = bytes([1, 28, 6]) + b"SYSDBA" + bytes([48, 4]) + b"UTF8"  # version1, user name (embedded: no password), lc_ctype
_TPB = bytes([3, 2, 8, 7])  # version3, concurrency, read only, nowait


class FirebirdError(Exception):
    pass


def library_dir() -> Path:
    return Path(CONFIG.kenak_libs_path)


def libraries() -> list[dict[str, Any]]:
    """Every library database of the installation: name (DBY2 …), size, last change."""
    return [{"name": f.stem.upper(), "size": f.stat().st_size, "modified": dt.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")}
            for f in sorted(library_dir().glob("*.[Ff][Dd][Bb]"))]


def _source(name: str) -> Path:
    stem = Path(name).stem.upper()
    source = next((f for f in library_dir().glob("*.[Ff][Dd][Bb]") if f.stem.upper() == stem), None)
    if source is None:
        raise FirebirdError(f"No library {stem} in {library_dir()}. Libraries: {', '.join(l['name'] for l in libraries())}")
    return source


def cached_copy(name: str, keep: bool = True) -> Path:
    """Copy of library *name* ('DBY2' or 'DBY2.FDB'): in the cache, refreshed when KENAK's file changes,
    or (keep=False) a throw-away copy in a temporary folder."""
    source = _source(name)
    if not keep:
        copy = Path(tempfile.mkdtemp(prefix="kenaklib_")) / source.name
        shutil.copy2(source, copy)
        return copy
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    copy = CACHE_DIR / f"{source.stem.upper()}.FDB"
    stat = source.stat()
    if not copy.exists() or copy.stat().st_size != stat.st_size or int(copy.stat().st_mtime) != int(stat.st_mtime):
        shutil.copy2(source, copy)
    return copy


@lru_cache(maxsize=None)
def enka_libraries() -> list[str]:
    """Libraries that KENAK's Enka.exe names in its code (DBA1, DBY3 …): the ones the ENKA module uses."""
    exe = Path(CONFIG.enka_exe)
    if not exe.is_file():
        return []
    existing = {l["name"] for l in libraries()}
    named = {m.decode() for m in re.findall(rb"DB[A-Z][0-9]{1,2}(?![0-9])", exe.read_bytes())} & existing
    return sorted(named, key=lambda n: (n[2], int(n[3:])))


def index(names: list[str] | None = None, refresh: bool = False) -> list[dict[str, Any]]:
    """Title, main table and number of entries of each library (all, or *names*). Kept in libcache/index.json
    and recomputed only for files that changed; libraries are read from throw-away copies."""
    path = CACHE_DIR / "index.json"
    try:
        known = {} if refresh else json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    wanted = [Path(n).stem.upper() for n in names] if names else [l["name"] for l in libraries()]
    out, changed = [], False
    for name in wanted:
        stat = _source(name).stat()
        entry = known.get(name)
        if not entry or entry.get("size") != stat.st_size or entry.get("mtime") != int(stat.st_mtime):
            with Library(name, keep=False) as lib:
                tables = lib.tables()
                main = lib.main_table(tables)
                counts = {t: lib.count(t) for t in tables if t not in _META_TABLES and not t.endswith(("_SA1", "_SA1EX"))}
                title = lib.query("SELECT FIRST 1 TABLENAME FROM FLAGSTABLE")["rows"] if "FLAGSTABLE" in tables else []
                entries = lib.entries(main) if main else 0
            entry = {"name": name, "title": title[0][0] if title else "", "table": main, "entries": entries,
                     "tables": counts, "size": stat.st_size, "mtime": int(stat.st_mtime)}
            known[name], changed = entry, True
        out.append(entry)
    if changed:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(known, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def read(name: str, table: str | None = None, search: str | None = None, max_rows: int = 50) -> dict[str, Any]:
    """Entries of one library table (default: its main table, rows with a description), optionally only those whose
    text contains *search* (case, accents and Greek/Latin look-alikes ignored). Empty and picture columns are dropped."""
    from .ocr import norm

    with Library(name) as lib:
        tables = lib.tables()
        target = table.strip().upper() if table else lib.main_table(tables)
        if target not in tables:
            raise FirebirdError(f"No table {target} in {lib.name}. Tables: {', '.join(tables)}")
        columns = lib.columns(target)
        where = " WHERE PERIGRAFH IS NOT NULL" if "PERIGRAFH" in columns and not table else ""
        order = " ORDER BY 1"
        result = lib.query(f'SELECT * FROM "{target}"{where}{order}', 100000)
    rows = result["rows"]
    if search:
        wanted = norm(search)
        rows = [r for r in rows if wanted in norm(" ".join(str(v) for v in r if v is not None))]
    keep = [i for i, c in enumerate(result["columns"])
            if c not in _HIDDEN_COLUMNS and "SORTINGTEMPORARY" not in c and any(r[i] not in (None, "", False) for r in rows)]
    return {"library": Path(name).stem.upper(), "table": target, "columns": [result["columns"][i] for i in keep],
            "rows": [[r[i] for i in keep] for r in rows[:max_rows]], "total": len(rows), "truncated": len(rows) > max_rows,
            "other_tables": [t for t in tables if t != target and t not in _META_TABLES and not t.endswith(("_SA1", "_SA1EX"))]}


class _TEB(Structure):
    _fields_ = [("db_ptr", c_void_p), ("tpb_len", c_int), ("tpb_ptr", c_char_p)]


def _xsqlvar(name_length: int) -> type[Structure]:
    class XSQLVAR(Structure):
        _fields_ = [("sqltype", c_short), ("sqlscale", c_short), ("sqlsubtype", c_short), ("sqllen", c_short),
                    ("sqldata", c_void_p), ("sqlind", POINTER(c_short)),
                    ("sqlname_length", c_short), ("sqlname", c_char * name_length),
                    ("relname_length", c_short), ("relname", c_char * name_length),
                    ("ownname_length", c_short), ("ownname", c_char * name_length),
                    ("aliasname_length", c_short), ("aliasname", c_char * name_length)]
    return XSQLVAR


@lru_cache(maxsize=None)
def _xsqlda(name_length: int, n: int) -> type[Structure]:
    class XSQLDA(Structure):
        _fields_ = [("version", c_short), ("sqldaid", c_char * 8), ("sqldabc", c_int), ("sqln", c_short),
                    ("sqld", c_short), ("sqlvar", _xsqlvar(name_length) * n)]
    return XSQLDA


_DLL_DIRS: list[Any] = []  # keeps os.add_dll_directory registrations alive


@lru_cache(maxsize=1)
def _client() -> Any:
    folder = Path(CONFIG.kenak_firebird_path) / ("64" if sys.maxsize > 2**32 else "32")
    if not (folder / "fbclient.dll").is_file():
        raise FirebirdError(f"KENAK's Firebird client was not found in {folder}.")
    os.environ["FIREBIRD"] = str(folder)  # root of this Firebird: firebird.conf, firebird.msg, plugins\engine13.dll
    _DLL_DIRS.append(os.add_dll_directory(str(folder)))
    client = ctypes.WinDLL(str(folder / "fbclient.dll"))
    for name in ("isc_attach_database", "isc_detach_database", "isc_start_multiple", "isc_rollback_transaction",
                 "isc_dsql_allocate_statement", "isc_dsql_prepare", "isc_dsql_describe", "isc_dsql_execute",
                 "isc_dsql_fetch", "isc_dsql_free_statement", "isc_open_blob2", "isc_get_segment", "isc_close_blob"):
        getattr(client, name).restype = ctypes.c_ssize_t
    client.fb_interpret.restype = c_int
    return client


class Library:
    """One library database (a cached copy), opened read-only: `with Library('DBY2') as lib: lib.tables()`."""

    _name_length: int | None = None  # METADATALENGTH of this client's XSQLVAR, found on first use

    def __init__(self, name: str, keep: bool = True) -> None:
        self.name = Path(name).stem.upper()
        self.keep = keep
        self.path = cached_copy(name, keep)
        self.fb = _client()
        self.status = _STATUS()
        self.db = _HANDLE(0)
        self.tr = _HANDLE(0)

    def __enter__(self) -> "Library":
        path = str(self.path).encode("mbcs")
        self._call("isc_attach_database", c_short(len(path)), path, byref(self.db), c_short(len(_DPB)), _DPB)
        teb = _TEB(c_void_p(ctypes.addressof(self.db)), len(_TPB), _TPB)
        self._call("isc_start_multiple", byref(self.tr), c_short(1), byref(teb))
        if Library._name_length is None:
            Library._name_length = self._probe_layout()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.tr.value:
            self.fb.isc_rollback_transaction(self.status, byref(self.tr))
        if self.db.value:
            self.fb.isc_detach_database(self.status, byref(self.db))
        if not self.keep:
            shutil.rmtree(self.path.parent, ignore_errors=True)

    # ------------------------------------------------------------------ C API plumbing
    def _call(self, function: str, *args: Any) -> int:
        result = getattr(self.fb, function)(self.status, *args)
        if self.status[0] == 1 and self.status[1] and result not in (_ISC_SEGMENT, _ISC_SEGSTR_EOF, 100):
            raise FirebirdError(f"{function}: {self._message()}")
        return result

    def _message(self) -> str:
        buffer = ctypes.create_string_buffer(1024)
        vector = ctypes.pointer(ctypes.cast(self.status, POINTER(ctypes.c_ssize_t)))
        parts = []
        while self.fb.fb_interpret(buffer, 1024, vector) > 0:
            parts.append(buffer.value.decode("utf-8", "replace"))
        return "; ".join(parts) or f"error {self.status[1]}"

    def _prepare(self, sql: str, name_length: int, n: int) -> tuple[_HANDLE, Structure]:
        stmt = _HANDLE(0)
        self._call("isc_dsql_allocate_statement", byref(self.db), byref(stmt))
        sqlda = _xsqlda(name_length, n)()
        sqlda.version, sqlda.sqln = 1, n
        text = sql.encode("utf-8")
        self._call("isc_dsql_prepare", byref(self.tr), byref(stmt), c_ushort(len(text)), text, c_ushort(3), byref(sqlda))
        if sqlda.sqld > n:  # more columns than allocated: describe again into a big enough XSQLDA
            count = sqlda.sqld
            sqlda = _xsqlda(name_length, count)()
            sqlda.version, sqlda.sqln = 1, count
            self._call("isc_dsql_describe", byref(stmt), c_ushort(1), byref(sqlda))
        return stmt, sqlda

    def _probe_layout(self) -> int:
        """XSQLVAR names are char[METADATALENGTH] — 68 since Firebird 4, 32 before. Describe a two-column query
        in a buffer big enough for either and see where the second column's name lands."""
        stmt, sqlda = self._prepare("SELECT RDB$RELATION_NAME, RDB$SYSTEM_FLAG FROM RDB$RELATIONS", 68, 2)
        self.fb.isc_dsql_free_statement(self.status, byref(stmt), c_ushort(2))
        raw = bytes(sqlda)
        for length in (68, 32):
            view = _xsqlda(length, 2).from_buffer_copy(raw[:ctypes.sizeof(_xsqlda(length, 2))])
            var = view.sqlvar[1]
            if var.sqlname[:var.sqlname_length] == b"RDB$SYSTEM_FLAG":
                return length
        raise FirebirdError("Unknown XSQLVAR layout in this Firebird client.")

    # ------------------------------------------------------------------ queries
    def query(self, sql: str, max_rows: int = 1000) -> dict[str, Any]:
        """Run one SELECT; returns {columns, rows, truncated}. The transaction is read-only."""
        if not sql.lstrip().upper().startswith(("SELECT", "WITH")):
            raise FirebirdError("Only SELECT queries are allowed on the libraries.")
        stmt, sqlda = self._prepare(sql, self._name_length or 68, 20)
        try:
            buffers, columns = [], []
            for var in sqlda.sqlvar[:sqlda.sqld]:
                base = var.sqltype & ~1
                size = var.sqllen + 2 if base == SQL_VARYING else max(var.sqllen, 8 if base == SQL_BLOB else 1)
                data, indicator = ctypes.create_string_buffer(size + 8), c_short(0)
                var.sqldata = ctypes.cast(data, c_void_p)
                var.sqlind = ctypes.pointer(indicator)
                var.sqltype = base | 1
                buffers.append((data, indicator, base, var.sqlscale, var.sqlsubtype, var.sqllen))
                columns.append((var.aliasname[:var.aliasname_length] or var.sqlname[:var.sqlname_length]).decode("utf-8", "replace"))
            self._call("isc_dsql_execute", byref(self.tr), byref(stmt), c_ushort(1), None)
            rows: list[list[Any]] = []
            truncated = False
            while True:
                if self._call("isc_dsql_fetch", byref(stmt), c_ushort(1), byref(sqlda)) == 100:
                    break
                if len(rows) >= max_rows:
                    truncated = True
                    break
                rows.append([self._value(*b) for b in buffers])
            return {"columns": columns, "rows": rows, "truncated": truncated}
        finally:
            self.fb.isc_dsql_free_statement(self.status, byref(stmt), c_ushort(2))

    def _value(self, data: Any, indicator: c_short, base: int, scale: int, subtype: int, length: int) -> Any:
        if indicator.value < 0:
            return None
        raw = data.raw
        if base == SQL_VARYING:
            return _text(raw[2:2 + int.from_bytes(raw[:2], "little")])
        if base == SQL_TEXT:
            return _text(raw[:length]).rstrip()
        if base in (SQL_SHORT, SQL_LONG, SQL_INT64, SQL_INT128):
            value = int.from_bytes(raw[:{SQL_SHORT: 2, SQL_LONG: 4, SQL_INT64: 8, SQL_INT128: 16}[base]], "little", signed=True)
            return value if scale >= 0 else round(value * 10.0 ** scale, -scale)
        if base == SQL_FLOAT:
            return round(c_float.from_buffer_copy(raw[:4]).value, 6)
        if base in (SQL_DOUBLE, SQL_D_FLOAT):
            return c_double.from_buffer_copy(raw[:8]).value
        if base == SQL_BOOLEAN:
            return bool(raw[0])
        if base == SQL_TYPE_DATE:
            return (dt.date(1858, 11, 17) + dt.timedelta(days=int.from_bytes(raw[:4], "little", signed=True))).isoformat()
        if base == SQL_TYPE_TIME:
            return _time(int.from_bytes(raw[:4], "little"))
        if base == SQL_TIMESTAMP:
            day = dt.date(1858, 11, 17) + dt.timedelta(days=int.from_bytes(raw[:4], "little", signed=True))
            return f"{day.isoformat()}T{_time(int.from_bytes(raw[4:8], 'little'))}"
        if base == SQL_BLOB:
            content = self._blob(raw[:8])
            return _text(content) if subtype == 1 else f"<binary {len(content)} bytes>"
        return f"<type {base}>"

    def _blob(self, blob_id: bytes) -> bytes:
        blob = _HANDLE(0)
        quad = (c_char * 8).from_buffer_copy(blob_id)
        self._call("isc_open_blob2", byref(self.db), byref(self.tr), byref(blob), byref(quad), c_ushort(0), None)
        chunks, buffer, actual = [], ctypes.create_string_buffer(32768), c_ushort(0)
        try:
            while self._call("isc_get_segment", byref(blob), byref(actual), c_ushort(32768), buffer) != _ISC_SEGSTR_EOF:
                chunks.append(buffer.raw[:actual.value])
        finally:
            self.fb.isc_close_blob(self.status, byref(blob))
        return b"".join(chunks)

    def tables(self) -> list[str]:
        result = self.query("SELECT TRIM(RDB$RELATION_NAME) FROM RDB$RELATIONS WHERE COALESCE(RDB$SYSTEM_FLAG, 0) = 0 ORDER BY 1")
        return [row[0] for row in result["rows"]]

    def columns(self, table: str) -> list[str]:
        result = self.query("SELECT TRIM(RDB$FIELD_NAME) FROM RDB$RELATION_FIELDS WHERE RDB$RELATION_NAME = "
                            f"'{_identifier(table)}' ORDER BY RDB$FIELD_POSITION")
        return [row[0] for row in result["rows"]]

    def count(self, table: str) -> int:
        return int(self.query(f'SELECT COUNT(*) FROM "{_identifier(table)}"')["rows"][0][0])

    def rows(self, table: str, max_rows: int = 200) -> dict[str, Any]:
        return self.query(f'SELECT * FROM "{_identifier(table)}"', max_rows)

    def entries(self, table: str) -> int:
        """Rows that hold an entry: with a description (PERIGRAFH), else all rows."""
        if "PERIGRAFH" in self.columns(table):
            return int(self.query(f'SELECT COUNT(*) FROM "{_identifier(table)}" WHERE PERIGRAFH IS NOT NULL')["rows"][0][0])
        return self.count(table)

    def main_table(self, tables: list[str]) -> str | None:
        """The library's own table: named in FLAGSTABLE (YPODOXEIS …), else the one with most described entries."""
        data = [t for t in tables if t not in _META_TABLES and not t.endswith(("_SA1", "_SA1EX", "_DESCRIPTION", "_DESCR"))
                and not t.startswith(("DETAIL", "DA4"))]
        if "FLAGSTABLE" in tables:
            named = self.query("SELECT FIRST 1 TABLENAME FROM FLAGSTABLE")["rows"]
            if named and named[0][0] and named[0][0].upper() in data:
                return named[0][0].upper()
        return max(data, key=self.entries, default=None)


def _identifier(name: str) -> str:
    if not name or any(ch in name for ch in "\"';"):
        raise FirebirdError(f"Invalid table name: {name!r}")
    return name.strip()


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1253", "replace")  # columns with character set NONE keep 4M's Greek code page


def _time(units: int) -> str:
    seconds, fraction = divmod(units, 10000)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" + (f".{fraction:04d}" if fraction else "")
