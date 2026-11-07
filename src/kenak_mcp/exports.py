"""(Vendored from adapt-mcp.) Readers for ADAPT report exports (Excel, Word, RTF, CSV/TXT).

These work today, without knowing ADAPT's internal project format: ADAPT
exports its calculation reports (θερμικά φορτία, δίκτυα, υδραυλικά...) and we
parse the export. Each reader returns a list of *tables*; a table is
{"title": str, "headers": list[str] | None, "rows": list[list[Any]]}.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from . import fsutil

Table = dict[str, Any]
SUPPORTED = {".xlsx", ".xlsm", ".xls", ".docx", ".rtf", ".pdf", ".csv", ".txt", ".prn", ".lst"}


def _trim_rows(rows: list[list[Any]]) -> list[list[Any]]:
    """Drop empty trailing columns/rows so tables stay compact."""
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        return rows
    width = max(len(r) for r in rows)
    last_nonempty = 0
    for col in range(width):
        if any(col < len(r) and r[col] not in (None, "") for r in rows):
            last_nonempty = col
    return [list(r[: last_nonempty + 1]) + [None] * max(0, last_nonempty + 1 - len(r)) for r in rows]


def read_xlsx(path: Path, sheet: str | None, max_rows: int) -> list[Table]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    tables: list[Table] = []
    for ws in wb.worksheets:
        if sheet and ws.title != sheet:
            continue
        rows: list[list[Any]] = []
        total = 0
        for row in ws.iter_rows(values_only=True):
            total += 1
            if len(rows) < max_rows:
                rows.append(list(row))
        rows = _trim_rows(rows)
        tables.append({"title": ws.title, "headers": None, "rows": rows, "total_rows": total, "truncated": total > max_rows})
    if sheet and not tables:
        raise ValueError(f"Sheet '{sheet}' not found. Available: {', '.join(wb.sheetnames)}")
    return tables


def read_docx(path: Path, max_rows: int) -> list[Table]:
    import docx  # python-docx

    document = docx.Document(str(path))
    tables: list[Table] = []
    paragraphs = [p.text for p in document.paragraphs if p.text.strip()]
    if paragraphs:
        tables.append({"title": "Paragraphs", "headers": ["text"], "rows": [[p] for p in paragraphs[:max_rows]], "total_rows": len(paragraphs), "truncated": len(paragraphs) > max_rows})
    for index, table in enumerate(document.tables, start=1):
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        tables.append({"title": f"Table {index}", "headers": None, "rows": _trim_rows(rows[:max_rows]), "total_rows": len(rows), "truncated": len(rows) > max_rows})
    return tables


def read_xls(path: Path, sheet: str | None, max_rows: int) -> list[Table]:
    """Legacy .xls (BIFF) — what ADAPT's 'Σύνδεση με Excel' writes (Ydre.xls, Apox.xls …)."""
    import xlrd

    book = xlrd.open_workbook(str(path), on_demand=True)
    tables: list[Table] = []
    for ws in book.sheets():
        if sheet and ws.name != sheet:
            continue
        rows = []
        for r in range(min(ws.nrows, max_rows)):
            row = []
            for c in range(ws.ncols):
                cell = ws.cell(r, c)
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_EMPTY:
                    value = None
                elif cell.ctype == xlrd.XL_CELL_NUMBER and float(value).is_integer():
                    value = int(value)
                row.append(value)
            rows.append(row)
        tables.append({"title": ws.name, "headers": None, "rows": _trim_rows(rows), "total_rows": ws.nrows, "truncated": ws.nrows > max_rows})
    if sheet and not tables:
        raise ValueError(f"Sheet '{sheet}' not found. Available: {', '.join(book.sheet_names())}")
    return tables


def read_rtf(path: Path, max_rows: int) -> list[Table]:
    """ADAPT reports (Ydre.rtf, Apox.rtf …): text paragraphs + every table with its cells kept apart."""
    from .rtf import parse_rtf

    doc = parse_rtf(path.read_bytes())
    tables: list[Table] = []
    paragraphs = doc.paragraphs
    if paragraphs:
        tables.append({"title": "Paragraphs", "headers": ["text"], "rows": [[p] for p in paragraphs[:max_rows]], "total_rows": len(paragraphs), "truncated": len(paragraphs) > max_rows})
    # Name each table after the paragraph that precedes it (ADAPT puts a caption before every table).
    caption = ""
    index = 0
    for block in doc.blocks:
        if block["type"] == "paragraph":
            caption = block["text"]
            continue
        index += 1
        rows = [[" ".join(c.split()) for c in r] for r in block["rows"]]  # multi-line headers → one line
        title = f"Table {index}" + (f" — {caption[:80]}" if caption else "")
        tables.append({"title": title, "headers": None, "rows": _trim_rows(rows[:max_rows]), "total_rows": len(rows), "truncated": len(rows) > max_rows})
    return tables


