"""Live KENAK test (KENAK_LIVE=1): opens a COPY of the example project in KENAK's Enka.exe through the MCP
tools, reads forms, the zone tree and the backstage, then closes KENAK without saving. Skipped while KENAK
is already running (one project at a time)."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = Path(r"C:\4M\KENAK24\PROJECTS\4M-MELETH-KENAK.BLD")

pytestmark = pytest.mark.skipif(os.environ.get("KENAK_LIVE") != "1" or sys.platform != "win32",
                                reason="live KENAK test: set KENAK_LIVE=1 (starts KENAK 24 on a copy of the example project)")


async def call(client: Client, tool: str, **args) -> str:
    result = await client.call_tool(tool, args)
    return "\n".join(block.text for block in result.content if getattr(block, "type", "") == "text")


@pytest.mark.anyio
async def test_kenak_cycle(tmp_path: Path) -> None:
    from kenak_mcp import kenak_app

    if kenak_app.sessions():
        pytest.skip("KENAK is already running; close it first.")
    config = {"work_dir": str(tmp_path), "projects_roots": [str(tmp_path / "projects")], "allowed_roots": [str(tmp_path), r"C:\4M"]}
    (tmp_path / "projects").mkdir()
    (tmp_path / "kenak_config.json").write_text(json.dumps(config), encoding="utf-8")
    env = dict(os.environ, KENAK_MCP_CONFIG=str(tmp_path / "kenak_config.json"))
    async with Client(StdioServerParameters(command=sys.executable, args=["-m", "kenak_mcp"], env=env, cwd=str(PROJECT_ROOT))) as client:
        created = json.loads(await call(client, "kenak_create_project", name="LIVE_T", template=str(EXAMPLE), dest_root=str(tmp_path / "projects")))
        try:
            opened = json.loads(await call(client, "kenak_open", project=created["created"]))
            assert opened["status"] == "opened" and opened["backup"]
            assert not opened["dialogs"], opened  # start-up notices («Δε βρέθηκε η μηχανή … ΤΕΕ») are closed and listed in notices
            ribbon = json.loads(await call(client, "kenak_ribbon"))
            assert {"Στοιχεία", "Παράθυρα", "Βιβλιοθήκες"} <= set(ribbon["groups"]), (opened, sorted(ribbon["groups"]))
            click = json.loads(await call(client, "kenak_ribbon_click", caption="Κτιρίου", group="Στοιχεία"))
            form = click["new_windows"][0]["handle"]
            grid = json.loads(await call(client, "kenak_property_grid", handle=form))
            labels = {r["label"]: r["value"] for r in grid["rows"]}
            assert labels.get("Πόλη", "").startswith("Αθήνα") and "Κλιματική Ζώνη" in labels
            await call(client, "kenak_dialog_respond", button="Άκυρο", handle=form)
            await call(client, "kenak_ribbon_click", caption="Φύλλο Υπολογισμού")
            tree = json.loads(await call(client, "kenak_tree"))
            assert len(tree["items"]) >= 2
            back = json.loads(await call(client, "kenak_backstage"))
            assert "Αποθήκευση Μελέτης" in back["entries"]
            sub = json.loads(await call(client, "kenak_backstage", item="Έξοδος Σε"))
            assert any("XML" in t for t in sub["right_pane"])
            await call(client, "kenak_backstage", close=True)
        finally:
            closed = json.loads(await call(client, "kenak_close", save=False))
            assert closed["status"] == "closed"
        shutil.rmtree(created["created"], ignore_errors=True)
