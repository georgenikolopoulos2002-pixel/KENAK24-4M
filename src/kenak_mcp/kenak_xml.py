"""Readers for the XML files of a KENAK project.

1. ΤΕΕ-ΚΕΝΑΚ XML (``SENARIO_XRHSH_*.xml``, iso-8859-7) — the building model in the format of the
   official ΤΕΕ-ΚΕΝΑΚ software, which 4M KENAK exports:

       BUILDING            blg_parameter1..34
         ZONE<n>           zn_parameter1..13
           ENVELOPE        tables opaque / ground / transparent / opaque_tb (thermal bridges) / direct_benefit,
                           internal<n> (partitions to other spaces)
           SYSTEM          heating / cooling / humidification / ahu / dhw / solar_collector / lighting
         UNHEATED<n>       un_parameter1..2 + ENVELOPE

   A table is stored column-wise: ``<opaque_rows>9</opaque_rows>`` and ``<opaque_column1>a,b,c,</opaque_column1>``
   (comma-separated values, one per row). The reader turns them back into rows. The meaning of each
   column is the ΤΕΕ-ΚΕΝΑΚ table's; labels come from ``tee_labels.json`` only where they were checked,
   each with a confidence — everything else stays ``c<N>`` (never guessed).

2. Delphi ClientDataSet XML (``Senaria_Apot*.xml``) — results tables: METADATA/FIELDS + ROWDATA/ROW.
   4M writes one ROW per changed cell (RowState=4) with the key fields repeated, so rows that share
   their key fields are merged back into one.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any

_TABLE_RE = re.compile(r"^(?P<name>.+)_column(?P<n>\d+)$")
_PARAM_RE = re.compile(r"^(?P<name>.+)_parameter(?P<n>\d+)$")


def parse_xml_bytes(raw: bytes) -> ET.Element:
    """Parse XML that may lie about its encoding (4M writes cp1253 text under a UTF-8 / missing declaration)."""
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        text = raw.decode("cp1253", errors="replace")
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
        return ET.fromstring(text)


@lru_cache(maxsize=1)
def _labels() -> dict[str, Any]:
    path = Path(__file__).with_name("tee_labels.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _split(text: str | None) -> list[str]:
    values = (text or "").split(",")
    if values and values[-1] == "":
        values.pop()  # 4M ends every list with a comma
    return [v.strip() for v in values]


def _number(value: str) -> Any:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number.is_integer() and "." not in value else number


def _table(name: str, rows_count: int | None, columns: dict[int, list[str]], context: str) -> dict[str, Any]:
    width = max(columns) if columns else 0
    count = rows_count if rows_count is not None else max((len(v) for v in columns.values()), default=0)
    data = []
    for r in range(count):
        data.append([_number(columns.get(c, [])[r]) if r < len(columns.get(c, [])) else None for c in range(1, width + 1)])
    label_map = _labels().get("tables", {}).get(name, {})
    headers = []
    for c in range(1, width + 1):
        spec = label_map.get(str(c))
        headers.append({"col": c, "key": f"c{c}", "label_el": spec["label_el"], "confidence": spec["confidence"]} if spec
                       else {"col": c, "key": f"c{c}", "label_el": None, "confidence": None})
    return {"kind": "table", "name": name, "path": context, "rows": count, "columns": width, "headers": headers, "data": data}


def _element_to_dict(element: ET.Element, path: str) -> dict[str, Any]:
    """Recursive conversion: parameters → ordered list, X_rows + X_columnN → table, other leaves → values, children → nested."""
    out: dict[str, Any] = {"tag": element.tag, "path": path}
    if element.attrib:
        out["attributes"] = {k: v for k, v in element.attrib.items() if k != "rid"}
    params: dict[str, dict[int, str]] = {}
    columns: dict[str, dict[int, list[str]]] = {}
    row_counts: dict[str, int] = {}
    values: dict[str, Any] = {}
    children: list[dict[str, Any]] = []
    for child in element:
        child_path = f"{path}/{child.tag}"
        if len(child):
            children.append(_element_to_dict(child, child_path))
            continue
        tag = child.tag
        if m := _TABLE_RE.match(tag):
            columns.setdefault(m["name"], {})[int(m["n"])] = _split(child.text)
        elif m := _PARAM_RE.match(tag):
            params.setdefault(m["name"], {})[int(m["n"])] = (child.text or "").strip()
        elif tag.endswith("_rows"):
            try:
                row_counts[tag[:-5]] = int((child.text or "0").strip() or 0)
            except ValueError:
                values[tag] = child.text
        else:
            values[tag] = _number((child.text or "").strip())
    label_params = _labels().get("parameters", {})
    if params:
        out["parameters"] = {}
        for name, items in params.items():
            labels = label_params.get(name, {})
            out["parameters"][name] = [{"n": n, "key": f"{name}_parameter{n}", "value": _number(v),
                                        "label_el": labels.get(str(n), {}).get("label_el"), "confidence": labels.get(str(n), {}).get("confidence")}
                                       for n, v in sorted(items.items())]
    tables = [_table(name, row_counts.pop(name, None), cols, f"{path}/{name}") for name, cols in columns.items()]
    for name, count in row_counts.items():  # a _rows without columns (empty table)
        tables.append(_table(name, count, {}, f"{path}/{name}"))
    if tables:
        out["tables"] = tables
    if values:
        out["values"] = values
    if children:
        out["children"] = children
    return out


def read_tee_xml(path: Path) -> dict[str, Any]:
    """The whole building model of a ΤΕΕ-ΚΕΝΑΚ XML file as nested dicts (see module docstring)."""
    root = parse_xml_bytes(path.read_bytes())
    return _element_to_dict(root, root.tag)


def iter_nodes(node: dict[str, Any]):
    yield node
    for child in node.get("children", []):
        yield from iter_nodes(child)


def tee_summary(model: dict[str, Any]) -> dict[str, Any]:
    """Compact overview: every node with its parameter/table counts and the size of each table."""
    nodes = []
    for node in iter_nodes(model):
        entry: dict[str, Any] = {"path": node["path"]}
        if node.get("parameters"):
            entry["parameters"] = {k: len(v) for k, v in node["parameters"].items()}
        if node.get("tables"):
            entry["tables"] = {t["name"]: f"{t['rows']}x{t['columns']}" for t in node["tables"]}
        if node.get("values"):
            entry["values"] = node["values"]
        nodes.append(entry)
    zones = [n["path"] for n in iter_nodes(model) if re.search(r"/ZONE\d+$", n["path"])]
    unheated = [n["path"] for n in iter_nodes(model) if re.search(r"/UNHEATED\d+$", n["path"])]
    return {"root": model["tag"], "zones": zones, "unheated_spaces": unheated, "nodes": nodes}


def select(model: dict[str, Any], section: str) -> list[dict[str, Any]]:
    """Nodes or tables whose path ends with / contains *section* (case-insensitive), e.g. 'ZONE1/ENVELOPE/opaque',
    'heating', 'BUILDING'. Tables are returned as table dicts, nodes as node dicts (children dropped)."""
    wanted = section.strip().strip("/").lower()
    hits: list[dict[str, Any]] = []
    for node in iter_nodes(model):
        if node["path"].lower().endswith(wanted) or (wanted in node["path"].lower().split("/")[-1]):
            hits.append({k: v for k, v in node.items() if k != "children"} | {"child_paths": [c["path"] for c in node.get("children", [])]})
        for table in node.get("tables", []):
            if table["path"].lower().endswith(wanted) or wanted == table["name"].lower():
                hits.append(table)
    return hits


def table_markdown(table: dict[str, Any], max_rows: int = 60) -> str:
    heads = [h["label_el"] or h["key"] for h in table["headers"]]
    lines = [f"**{table['path']}** — {table['rows']} rows × {table['columns']} columns",
             "| # | " + " | ".join(heads) + " |", "|---|" + "---|" * len(heads)]
    for i, row in enumerate(table["data"][:max_rows], 1):
        lines.append(f"| {i} | " + " | ".join("" if v is None else str(v) for v in row) + " |")
    if table["rows"] > max_rows:
        lines.append(f"… {table['rows'] - max_rows} more rows")
    return "\n".join(lines)


# ------------------------------------------------------------------ ClientDataSet XML (results tables)
def read_cds_xml(path: Path, max_rows: int = 500) -> dict[str, Any]:
    root = parse_xml_bytes(path.read_bytes())
    fields = [{"name": f.get("attrname"), "type": f.get("fieldtype"), "width": f.get("WIDTH")} for f in root.iter("FIELD")]
    names = [f["name"] for f in fields]
    raw_rows = [{k: v.strip() for k, v in row.attrib.items() if k != "RowState"} for row in root.iter("ROW")]
    # Key fields: present in every row and not all distinct per column set → merge rows sharing them.
    common = [n for n in names if raw_rows and all(n in r for r in raw_rows)]
    merged: dict[tuple, dict[str, str]] = {}
    for row in raw_rows:
        key = tuple(row.get(k) for k in common) if common and len(raw_rows) > 1 else (len(merged),)
        merged.setdefault(key, {}).update(row)
    rows = list(merged.values())
    used = [n for n in names if any(n in r for r in rows)]
    return {"file": str(path), "fields": fields, "key_fields": common if len(rows) < len(raw_rows) else [],
            "columns": used, "rows": [[_number(r.get(n, "")) if r.get(n, "") != "" else None for n in used] for r in rows[:max_rows]],
            "row_count": len(rows), "raw_row_count": len(raw_rows), "truncated": len(rows) > max_rows}