def read_pdf(path: Path, max_rows: int) -> list[Table]:
    """Text of a PDF report, one row per line (tables are not reconstructed — prefer RTF/XLS exports)."""
    try:
        import pypdf
    except ImportError as exc:  # pragma: no cover
        raise ValueError("PDF support needs 'pypdf' (uv sync).") from exc
    reader = pypdf.PdfReader(str(path))
    lines: list[str] = []
    for number, page in enumerate(reader.pages, start=1):
        for line in (page.extract_text() or "").splitlines():
            if line.strip():
                lines.append(f"p{number}: {line.strip()}")
    return _text_to_tables("\n".join(lines), max_rows, title=f"{path.name} ({len(reader.pages)} pages)")


def read_textlike(path: Path, max_rows: int, delimiter: str | None) -> list[Table]:
    text, enc = fsutil.read_text_auto(path)
    if path.suffix.lower() == ".csv" or delimiter:
        sample = text[:4096]
        if delimiter is None:
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
            except csv.Error:
                delimiter = ";"
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        rows = [row for row in reader]
        return [{"title": f"{path.name} (encoding {enc}, delimiter {delimiter!r})", "headers": None, "rows": _trim_rows(rows[:max_rows]), "total_rows": len(rows), "truncated": len(rows) > max_rows}]
    tables = _text_to_tables(text, max_rows, title=f"{path.name} (encoding {enc})")
    return tables


_SPLIT_RE = re.compile(r"\s{2,}|\t")


def _text_to_tables(text: str, max_rows: int, title: str) -> list[Table]:
    """Split a fixed-width/tab report into columns on runs of 2+ spaces or tabs."""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    rows = [_SPLIT_RE.split(ln.strip()) for ln in lines]
    return [{"title": title, "headers": None, "rows": rows[:max_rows], "total_rows": len(rows), "truncated": len(rows) > max_rows}]


def read_export(path: Path, sheet: str | None = None, max_rows: int = 200, delimiter: str | None = None) -> list[Table]:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        return read_xlsx(path, sheet, max_rows)
    if ext == ".docx":
        return read_docx(path, max_rows)
    if ext == ".rtf":
        return read_rtf(path, max_rows)
    if ext == ".xls":
        return read_xls(path, sheet, max_rows)
    if ext == ".doc":
        raise ValueError("Legacy Word .doc is not supported. Export the ADAPT report as RTF (Αρχεία → Εξαγωγή σε αρχείο RTF) instead.")
    if ext == ".pdf":
        return read_pdf(path, max_rows)
    return read_textlike(path, max_rows, delimiter)


def tables_to_markdown(tables: list[Table], max_cols: int = 20) -> str:
    out = []
    for table in tables:
        rows = table["rows"]
        out.append(f"### {table['title']}")
        if table.get("total_rows") is not None:
            note = f"{table['total_rows']} rows" + (" (truncated — raise max_rows to see all)" if table.get("truncated") else "")
            out.append(f"_{note}_")
        if not rows:
            out.append("_(empty)_")
            continue
        if table.get("headers"):
            headers, body = list(table["headers"]), rows
        elif len(rows) >= 2:  # first row is the header row of the report
            headers, body = [str(c) if c not in (None, "") else f"col{i+1}" for i, c in enumerate(rows[0])], rows[1:]
        else:
            headers, body = [f"col{i+1}" for i in range(len(rows[0]))], rows
        width = min(max(len(headers), max((len(r) for r in body), default=0)), max_cols)
        headers = (headers + [f"col{i+1}" for i in range(len(headers), width)])[:width]
        body = [(list(r) + [None] * width)[:width] for r in body]
        out.append(fsutil.md_table(headers, body))
        out.append("")
    return "\n".join(out)


def search_tables(tables: list[Table], query: str, max_hits: int = 50) -> list[dict[str, Any]]:
    needle = query.lower()
    hits = []
    for table in tables:
        for row_index, row in enumerate(table["rows"]):
            if any(needle in str(cell).lower() for cell in row if cell is not None):
                hits.append({"table": table["title"], "row": row_index, "values": row})
                if len(hits) >= max_hits:
                    return hits
    return hits
