"""kenak_mcp — MCP server for 4M KENAK 24 (ΚΕΝΑΚ) and 4M GCAD 24.

Run with:  uv run kenak-mcp          (stdio transport)
Never print to stdout: stdio is the protocol channel. Log to stderr.
"""

from __future__ import annotations

import functools
import logging
import sys
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Callable, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.types import ToolAnnotations
from pydantic import Field

from . import discovery, docs, exports, fblib, fsutil, gcad, gcad_bridge, gcad_com, kenak_app, kenak_projects, kenak_xml, winapp
from .config import CONFIG, PathNotAllowed

logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="[kenak_mcp] %(levelname)s %(message)s")
log = logging.getLogger("kenak_mcp")

INSTRUCTIONS = """\
Tools for 4M KENAK 24 (Greek building energy performance — ΚΕΝΑΚ / ΤΕΕ-ΚΕΝΑΚ: μελέτη ενεργειακής απόδοσης,
ΠΕΑ, ενεργειακή επιθεώρηση) and 4M GCAD 24 (IntelliCAD-based CAD where the building is drawn: walls, openings,
levels, thermal zones, thermal bridges, shading). A KENAK project (μελέτη) is a folder <name>.BLD holding the KENAK
data (*.enka_*), the GCAD drawings (*.dwg), the ΤΕΕ-ΚΕΝΑΚ XML (SENARIO_XRHSH_*.xml) and results (Senaria_Apot*.xml).

KENAK — files (no application needed):
  kenak_find_projects → kenak_project_overview → kenak_read_tee_xml (building model: zones, envelope U-values and
  areas, systems) / kenak_read_results (energy consumption tables) / kenak_read_report (RTF reports).
  kenak_library_list / kenak_library_read: Firebird libraries (δομικά υλικά DBA1, δομικά στοιχεία DBA2, ανοίγματα DBA3,
  κλιματολογικά DBB8 …). kenak_docs_search / kenak_docs_read: the regulation shipped with KENAK (ΤΟΤΕΕ 20701-1…5,
  ΦΕΚ, εγκύκλιοι, Εξοικονομώ) and the KENAK/GCAD manuals — cite document + page.
KENAK — application (Enka.exe, UI automation): kenak_open(project) (automatic backup first) → kenak_app_status →
  kenak_ribbon / kenak_ribbon_click(«Κτιρίου», «Φύλλο Υπολογισμού», «Πιστοποιητικό Ενεργειακής Απόδοσης (ΠΕΑ)» …) →
  kenak_form_read / kenak_form_fill → kenak_dialog_respond → kenak_screenshot → kenak_backstage («Αρχείο») → kenak_close.
GCAD (drives the running GCAD through its command line + LISP; no COM needed): gcad_status / gcad_launch →
  gcad_open_drawing (e.g. a .dwg of the KENAK project) → gcad_drawing_info / gcad_building_summary (4M walls, openings,
  columns per floor) / gcad_list_entities / gcad_get_entity → gcad_draw / gcad_modify / gcad_layer → gcad_command
  (any GCAD command, answers prompts step by step) / gcad_lisp → gcad_save_drawing / gcad_close_drawing.
  gcad_command cancels a running command first (Esc Esc) unless cancel_active=false.
SAFETY: tools that change a KENAK project back it up to <work>\\backups first (kenak_list_backups, kenak_restore_backup).
Never edit project files while KENAK has the project open. Screenshot before and after UI actions.
Texts are Greek (cp1253 / iso-8859-7). Paths are Windows paths like C:\\4M\\KENAK24\\PROJECTS\\ergo.BLD.
"""

mcp = MCPServer("kenak_mcp", instructions=INSTRUCTIONS, version="0.1.0")

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITES_LOCAL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
UI_ACTION = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)


class ResponseFormat(str, Enum):
    MARKDOWN = "markdown"
    JSON = "json"


Fmt = Annotated[ResponseFormat, Field(description="'markdown' for a readable summary, 'json' for complete structured data.")]
Limit = Annotated[int, Field(ge=1, le=500, description="Maximum items to return (pagination).")]
Offset = Annotated[int, Field(ge=0, description="Items to skip (pagination). Use next_offset from the previous call.")]
Project = Annotated[str, Field(description="Project folder (C:\\…\\name.BLD) or just its name ('4M-MELETH-KENAK'). See kenak_find_projects.")]
Pid = Annotated[int | None, Field(description="Process id when several instances run (from kenak_app_status / gcad_status). Omit for the first.")]
Handle = Annotated[int | None, Field(description="Window handle (from kenak_windows / kenak_app_status). Omit for the open dialog, else the main window.")]


def _guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn known exceptions into actionable 'Error: ...' strings instead of protocol errors."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except winapp.LicenseError as exc:
            return f"Error (licence): {exc}"
        except (PathNotAllowed, winapp.AppError, fblib.FirebirdError, ValueError, FileNotFoundError) as exc:
            return f"Error: {exc}"
        except PermissionError as exc:
            return f"Error: permission denied ({exc.filename}). If KENAK/GCAD has the file open, close it and retry."
        except OSError as exc:
            return f"Error: file system error: {exc}"
        except ImportError as exc:
            return f"Error: missing dependency: {exc}. Run 'uv sync' in the kenak-mcp folder."
        except Exception as exc:  # noqa: BLE001 - never let a tool die with an opaque protocol error
            log.exception("tool %s failed", fn.__name__)
            return f"Error: unexpected {type(exc).__name__}: {exc}"

    return wrapper


