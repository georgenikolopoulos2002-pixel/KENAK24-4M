"""End-to-end tests: start kenak-mcp over stdio (as Claude Code does) and call the file-based tools.

Uses the real KENAK 24 installation (example project 4M-MELETH-KENAK, libraries, regulation PDFs) but a
temporary working folder, so backups / snapshots / caches of the user are not touched. Skipped when
KENAK is not installed in C:\\4M\\KENAK24.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

PROJECT_ROOT = Path(__file__).resolve().parents[1]
KENAK = Path(r"C:\4M\KENAK24")
EXAMPLE = KENAK / "PROJECTS" / "4M-MELETH-KENAK.BLD"

pytestmark = pytest.mark.skipif(not EXAMPLE.is_dir(), reason="KENAK 24 with its example project is not installed")


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("kenak")
    (root / "projects").mkdir()
    config = {"kenak_dir": str(KENAK), "gcad_dir": r"C:\4M\GCAD24", "work_dir": str(root),
              "projects_roots": [str(root / "projects")], "allowed_roots": [str(root), r"C:\4M"]}
    (root / "kenak_config.json").write_text(json.dumps(config), encoding="utf-8")
    return root


def params(workspace: Path) -> StdioServerParameters:
    env = dict(os.environ, KENAK_MCP_CONFIG=str(workspace / "kenak_config.json"))
    return StdioServerParameters(command=sys.executable, args=["-m", "kenak_mcp"], env=env, cwd=str(PROJECT_ROOT))


async def call(client: Client, tool: str, **args) -> str:
    result = await client.call_tool(tool, args)
    return "\n".join(block.text for block in result.content if getattr(block, "type", "") == "text")


@pytest.mark.anyio
async def test_project_model_results_and_reports(workspace: Path) -> None:
    async with Client(params(workspace)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"kenak_read_tee_xml", "kenak_ribbon_click", "kenak_property_grid", "gcad_command", "gcad_draw", "gcad_com_setup"} <= names

        created = json.loads(await call(client, "kenak_create_project", name="T_MCP", template=str(EXAMPLE), dest_root=str(workspace / "projects")))
        folder = Path(created["created"])
        assert (folder / "T_MCP.enka_bki").is_file() and created["renamed_files"] > 10

        found = await call(client, "kenak_find_projects", name_filter="T_MCP")
        assert "T_MCP" in found and "ENKA" in found
        overview = json.loads(await call(client, "kenak_project_overview", project="T_MCP", response_format="json"))
        assert overview["modules"][0]["code"] == "ENKA" and len(overview["drawings"]) >= 5 and len(overview["tee_kenak_xml"]) == 2

        model = await call(client, "kenak_read_tee_xml", project_or_file=str(folder), file="SENARIO_XRHSH_1.xml")
        assert "ZONE1" in model and "UNHEATED2" in model
        opaque = json.loads(await call(client, "kenak_read_tee_xml", project_or_file=str(folder), file="SENARIO_XRHSH_1.xml",
                                       section="ZONE1/ENVELOPE/opaque", response_format="json"))
        table = opaque["matches"][0]
        assert table["rows"] == 21 and table["data"][0][0] == "Τοίχος" and table["data"][0][5] == 0.45

        results = json.loads(await call(client, "kenak_read_results", project=str(folder), file="Senaria_Apot_T2.xml", response_format="json"))
        rows = results["tables"][0]["rows"]
        assert rows[0][2] == "Πετρέλαιο θέρμανσης" and rows[-1][-1] == 78.73

        report = json.loads(await call(client, "kenak_read_report", project_or_file=str(folder / "T_MCP.rtf_dat"), response_format="json"))
        titles = [t["title"] for t in report["tables"]]
        assert any(t.startswith("Ενότητα 2") for t in titles)
        assert "</RTF_End>" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.anyio
async def test_backup_snapshot_files_and_safety(workspace: Path) -> None:
    async with Client(params(workspace)) as client:
        folder = workspace / "projects" / "T_SAFE.BLD"
        await call(client, "kenak_create_project", name="T_SAFE", template=str(EXAMPLE), dest_root=str(workspace / "projects"))
        backup = json.loads(await call(client, "kenak_backup_project", project=str(folder), reason="test"))
        assert Path(backup["backup"]).is_dir() and backup["file_count"] > 20
        assert "T_SAFE" in await call(client, "kenak_list_backups", name_filter="T_SAFE")
        dry = json.loads(await call(client, "kenak_restore_backup", backup=backup["backup"]))
        assert dry["status"] == "dry_run" and (folder / "T_SAFE.enka_bki").is_file()

        json.loads(await call(client, "kenak_snapshot_project", project=str(folder), name="t_before"))
        xml = folder / "Senaria_Apot_T2.xml"
        xml.write_bytes(xml.read_bytes().replace(b"78.73", b"79.99"))
        json.loads(await call(client, "kenak_snapshot_project", project=str(folder), name="t_after"))
        diff = json.loads(await call(client, "kenak_diff_snapshots", a="t_before", b="t_after"))
        assert [c["file"] for c in diff["changed"]] == ["Senaria_Apot_T2.xml"] and "79.99" in diff["changed"][0]["diff"]

        hexd = json.loads(await call(client, "kenak_read_file", path=str(folder / "T_SAFE.enka_bki"), mode="hex", length=16))
        assert hexd["length"] == 16 and "hex" in hexd
        denied = await call(client, "kenak_read_file", path=r"C:\Windows\win.ini")
        assert denied.startswith("Error:") and "outside the allowed folders" in denied
        missing = await call(client, "kenak_project_overview", project="NO_SUCH_PROJECT")
        assert missing.startswith("Error:")


@pytest.mark.anyio
async def test_libraries_and_regulation(workspace: Path) -> None:
    async with Client(params(workspace)) as client:
        libs = json.loads(await call(client, "kenak_library_list"))
        by_name = {l["name"]: l for l in libs["libraries"]}
        assert by_name["DBA1"]["table"] == "DOMIKA_YLIKA" and by_name["DBB8"]["table"] == "KLIMATOLOGIKA"
        athens = json.loads(await call(client, "kenak_library_read", library="DBB8", search="Αθηνα", response_format="json"))
        assert athens["total"] >= 2 and any("Αθήνα" in str(r) for r in athens["rows"])

        docs = json.loads(await call(client, "kenak_docs_list"))
        assert any(d["category"] == "Τεχνική Οδηγία ΤΟΤΕΕ" for d in docs)
        hits = await call(client, "kenak_docs_search", query="ΚΕΝΑΚ", doc="EGKYKLIOS KENAK 2021")
        assert "EGKYKLIOS KENAK 2021" in hits and "p." in hits
        page = await call(client, "kenak_docs_read", doc="EGKYKLIOS KENAK 2021", first_page=1)
        assert "σελ. 1-1 / 4" in page
