"""(Vendored from adapt-mcp.) Low-level file helpers shared by all tools.

ADAPT is a Greek Windows application, so text files are frequently encoded in
Windows-1253 (cp1253) rather than UTF-8. Encoding detection therefore tries
BOM → UTF-8 → UTF-16 → cp1253 before giving up and calling a file binary.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

TEXT_EXTENSIONS = {
    ".txt", ".csv", ".ini", ".cfg", ".dat", ".log", ".xml", ".json", ".htm", ".html",
    ".rtf", ".prn", ".lst", ".out", ".inp", ".def", ".tab", ".lib",
}
BINARY_HINT_EXTENSIONS = {".exe", ".dll", ".ocx", ".tlb", ".olb", ".bin", ".mdb", ".accdb", ".db", ".dbf"}
_CONTROL_BYTES = bytes(b for b in range(0x00, 0x20) if b not in (0x09, 0x0A, 0x0D, 0x0C))


def utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def human_size(num: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ------------------------------------------------------------------ encoding
def detect_encoding(data: bytes) -> str | None:
    """Return the most plausible text encoding of *data*, or None if binary."""
    if not data:
        return "utf-8"
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    sample = data[:65536]
    # UTF-16 without BOM: every other byte is 0x00 for Latin/Greek text.
    if len(sample) >= 4 and sample[1::2].count(0) > len(sample) // 2 - 2 and sample[0::2].count(0) < len(sample) // 20:
        return "utf-16-le"
    null_ratio = sample.count(0) / len(sample)
    if null_ratio > 0.02:
        return None
    control_ratio = sum(sample.count(b) for b in _CONTROL_BYTES) / len(sample)
    if control_ratio > 0.05:
        return None
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        sample.decode("cp1253")
        return "cp1253"
    except UnicodeDecodeError:
        return "latin-1" if control_ratio < 0.01 else None


def read_text_auto(path: Path, encoding: str | None = None) -> tuple[str, str]:
    """Read *path* as text. Returns (text, encoding_used)."""
    data = path.read_bytes()
    enc = encoding or detect_encoding(data)
    if enc is None:
        raise ValueError("File looks binary; use mode='hex' to inspect it.")
    return data.decode(enc, errors="replace"), enc


def hexdump(data: bytes, start_offset: int = 0, width: int = 16) -> str:
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i : i + width]
        hex_part = " ".join(f"{b:02x}" for b in chunk).ljust(width * 3 - 1)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{start_offset + i:08x}  {hex_part}  |{ascii_part}|")
    return "\n".join(lines)


# ------------------------------------------------------------------ sniffing
def sniff_file(path: Path, preview_lines: int = 3, max_preview_chars: int = 160) -> dict[str, Any]:
    """Describe one file: size, type guess, encoding, short preview."""
    stat = path.stat()
    info: dict[str, Any] = {
        "name": path.name,
        "ext": path.suffix.lower(),
        "size": stat.st_size,
        "size_human": human_size(stat.st_size),
        "modified": utc_iso(stat.st_mtime),
    }
    if stat.st_size == 0:
        info.update(kind="empty", encoding=None, preview="")
        return info
    with path.open("rb") as fh:
        head = fh.read(8192)
    enc = detect_encoding(head)
    if enc is None or path.suffix.lower() in BINARY_HINT_EXTENSIONS:
        info.update(kind="binary", encoding=None, preview=head[:16].hex(" "))
        if head[:2] == b"MZ":
            info["kind"] = "binary (Windows executable/DLL)"
        elif head[:4] == b"PK\x03\x04":
            info["kind"] = "zip-container (xlsx/docx or archive)"
        elif head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            info["kind"] = "OLE compound file (legacy .doc/.xls/.mdb)"
        elif head[:5] == b"{\\rtf":
            info["kind"] = "rtf"
        return info
    text = head.decode(enc, errors="replace")
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()][:preview_lines]
    info.update(
        kind="text",
        encoding=enc,
        preview=" ⏎ ".join(ln[:max_preview_chars] for ln in lines),
    )
    return info


def walk_files(root: Path, max_files: int = 2000) -> Iterable[Path]:
    count = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in sorted(filenames):
            yield Path(dirpath) / name
            count += 1
            if count >= max_files:
                return


# ------------------------------------------------------------------ output
def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_(no rows)_"
    def cell(value: Any) -> str:
        text = "" if value is None else str(value)
        return text.replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(out)


def to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def paginate(items: list[Any], limit: int, offset: int) -> dict[str, Any]:
    page = items[offset : offset + limit]
    has_more = offset + len(page) < len(items)
    return {
        "total": len(items),
        "count": len(page),
        "offset": offset,
        "has_more": has_more,
        "next_offset": offset + len(page) if has_more else None,
        "items": page,
    }