async def _run(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run blocking Win32 / file / COM work off the event loop (each worker thread initialises COM)."""
    import anyio

    def call() -> Any:
        try:
            import pythoncom

            pythoncom.CoInitialize()
        except ImportError:
            pass
        return fn(*args, **kwargs)

    return await anyio.to_thread.run_sync(call)


def _render(data: Any, fmt: ResponseFormat, markdown: Callable[[], str]) -> str:
    return fsutil.to_json(data) if fmt == ResponseFormat.JSON else markdown()


def _md_kv(data: dict[str, Any]) -> str:
    return "\n".join(f"- **{k}**: {v}" for k, v in data.items() if v not in (None, "", [], {}))


# =============================================================== CONFIG / DISCOVERY
@mcp.tool(name="kenak_get_config", title="Show kenak_mcp configuration", annotations=READ_ONLY)
@_guarded
async def kenak_get_config() -> str:
    """Active configuration: KENAK and GCAD folders, KENAK.INI paths, working folder (backups, snapshots, caches,
    GCAD bridge), allowed folders. Call first when a path-related tool fails. Returns JSON."""
    return fsutil.to_json(CONFIG.to_public_dict())


@mcp.tool(name="kenak_find_installation", title="Describe the KENAK / GCAD installation", annotations=READ_ONLY)
@_guarded
async def kenak_find_installation() -> str:
    """KENAK 24 (Enka.exe version, KENAK.INI, modules ENKA/EPKA/ENCY with their file patterns, libraries, help) and
    GCAD 24 (Icad.exe version, building module .irx, Autogcad.ini link to KENAK, manuals). Returns JSON."""
    return fsutil.to_json(await _run(discovery.find_installation))


# =============================================================== KENAK — projects
@mcp.tool(name="kenak_find_projects", title="Find KENAK projects", annotations=READ_ONLY)
@_guarded
async def kenak_find_projects(
    name_filter: Annotated[str | None, Field(description="Only projects whose name contains this text (case-insensitive).")] = None,
    max_depth: Annotated[int, Field(ge=0, le=8, description="How deep to search below each root folder.")] = 4,
    limit: Limit = 50,
    offset: Offset = 0,
    response_format: Fmt = ResponseFormat.MARKDOWN,
) -> str:
    """Find KENAK projects (*.BLD folders) under KENAK.INI's PROJECTSPATH, the configured projects_roots and
    <work>\\projects, with the modules that have data, number of drawings / ΤΕΕ-ΚΕΝΑΚ XML files and last change."""
    found = await _run(kenak_projects.find_projects, max_depth)
    if name_filter:
        found = [p for p in found if name_filter.lower() in p.name.lower()]
    items = [await _run(kenak_projects.summary, p) for p in found]
    page = fsutil.paginate(items, limit, offset)
    page["search_roots"] = [str(r) for r in kenak_projects.search_roots()]

    def md() -> str:
        rows = [[i["project"], ", ".join(i["modules"]) or "-", i["drawings"], i["tee_kenak_xml"], i["last_modified"][:16], i["path"]] for i in page["items"]]
        return f"{page['total']} projects (roots: {'; '.join(page['search_roots'])})\n\n" + fsutil.md_table(
            ["project", "modules", "dwg", "ΤΕΕ xml", "last change (UTC)", "path"], rows) + (f"\n\nnext_offset={page['next_offset']}" if page.get("has_more") else "")

    return _render(page, response_format, md)


@mcp.tool(name="kenak_project_overview", title="What a KENAK project contains", annotations=READ_ONLY)
@_guarded
async def kenak_project_overview(project: Project, response_format: Fmt = ResponseFormat.MARKDOWN) -> str:
    """Contents of one project: modules with data (ENKA = Ενεργειακά - Κτίριο Αναφοράς, EPKA = Ενεργειακή Επιθεώρηση …)
    and their files, GCAD drawings (*.dwg), ΤΕΕ-ΚΕΝΑΚ XML, results tables, reports, sketches, sub-folders."""
    folder = await _run(kenak_projects.resolve_project, project)
    info = await _run(kenak_projects.overview, folder)

    def md() -> str:
        lines = [f"## {info['project']}", f"`{info['path']}`", ""]
        for m in info["modules"]:
            lines.append(f"- **{m['code']}** {m['name_el']}: {m['file_count']} files, last change {m['last_modified'][:16]}" + ("" if m["has_main_file"] else " (no main file)"))
        for key, title in (("drawings", "Drawings (GCAD)"), ("tee_kenak_xml", "ΤΕΕ-ΚΕΝΑΚ XML"), ("results_tables", "Results tables"), ("reports", "Reports")):
            if info[key]:
                lines.append(f"\n**{title}**: " + ", ".join(f"{f['name']} ({fsutil.human_size(f['size'])})" for f in info[key]))
        if info["subfolders"]:
            lines.append(f"\n**Sub-folders**: {', '.join(info['subfolders'])}")
        if info["online_only_files"]:
            lines.append(f"\n⚠ {info['online_only_files']} online-only cloud files (cannot be read until downloaded).")
        lines.append("\n" + "\n".join(f"- {h}" for h in info["hints"]))
        return "\n".join(lines)

    return _render(info, response_format, md)


def _tee_file(project_or_file: str, file: str | None) -> Path:
    path = Path(project_or_file)
    if path.suffix.lower() == ".xml":
        return CONFIG.resolve_allowed(project_or_file)
    folder = kenak_projects.resolve_project(project_or_file)
    if file:
        return CONFIG.resolve_allowed(str(folder / file))
    candidates = sorted([p for p in folder.glob("*.xml") if kenak_projects._is_tee_xml(p)], key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise ValueError(f"No ΤΕΕ-ΚΕΝΑΚ XML in {folder}. KENAK writes it with «Έξοδος σε αρχείο xml κτιρίου» (see kenak_docs_search 'xml κτιρίου').")
    return candidates[0]


@mcp.tool(name="kenak_read_tee_xml", title="Read the ΤΕΕ-ΚΕΝΑΚ XML building model", annotations=READ_ONLY)
@_guarded
async def kenak_read_tee_xml(
    project_or_file: Annotated[str, Field(description="A project (name or folder) — its newest ΤΕΕ-ΚΕΝΑΚ XML is used — or the full path of an .xml file.")],
    section: Annotated[str | None, Field(description="Only this part, by path or name: 'BUILDING', 'ZONE1', 'ZONE1/ENVELOPE/opaque', 'transparent', 'heating', 'UNHEATED2/ENVELOPE/ground' … Omit for an overview of every part.")] = None,
    file: Annotated[str | None, Field(description="File name inside the project when it has several (e.g. 'SENARIO_XRHSH_8.xml').")] = None,
    max_rows: Annotated[int, Field(ge=1, le=1000, description="Rows per table in the output.")] = 100,
    response_format: Fmt = ResponseFormat.MARKDOWN,
) -> str:
    """The building model in the official ΤΕΕ-ΚΕΝΑΚ XML format that KENAK exports (SENARIO_XRHSH_*.xml):
    BUILDING parameters, thermal zones (ZONE<n>) with their envelope tables — opaque (wall/roof/floor: type code, γ, β,
    area m², U W/m²K …), transparent (openings), ground, thermal bridges (opaque_tb), partitions (internal<n>) — and
    systems (heating, cooling, dhw, solar collector, lighting …), unheated spaces (UNHEATED<n>). Tables are rebuilt
    from the XML's comma-separated columns; column labels are given only where verified, with a confidence."""
    path = await _run(_tee_file, project_or_file, file)
    model = await _run(kenak_xml.read_tee_xml, path)
    if not section:
        summary = kenak_xml.tee_summary(model)
        summary["file"] = str(path)

        def md() -> str:
            lines = [f"## ΤΕΕ-ΚΕΝΑΚ XML `{path.name}`", f"Zones: {', '.join(summary['zones']) or '-'} · Unheated: {', '.join(summary['unheated_spaces']) or '-'}", ""]
            for node in summary["nodes"]:
                bits = []
                if node.get("parameters"):
                    bits.append("params " + ", ".join(f"{k}×{v}" for k, v in node["parameters"].items()))
                if node.get("tables"):
                    bits.append("tables " + ", ".join(f"{k} {v}" for k, v in node["tables"].items() if not v.startswith("0x")))
                if node.get("values"):
                    bits.append("values " + ", ".join(f"{k}={v}" for k, v in node["values"].items()))
                if bits:
                    lines.append(f"- `{node['path']}`: " + "; ".join(bits))
            lines.append("\nRead a part with section='ZONE1/ENVELOPE/opaque', 'BUILDING', 'heating' …")
            return "\n".join(lines)

        return _render(summary, response_format, md)
    hits = kenak_xml.select(model, section)
    if not hits:
        raise ValueError(f"No part '{section}' in {path.name}. Call without section to list the parts.")
    for hit in hits:
        if hit.get("kind") == "table":
            hit["data"] = hit["data"][:max_rows]

    def md() -> str:
        out = [f"## `{path.name}` — {section}"]
        for hit in hits:
            if hit.get("kind") == "table":
                out.append(kenak_xml.table_markdown(hit, max_rows) if hit["rows"] else f"**{hit['path']}** — empty")
            else:
                out.append(f"### `{hit['path']}`")
                for name, params in (hit.get("parameters") or {}).items():
                    out.append(fsutil.md_table(["key", "value", "label (confidence)"],
                                               [[p["key"], p["value"], f"{p['label_el']} ({p['confidence']})" if p["label_el"] else ""] for p in params]))
                if hit.get("values"):
                    out.append(_md_kv(hit["values"]))
                if hit.get("tables"):
                    out.append("tables: " + ", ".join(f"{t['name']} ({t['rows']} rows)" for t in hit["tables"]))
                if hit.get("child_paths"):
                    out.append("children: " + ", ".join(hit["child_paths"]))
        return "\n\n".join(out)

    return _render({"file": str(path), "section": section, "matches": hits}, response_format, md)


@mcp.tool(name="kenak_read_results", title="Read KENAK results tables", annotations=READ_ONLY)
@_guarded
async def kenak_read_results(
    project: Project,
    file: Annotated[str | None, Field(description="One results file (e.g. 'Senaria_Apot_T2.xml'). Omit to read every Senaria_Apot*.xml.")] = None,
    max_rows: Annotated[int, Field(ge=1, le=1000)] = 200,
    response_format: Fmt = ResponseFormat.MARKDOWN,
) -> str:
    """Results tables KENAK keeps in the project (Senaria_Apot*.xml — reference building / existing building /
    scenarios): monthly energy per fuel (RowTitle: Πετρέλαιο θέρμανσης, Ηλεκτρισμός, Σύνολο; Month13 = year) etc.
    Rows that 4M split per cell are merged back. Field meanings beyond their names are not guessed."""
    folder = await _run(kenak_projects.resolve_project, project)
    files = [CONFIG.resolve_allowed(str(folder / file))] if file else sorted(folder.glob("[Ss]enaria_[Aa]pot*.xml"))
    if not files:
        raise ValueError(f"No Senaria_Apot*.xml in {folder}: KENAK writes them after a calculation.")
    tables = [await _run(kenak_xml.read_cds_xml, f, max_rows) for f in files]

    def md() -> str:
        out = []
        for t in tables:
            out.append(f"### {Path(t['file']).name} — {t['row_count']} rows" + (f" (merged from {t['raw_row_count']} by {', '.join(t['key_fields'])})" if t["key_fields"] else ""))
            out.append(fsutil.md_table(t["columns"], t["rows"]) if t["rows"] else "_(empty)_")
        return "\n\n".join(out)

    return _render({"project": str(folder), "tables": tables}, response_format, md)


def _report_tables(path: Path, max_rows: int) -> list[dict[str, Any]]:
    """Tables of a report. A KENAK *.rtf_dat holds one RTF document per text section
    («1.00 <RTF_Start>{\\rtf…}</RTF_End><RTF_Start>{\\rtf…}…»): each is read as its own section."""
    if path.suffix.lower() != ".rtf_dat":
        return exports.read_export(path, None, max_rows)
    import re

    segments = [s for s in re.split(rb"</RTF_End>|<RTF_Start>", path.read_bytes()) if b"{\\rtf" in s]
    if not segments:
        raise ValueError(f"{path.name} holds no RTF.")
    cache = CONFIG.sub("exports") / "_rtf_cache"
    cache.mkdir(parents=True, exist_ok=True)
    tables: list[dict[str, Any]] = []
    for number, segment in enumerate(segments, 1):
        temp = cache / f"{path.stem}_{number}_{datetime.now():%H%M%S%f}.rtf"
        temp.write_bytes(segment[segment.find(b"{\\rtf"):])
        try:
            for table in exports.read_export(temp, None, max_rows):
                table["title"] = f"Ενότητα {number} — {table['title']}"
                tables.append(table)
        finally:
            temp.unlink(missing_ok=True)
    return tables


@mcp.tool(name="kenak_read_report", title="Read a KENAK report (RTF / XLS / PDF)", annotations=READ_ONLY)
@_guarded
async def kenak_read_report(
    project_or_file: Annotated[str, Field(description="Full path of a report (.rtf, .rtf_dat, .xls(x), .docx, .pdf), or a project: then its reports are listed.")],
    search: Annotated[str | None, Field(description="Only rows/paragraphs containing this text.")] = None,
    max_rows: Annotated[int, Field(ge=1, le=2000)] = 200,
    response_format: Fmt = ResponseFormat.MARKDOWN,
) -> str:
    """Text paragraphs and tables of a report written by KENAK (exported RTF, the *.rtf_dat report texts kept in the
    project, Excel/Word/PDF exports). Given a project, lists the report files it contains."""
    path = Path(project_or_file)
    if not path.suffix or path.suffix.lower() == ".bld":
        folder = await _run(kenak_projects.resolve_project, project_or_file)
        info = await _run(kenak_projects.overview, folder)
        return fsutil.to_json({"project": str(folder), "reports": info["reports"], "hint": "Call again with the full path of one report."})
    file = CONFIG.resolve_allowed(project_or_file)
    tables = await _run(_report_tables, file, max_rows)
    if search:
        hits = exports.search_tables(tables, search, max_rows)
        return fsutil.to_json({"file": str(file), "search": search, "hits": hits})
    return _render({"file": str(file), "tables": tables}, response_format, lambda: f"## {file.name}\n\n" + exports.tables_to_markdown(tables))


# =============================================================== KENAK — libraries
@mcp.tool(name="kenak_library_list", title="List KENAK libraries", annotations=READ_ONLY)
@_guarded
async def kenak_library_list(refresh: Annotated[bool, Field(description="Re-read every library instead of the cached index.")] = False) -> str:
    """KENAK's Firebird libraries (LIBS\\DATAF): DBA1 Δομικά υλικά (λ, πυκνότητα …), DBA2 Δομικά στοιχεία (στρώσεις, U),
    DBA3 Ανοίγματα, DBB4/DBB5 εσωτερικές θερμοκρασίες χειμώνα/θέρους, DBB8 Κλιματολογικά (ΤΟΤΕΕ 20701-3: πόλεις,
    μηνιαία/ωριαία, ηλιακή ακτινοβολία), DBY*/DBZ* user libraries. Read from copies — KENAK's files are never opened."""
    entries = await _run(fblib.index, None, refresh)
    return fsutil.to_json({"libraries": entries, "named_by_enka_exe": await _run(fblib.enka_libraries)})


@mcp.tool(name="kenak_library_read", title="Read a KENAK library table", annotations=READ_ONLY)
@_guarded
async def kenak_library_read(
    library: Annotated[str, Field(description="Library name: DBA1 (υλικά), DBA2 (δομικά στοιχεία), DBA3 (ανοίγματα), DBB8 (κλιματολογικά) …")],
    table: Annotated[str | None, Field(description="Table (default: the library's main table). Others are listed in other_tables, e.g. DBB8: HLIAKI_AKTINOBOLIA, STOIXEIA_MHNWN.")] = None,
    search: Annotated[str | None, Field(description="Only entries whose text contains this (accents/case ignored), e.g. 'Αθήνα', 'τούβλο', 'EPS'.")] = None,
    max_rows: Annotated[int, Field(ge=1, le=2000)] = 50,
    response_format: Fmt = ResponseFormat.MARKDOWN,
) -> str:
    """Entries of one library table, empty columns dropped."""
    data = await _run(fblib.read, library, table, search, max_rows)
    return _render(data, response_format, lambda: f"### {data['library']} / {data['table']} — {data['total']} entries" + (" (truncated)" if data["truncated"] else "")
                   + "\n\n" + fsutil.md_table(data["columns"], data["rows"]) + (f"\n\nother tables: {', '.join(data['other_tables'])}" if data["other_tables"] else ""))


# =============================================================== KENAK — regulation / manuals
@mcp.tool(name="kenak_docs_list", title="List regulation documents and manuals", annotations=READ_ONLY)
@_guarded
async def kenak_docs_list() -> str:
    """PDFs installed with KENAK and GCAD: ΤΟΤΕΕ 20701-1…5 (several editions), ΦΕΚ/έγκριση ΚΕΝΑΚ, εγκύκλιοι, οδηγός
    ενεργειακής επιθεώρησης, Εξοικονομώ guides, KENAK manual (Εγχειρίδιο Ενεργειακών), GCAD manual (GCAD-GR: KENAK in CAD)."""
    return fsutil.to_json(await _run(docs.list_docs))


@mcp.tool(name="kenak_docs_search", title="Search the ΚΕΝΑΚ regulation and manuals", annotations=READ_ONLY)
@_guarded
async def kenak_docs_search(
    query: Annotated[str, Field(description="Words (all must appear on the page) and/or \"quoted phrases\"; Greek accents and case are ignored. E.g. 'μέγιστος συντελεστής θερμοπερατότητας ζώνη Γ'.")],
    doc: Annotated[str | None, Field(description="Only this document (name or part of it, e.g. '20701-1 4th', 'GCAD-GR').")] = None,
    category: Annotated[str | None, Field(description="Only a category: 'ΤΟΤΕΕ', 'Εγκύκλιος', 'ΦΕΚ', 'Εξοικονομώ', 'Εγχειρίδιο'.")] = None,
    max_hits: Annotated[int, Field(ge=1, le=100)] = 15,
) -> str:
    """Pages of the installed regulation/manuals that contain the query, best first, with a snippet. Then read the
    page with kenak_docs_read and cite it (document + page). Newer editions: '20701-1 4th' (2017) supersedes '3rd'."""
    result = await _run(docs.search, query, doc, category, max_hits)
    lines = [f"**{len(result['hits'])}** of {result['total_pages_matched']} matching pages for «{query}»"]
    for hit in result["hits"]:
        lines.append(f"- **{hit['doc']}** p.{hit['page']} ({hit['category']}): {hit['snippet']}")
    if result["not_indexed_yet"]:
        lines.append(f"\nNot indexed yet (call again): {', '.join(result['not_indexed_yet'])}")
    return "\n".join(lines)


@mcp.tool(name="kenak_docs_read", title="Read pages of a regulation document", annotations=READ_ONLY)
@_guarded
async def kenak_docs_read(
    doc: Annotated[str, Field(description="Document name (from kenak_docs_list / kenak_docs_search).")],
    first_page: Annotated[int, Field(ge=1, description="First page (1-based, as in kenak_docs_search).")],
    last_page: Annotated[int | None, Field(ge=1, description="Last page (default: first_page). At most ~10 pages per call.")] = None,
) -> str:
    """Extracted text of pages of one PDF (tables come out as text lines)."""
    if last_page and last_page - first_page > 15:
        raise ValueError("At most 16 pages per call.")
    result = await _run(docs.read, doc, first_page, last_page)
    return f"## {result['doc']} — σελ. {result['pages']} / {result['of']}\n\n{result['text']}" + ("\n\n[truncated]" if result["truncated"] else "")


# =============================================================== KENAK — backups, snapshots, files
@mcp.tool(name="kenak_backup_project", title="Back up a KENAK project", annotations=WRITES_LOCAL)
@_guarded
async def kenak_backup_project(project: Project, reason: Annotated[str, Field(description="Short label in the backup folder name.")] = "manual") -> str:
    """Copy the whole project folder to <work>\\backups\\<name>_<timestamp>_<reason>. The project is not touched."""
    folder = await _run(kenak_projects.resolve_project, project)
    return fsutil.to_json(await _run(kenak_projects.backup_project, folder, reason))


@mcp.tool(name="kenak_list_backups", title="List project backups", annotations=READ_ONLY)
@_guarded
async def kenak_list_backups(name_filter: Annotated[str | None, Field(description="Only backups whose folder name contains this.")] = None) -> str:
    """Backups made by kenak_backup_project and automatically before kenak_open / restores."""
    return fsutil.to_json(await _run(kenak_projects.list_backups, name_filter))


@mcp.tool(name="kenak_restore_backup", title="Restore a project backup", annotations=UI_ACTION)
@_guarded
async def kenak_restore_backup(
    backup: Annotated[str, Field(description="Backup folder (full path or its name from kenak_list_backups).")],
    confirm: Annotated[bool, Field(description="False (default) only shows what would happen; True replaces the project (its current state is backed up first).")] = False,
) -> str:
    """Put a backup back in place of its source project. KENAK must not have the project open."""
    if confirm and kenak_app.sessions():
        open_projects = [s.project for s in kenak_app.sessions()]
        raise winapp.AppError(f"KENAK is running with {open_projects}; close it first (kenak_close).")
    return fsutil.to_json(await _run(kenak_projects.restore_backup, backup, confirm))


@mcp.tool(name="kenak_create_project", title="Create a KENAK project from a template", annotations=WRITES_LOCAL)
@_guarded
async def kenak_create_project(
    name: Annotated[str, Field(description="New project name (Latin letters, digits, space, '_', '-', '.').")],
    template: Annotated[str | None, Field(description="Project to copy (name or folder). Default: the empty template KENAK.BLD of the installation.")] = None,
    dest_root: Annotated[str | None, Field(description="Folder for the new project (default: KENAK.INI PROJECTSPATH).")] = None,
) -> str:
    """New project folder <name>.BLD copied from a template with its files renamed. Open it with kenak_open."""
    return fsutil.to_json(await _run(kenak_projects.create_project, name, template, dest_root))


@mcp.tool(name="kenak_snapshot_project", title="Snapshot a project (for format mapping)", annotations=WRITES_LOCAL)
@_guarded
async def kenak_snapshot_project(project: Project, name: Annotated[str | None, Field(description="Snapshot name (letters, digits, _ - .). Default: automatic.")] = None) -> str:
    """Copy a project into <work>\\snapshots. Cycle: snapshot → change ONE value in KENAK and save → snapshot →
    kenak_diff_snapshots to see where KENAK stores it (Delphi ShortStrings: 1 length byte + cp1253 text)."""
    folder = await _run(kenak_projects.resolve_project, project)
    return fsutil.to_json(await _run(discovery.snapshot_project, folder, name))


@mcp.tool(name="kenak_diff_snapshots", title="Diff two snapshots / folders", annotations=READ_ONLY)
@_guarded
async def kenak_diff_snapshots(
    a: Annotated[str, Field(description="Snapshot name or folder (before).")],
    b: Annotated[str, Field(description="Snapshot name or folder (after).")],
    max_text_lines: Annotated[int, Field(ge=10, le=5000)] = 200,
) -> str:
    """Files added/removed/changed between two snapshots (or project folders): text diffs and binary byte ranges."""
    if a == "list":
        return fsutil.to_json(await _run(discovery.list_snapshots))
    return fsutil.to_json(await _run(discovery.diff_snapshots, a, b, max_text_lines))


@mcp.tool(name="kenak_read_file", title="Read a file (text or hex)", annotations=READ_ONLY)
@_guarded
async def kenak_read_file(
    path: Annotated[str, Field(description="Full path of a file in an allowed folder (project files, KENAK/GCAD install, work folder).")],
    mode: Annotated[Literal["text", "hex"], Field(description="'text' (encoding auto-detected: utf-8 / cp1253 / utf-16) or 'hex' dump.")] = "text",
    offset: Annotated[int, Field(ge=0)] = 0,
    length: Annotated[int, Field(ge=1, le=1_000_000)] = 8192,
    encoding: Annotated[str | None, Field(description="Force an encoding, e.g. 'cp1253', 'iso-8859-7'.")] = None,
) -> str:
    """A slice of any file — for ini/xml/text files, or a hex dump to study a binary *.enka_* file."""
    file = CONFIG.resolve_allowed(path)
    return fsutil.to_json(await _run(discovery.read_file, file, mode, offset, length, encoding))


# =============================================================== KENAK — application (Enka.exe)
@mcp.tool(name="kenak_open", title="Open a project in KENAK", annotations=UI_ACTION)
@_guarded
async def kenak_open(
    project: Project,
    module: Annotated[str, Field(description="KENAK module: 'ENKA' (Ενεργειακά - Κτίριο Αναφοράς; the only one started directly so far).")] = "ENKA",
    backup: Annotated[bool, Field(description="Back the project up before opening (strongly recommended).")] = True,
) -> str:
    """Start KENAK's Enka.exe on a project (one project at a time) and wait for its main window. A licence error
    means no free KENAK licence — tell the user."""
    return fsutil.to_json(await _run(kenak_app.open_project, project, module, backup))


@mcp.tool(name="kenak_app_status", title="KENAK application status", annotations=READ_ONLY)
@_guarded
async def kenak_app_status() -> str:
    """Running KENAK instances: pid, project, open dialogs (texts + buttons), the active window (Φύλλο Υπολογισμού,
    ΠΕΑ …) and the MDI windows open in the main form."""
    found = await _run(kenak_app.sessions)
    return fsutil.to_json({"running": bool(found), "instances": [await _run(lambda s=s: s.to_dict() | {"mdi_children": kenak_app.mdi_children(s)}) for s in found]})


@mcp.tool(name="kenak_close", title="Close KENAK", annotations=UI_ACTION)
@_guarded
async def kenak_close(save: Annotated[bool, Field(description="Answer 'Ναι' to the save prompt (True) or 'Όχι' (False).")] = False, pid: Pid = None) -> str:
    """Close KENAK, answering its save prompt as requested. Frees the licence."""
    return fsutil.to_json(await _run(kenak_app.close, save, pid))


@mcp.tool(name="kenak_ribbon", title="List KENAK ribbon commands", annotations=READ_ONLY)
@_guarded
async def kenak_ribbon(include_hidden: Annotated[bool, Field(description="Include buttons of ribbon pages that are not shown right now.")] = True, pid: Pid = None) -> str:
    """Every ribbon command of KENAK grouped by toolbar: Στοιχεία (Μελέτης, Κτιρίου, Εσωτερικών Συνθηκών, Μη Θερμαινόμενοι
    Χώροι, Σύστημα Θέρμανσης - Κλιματισμού …), Παράθυρα (Φύλλο Υπολογισμού, ΠΕΑ, Μελέτη ενεργειακής απόδοσης, Τεύχος …),
    Βιβλιοθήκες, Υπολογισμοί, Διαχείριση Χώρου, Σκαρίφημα (Σύνδεση με 4MCAD, Εξαγωγή DWG/DXF) …"""
    return fsutil.to_json(await _run(kenak_app.ribbon, pid, include_hidden))


@mcp.tool(name="kenak_ribbon_click", title="Run a KENAK ribbon command", annotations=UI_ACTION)
@_guarded
async def kenak_ribbon_click(
    caption: Annotated[str, Field(description="Button caption (accents/case ignored, prefix ok), e.g. 'Κτιρίου', 'Φύλλο Υπολογισμού', 'Πιστοποιητικό Ενεργειακής Απόδοσης (ΠΕΑ)'.")],
    group: Annotated[str | None, Field(description="Toolbar group when a caption exists in several (e.g. 'Στοιχεία', 'Παράθυρα').")] = None,
    settle_seconds: Annotated[float, Field(ge=0.2, le=30)] = 2.0,
    pid: Pid = None,
) -> str:
    """Press a ribbon button with a posted click (works for hidden pages, KENAK need not be in front). Returns the
    windows/dialogs it opened; then read them with kenak_form_read / kenak_window_controls / kenak_screenshot."""
    return fsutil.to_json(await _run(kenak_app.ribbon_click, caption, group, pid, settle_seconds))


@mcp.tool(name="kenak_windows", title="List KENAK windows", annotations=READ_ONLY)
@_guarded
async def kenak_windows(pid: Pid = None) -> str:
    """Visible top-level windows of KENAK (data forms, dialogs) and the MDI windows inside the main form, with handles."""
    return fsutil.to_json(await _run(kenak_app.windows, pid))


@mcp.tool(name="kenak_window_controls", title="Read the controls of a KENAK window", annotations=READ_ONLY)
@_guarded
async def kenak_window_controls(handle: Annotated[int, Field(description="Window handle (kenak_windows).")], visible_only: bool = True) -> str:
    """Child controls of a window with class, text and position — the raw view of a form (labels drawn by Delphi are
    not windows: kenak_form_read pairs fields with their labels by OCR)."""
    return fsutil.to_json(await _run(kenak_app.window_controls, handle, visible_only))


@mcp.tool(name="kenak_form_read", title="Read a KENAK form", annotations=READ_ONLY)
@_guarded
async def kenak_form_read(handle: Handle = None, pid: Pid = None) -> str:
    """Input fields (edit / combo / checkbox) of a data form or dialog with their current values and labels."""
    return fsutil.to_json(await _run(kenak_app.form_fields, handle, pid))


@mcp.tool(name="kenak_form_fill", title="Fill a KENAK form", annotations=UI_ACTION)
@_guarded
async def kenak_form_fill(
    values: Annotated[dict[str, Any], Field(description="{label: value} (label prefix, accents/case ignored) or {'#<handle>': value}. Combos take the list text, checkboxes true/false.")],
    handle: Handle = None,
    pid: Pid = None,
) -> str:
    """Type values into a form like a user (click, Ctrl+A, text, Tab), so KENAK validates and recalculates. Returns the
    fields afterwards. Back the project up first (kenak_open does it automatically)."""
    return fsutil.to_json(await _run(kenak_app.set_form_fields, values, handle, pid))


@mcp.tool(name="kenak_dialog_respond", title="Answer a KENAK dialog", annotations=UI_ACTION)
@_guarded
async def kenak_dialog_respond(
    button: Annotated[str, Field(description="Button caption: 'ΟΚ', 'Ναι', 'Όχι', 'Άκυρο', 'Αποθήκευση' …")],
    handle: Handle = None,
    edit_text: Annotated[str | None, Field(description="Text to put in the dialog's edit box before pressing the button.")] = None,
    pid: Pid = None,
) -> str:
    """Press a button of a KENAK dialog (optionally typing into its edit box first)."""
    return fsutil.to_json(await _run(kenak_app.respond_dialog, button, handle, edit_text, pid))


@mcp.tool(name="kenak_backstage", title="KENAK «Αρχείο» menu", annotations=UI_ACTION)
@_guarded
async def kenak_backstage(
    item: Annotated[str | None, Field(description="Left-pane entry: 'Αποθήκευση Μελέτης', 'Ενημέρωση από Σχέδιο', 'Έξοδος Σε', 'Εκτύπωση', 'Εξαγωγή', 'Εισαγωγή στοιχείων ταυτότητας κτηρίου από XML' … Omit to list.")] = None,
    sub_item: Annotated[str | None, Field(description="Right-pane entry after item, e.g. item='Έξοδος Σε', sub_item='Αρχείο XML Κτηρίου' (ΤΕΕ-ΚΕΝΑΚ XML).")] = None,
    close: Annotated[bool, Field(description="Leave the backstage.")] = False,
    pid: Pid = None,
) -> str:
    """The «Αρχείο» backstage of KENAK: list its entries (Windows OCR) and run one. Opening it needs a real mouse
    click (KENAK comes to the front for a moment); the entries themselves are clicked without the mouse.
    «Ενημέρωση από Σχέδιο» pulls the building from the GCAD drawing; «Έξοδος Σε → Αρχείο XML Κτηρίου» writes the
    ΤΕΕ-ΚΕΝΑΚ XML. Commands that open a file dialog return it in 'dialogs' (answer with kenak_dialog_respond)."""
    return fsutil.to_json(await _run(kenak_app.backstage, item, sub_item, close, pid))


@mcp.tool(name="kenak_property_grid", title="Read a KENAK property form", annotations=READ_ONLY)
@_guarded
async def kenak_property_grid(handle: Handle = None, pid: Pid = None) -> str:
    """Rows «label | value» of a 4M property form such as «Στοιχεία Κτιρίου» (Πόλη, Αριθμός Θερμικών Ζωνών, Επίπεδα,
    Κλιματική Ζώνη, Χρήση κτιρίου, Τύπος μελέτης …) or «Στοιχεία Μελέτης», read by OCR of the form image."""
    data = await _run(kenak_app.property_grid, handle, pid)
    data.pop("_row_y", None)
    return fsutil.to_json(data)


@mcp.tool(name="kenak_property_set", title="Set values in a KENAK property form", annotations=UI_ACTION)
@_guarded
async def kenak_property_set(
    values: Annotated[dict[str, Any], Field(description="{label (prefix, accents ignored): value}, e.g. {'Τυπικό Ύψος Επιπέδου': 3.2}.")],
    handle: Handle = None,
    pid: Pid = None,
) -> str:
    """Type values into rows of a property form (click the value cell, type, ↓). Then confirm the form with
    kenak_dialog_respond(button='Ok') — or 'Άκυρο' to discard. Back the project up first (kenak_open does)."""
    return fsutil.to_json(await _run(kenak_app.set_property, values, handle, pid))


@mcp.tool(name="kenak_tree", title="KENAK zones / levels / spaces tree", annotations=READ_ONLY)
@_guarded
async def kenak_tree(select: Annotated[str | None, Field(description="Item to make current (name or number). Omit to just list.")] = None, pid: Pid = None) -> str:
    """The tree of the «Φύλλο Υπολογισμού» window (κτίριο → ζώνες / επίπεδα → χώροι) and, with select, change the
    current item (the sheet then shows its surfaces)."""
    return fsutil.to_json(await _run(kenak_app.tree, select, pid))


@mcp.tool(name="kenak_screenshot", title="Screenshot a KENAK window", annotations=READ_ONLY)
@_guarded
async def kenak_screenshot(handle: Handle = None, pid: Pid = None) -> Image | str:
    """PNG of KENAK's main window (or of a form/dialog by handle), captured even when covered by other windows."""
    return Image(data=await _run(kenak_app.screenshot, handle, pid), format="png")


# =============================================================== GCAD
@mcp.tool(name="gcad_status", title="GCAD status", annotations=READ_ONLY)
@_guarded
async def gcad_status() -> str:
    """Running GCAD instances (pid, active drawing, open drawings, command line idle or the pending prompt, dialogs)
    and whether COM automation is set up (optional)."""
    return fsutil.to_json(await _run(gcad.status))


@mcp.tool(name="gcad_launch", title="Start GCAD", annotations=UI_ACTION)
@_guarded
async def gcad_launch(drawing: Annotated[str | None, Field(description="A .dwg to open at start (e.g. one from kenak_project_overview).")] = None) -> str:
    """Start GCAD 24, close its start page / update notice, and wait until the command line is ready."""
    return fsutil.to_json(await _run(gcad.launch, drawing))


@mcp.tool(name="gcad_command", title="Run a GCAD command", annotations=UI_ACTION)
@_guarded
async def gcad_command(
    command: Annotated[str, Field(description="Command-line input; several inputs separated by '\\n'. E.g. '_.ZOOM\\n_E', '_.LINE\\n0,0\\n100,0\\n' (empty last line ends LINE). Paths with spaces in \"quotes\".")],
    timeout: Annotated[float, Field(ge=1, le=600)] = 30.0,
    cancel_active: Annotated[bool, Field(description="Cancel a running command first (Esc Esc). Set False to answer the prompt of a command started by a previous call.")] = True,
    pid: Pid = None,
) -> str:
    """Type into GCAD's command line exactly like a user and wait for the «Command:» prompt. Returns what GCAD printed;
    status 'waiting_for_input' shows the pending prompt so the next call can answer it (cancel_active=false).
    Every GCAD/4M command works: building module commands, ZOOM, LAYER, PURGE, DXFOUT …"""
    return fsutil.to_json(await _run(gcad_bridge.command, command, pid, timeout, cancel_active))


@mcp.tool(name="gcad_lisp", title="Evaluate LISP in GCAD", annotations=UI_ACTION)
@_guarded
async def gcad_lisp(
    expression: Annotated[str, Field(description="One LISP expression, e.g. '(getvar \"DWGNAME\")', '(sslength (ssget \"_X\" (list (cons 0 \"WALL\"))))'. Several: wrap in (progn …).")],
    timeout: Annotated[float, Field(ge=1, le=600)] = 60.0,
    pid: Pid = None,
) -> str:
    """Evaluate an AutoLISP/IntelliCAD LISP expression inside GCAD and return its value as JSON (entity names become
    handles). Errors come back as 'LISP error in GCAD: …'. Helpers of the bridge (kmcp:ent, kmcp:list-entities …) are loaded."""
    return fsutil.to_json(await _run(gcad_bridge.eval_lisp, expression, pid, timeout))


@mcp.tool(name="gcad_open_drawing", title="Open a drawing in GCAD", annotations=UI_ACTION)
@_guarded
async def gcad_open_drawing(path: Annotated[str, Field(description="Full path of a .dwg/.dxf (e.g. a drawing of a KENAK project).")], pid: Pid = None) -> str:
    """Open a drawing in the running GCAD (OPEN with FILEDIA=0; a file dialog, if GCAD shows one, is filled in)."""
    return fsutil.to_json(await _run(gcad.open_drawing, path, pid))


@mcp.tool(name="gcad_new_drawing", title="New drawing in GCAD", annotations=UI_ACTION)
@_guarded
async def gcad_new_drawing(pid: Pid = None) -> str:
    """Start a new drawing from GCAD's default template (it becomes the active drawing)."""
    return fsutil.to_json(await _run(gcad.new_drawing, pid))


@mcp.tool(name="gcad_save_drawing", title="Save the GCAD drawing", annotations=UI_ACTION)
@_guarded
async def gcad_save_drawing(
    path: Annotated[str | None, Field(description="Save as this .dwg (full path). Omit to save in place (QSAVE).")] = None,
    overwrite: Annotated[bool, Field(description="Replace an existing file at path.")] = False,
    pid: Pid = None,
) -> str:
    """Save the active drawing (QSAVE), or save it under a new name (SAVEAS)."""
    return fsutil.to_json(await _run(gcad.save_drawing, path, overwrite, pid))


@mcp.tool(name="gcad_close_drawing", title="Close the GCAD drawing", annotations=UI_ACTION)
@_guarded
async def gcad_close_drawing(save: Annotated[bool, Field(description="Save changes first (True) or discard them (False).")] = False, pid: Pid = None) -> str:
    """Close the active drawing, answering the save prompt as requested."""
    return fsutil.to_json(await _run(gcad.close_drawing, save, pid))


@mcp.tool(name="gcad_activate_drawing", title="Switch the active GCAD drawing", annotations=UI_ACTION)
@_guarded
async def gcad_activate_drawing(name: Annotated[str, Field(description="Name (or part of the path) of an open drawing, from gcad_status.")], pid: Pid = None) -> str:
    """Make another open drawing the active one."""
    return fsutil.to_json(await _run(gcad.activate_drawing, name, pid))


@mcp.tool(name="gcad_drawing_info", title="Describe the active GCAD drawing", annotations=READ_ONLY)
@_guarded
async def gcad_drawing_info(pid: Pid = None) -> str:
    """Active drawing: name/path, units, extents, current layer, layers (color, on/frozen/locked), blocks, text styles,
    registered XDATA applications (AUTOBUILD, AUTOBASE, FINETOTEE … = 4M data), entity counts by type and by layer."""
    return fsutil.to_json(await _run(gcad.info, pid))


@mcp.tool(name="gcad_list_entities", title="List GCAD entities", annotations=READ_ONLY)
@_guarded
async def gcad_list_entities(
    types: Annotated[list[str] | None, Field(description="Entity types, e.g. ['LINE','LWPOLYLINE'], ['WALL','WINDOW','COLUMN'] (4M objects), ['TEXT'].")] = None,
    layers: Annotated[list[str] | None, Field(description="Layer names (wildcards ok: 'BUILD_FL001_*', '*_BRIDGES').")] = None,
    space: Annotated[str | None, Field(description="'Model' (default), a layout name, or null for all spaces.")] = "Model",
    include_xdata: Annotated[bool, Field(description="Include XDATA (4M stores data in AUTOBUILD/AUTOBASE XDATA).")] = False,
    raw: Annotated[bool, Field(description="Return the full DXF group lists instead of readable summaries.")] = False,
    limit: Limit = 50,
    offset: Offset = 0,
    pid: Pid = None,
) -> str:
    """Entities of the active drawing (filtered by type/layer) with readable geometry: lines (start/end/length),
    polylines (vertices, closed, length, area), texts, circles/arcs, block inserts, 4M walls (axis, length, height),
    openings (block, codes) … Paginated."""
    return fsutil.to_json(await _run(gcad.list_entities, types, layers, space, limit, offset, include_xdata, raw, pid))


@mcp.tool(name="gcad_get_entity", title="Read one GCAD entity", annotations=READ_ONLY)
@_guarded
async def gcad_get_entity(handle: Annotated[str, Field(description="Entity handle (hex, from gcad_list_entities).")], include_xdata: bool = True, pid: Pid = None) -> str:
    """One entity: readable summary plus its complete DXF groups and XDATA."""
    return fsutil.to_json(await _run(gcad.get_entity, handle, include_xdata, pid))


@mcp.tool(name="gcad_draw", title="Draw entities in GCAD", annotations=UI_ACTION)
@_guarded
async def gcad_draw(
    entities: Annotated[list[dict[str, Any]], Field(description=(
        "Entities to create, each a dict with 'type' and its geometry (points [x,y] or [x,y,z], angles in degrees), plus optional "
        "'layer', 'color' (ACI 1-255), 'linetype'. Types: line {start,end}; polyline {points,closed,elevation}; rectangle {corner1,corner2}; "
        "circle {center,radius}; arc {center,radius,start_angle,end_angle}; point {position}; text {position,text,height,rotation}; "
        "mtext {position,text,height,width}; insert {block,position,scale,rotation}."))],
    pid: Pid = None,
) -> str:
    """Create entities in the active drawing's model space (entmake). Returns one handle per entity (null = failed,
    e.g. a missing layer/block — create layers with gcad_layer first)."""
    return fsutil.to_json(await _run(gcad.draw, entities, pid))


@mcp.tool(name="gcad_modify", title="Modify / delete GCAD entities", annotations=UI_ACTION)
@_guarded
async def gcad_modify(
    handles: Annotated[list[str], Field(description="Entity handles.")],
    layer: Annotated[str | None, Field(description="Move to this layer.")] = None,
    color: Annotated[int | None, Field(ge=0, le=256, description="ACI color (256 = ByLayer, 0 = ByBlock).")] = None,
    text: Annotated[str | None, Field(description="New text (TEXT/MTEXT).")] = None,
    move: Annotated[list[float] | None, Field(description="Displacement [dx, dy] or [dx, dy, dz].")] = None,
    delete: Annotated[bool, Field(description="Delete the entities.")] = False,
    pid: Pid = None,
) -> str:
    """Change layer/color/text, move or delete entities by handle."""
    return fsutil.to_json(await _run(gcad.modify, handles, layer, color, text, move, delete, pid))


@mcp.tool(name="gcad_layer", title="Manage GCAD layers", annotations=UI_ACTION)
@_guarded
async def gcad_layer(
    action: Annotated[Literal["list", "create", "set_current", "on", "off", "freeze", "thaw", "lock", "unlock", "color"], Field(description="What to do.")],
    name: Annotated[str | None, Field(description="Layer name (all actions except list).")] = None,
    color: Annotated[int | None, Field(ge=1, le=255, description="ACI color for create / color.")] = None,
    linetype: Annotated[str | None, Field(description="Linetype for create (default Continuous).")] = None,
    pid: Pid = None,
) -> str:
    """List, create, make current, switch on/off, freeze/thaw, lock/unlock or recolor layers."""
    return fsutil.to_json(await _run(gcad.layer, action, name, color, linetype, pid))


@mcp.tool(name="gcad_building_summary", title="4M building model in the drawing", annotations=READ_ONLY)
@_guarded
async def gcad_building_summary(max_items: Annotated[int, Field(ge=1, le=2000)] = 300, pid: Pid = None) -> str:
    """The 4M building objects of the active drawing (WALL, WINDOW, DOOR, COLUMN, BEAM) grouped by floor (BUILD_FL###
    layers): walls with axis, length and height, openings with block and codes, totals and wall length per floor."""
    return fsutil.to_json(await _run(gcad.building_summary, pid, max_items))


@mcp.tool(name="gcad_dialog_respond", title="Answer a GCAD dialog", annotations=UI_ACTION)
@_guarded
async def gcad_dialog_respond(
    button: Annotated[str, Field(description="Button caption: 'OK', 'Ναι', 'Όχι', 'Άκυρο', 'Close' …")],
    handle: Annotated[int | None, Field(description="Dialog handle from gcad_status (default: the first dialog).")] = None,
    file_path: Annotated[str | None, Field(description="For a file dialog: the path to type in its file-name box (then the button is pressed).")] = None,
    pid: Pid = None,
) -> str:
    """Press a button of a GCAD dialog, or fill a file dialog with a path."""

    def respond() -> dict[str, Any]:
        inst = gcad_bridge.get(pid)
        found = gcad_bridge.dialogs(inst)
        dialog = next((d for d in found if d["handle"] == handle), None) if handle else (found[0] if found else None)
        if not dialog:
            raise gcad_bridge.BridgeError("GCAD shows no dialog.")
        action = gcad.fill_file_dialog(dialog, file_path) if file_path else winapp.press_button(dialog["handle"], button)
        return {"done": action, "dialogs_now": gcad_bridge.dialogs(gcad_bridge.get(pid))}

    return fsutil.to_json(await _run(respond))


@mcp.tool(name="gcad_screenshot", title="Screenshot GCAD", annotations=READ_ONLY)
@_guarded
async def gcad_screenshot(pid: Pid = None) -> Image | str:
    """PNG of the GCAD main window (drawing area, command line), captured even when covered by other windows."""
    return Image(data=await _run(gcad.screenshot, pid), format="png")


@mcp.tool(name="gcad_com_setup", title="GCAD COM automation set-up (optional)", annotations=UI_ACTION)
@_guarded
async def gcad_com_setup(action: Annotated[Literal["status", "register", "unregister"], Field(description="'status' (default), 'register' (current user only, no admin), 'unregister'.")] = "status") -> str:
    """GCAD's installer does not register the IntelliCAD type library (IcadAuto.dll), so COM automation
    (Icad.Application) fails with TYPE_E_LIBNOTREGISTERED. 'register' fixes that for the current Windows user only
    (HKCU, reversible with 'unregister'). Not needed by the other gcad_* tools, which use the command line + LISP."""
    if action == "register":
        return fsutil.to_json(await _run(gcad_com.register))
    if action == "unregister":
        return fsutil.to_json(await _run(gcad_com.unregister))
    return fsutil.to_json(await _run(gcad_com.status, True))


def main() -> None:
    log.info("starting kenak_mcp (config: %s, platform: %s)", CONFIG.config_file or "none", sys.platform)
    mcp.run()


if __name__ == "__main__":
    main()
