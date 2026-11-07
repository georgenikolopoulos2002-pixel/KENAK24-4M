"""Live GCAD test (KENAK_LIVE_GCAD=1): a separate hidden GCAD is started through COM (the user's GCAD is not
touched), driven through the MCP tools, and killed at the end."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DWG = Path(r"C:\4M\KENAK24\PROJECTS\4M-MELETH-KENAK.BLD\4M-MELETH-KENAK.dwg")

pytestmark = pytest.mark.skipif(os.environ.get("KENAK_LIVE_GCAD") != "1" or sys.platform != "win32",
                                reason="live GCAD test: set KENAK_LIVE_GCAD=1 (starts a hidden GCAD 24)")


async def call(client: Client, tool: str, **args) -> str:
    result = await client.call_tool(tool, args)
    return "\n".join(block.text for block in result.content if getattr(block, "type", "") == "text")


@pytest.fixture
def hidden_gcad():
    import pythoncom
    import win32com.client

    from kenak_mcp import gcad_bridge, winapp

    import gc

    before = {i.pid for i in gcad_bridge.instances()}
    pythoncom.CoInitialize()
    app = [win32com.client.DispatchEx("Icad.Application")]  # keeps the instance alive during the test
    pid = next(i.pid for i in gcad_bridge.instances() if i.pid not in before)
    gcad_bridge.dismiss_startup_dialogs(gcad_bridge.get(pid))
    yield pid
    app.clear()  # release the COM proxy while GCAD is still alive (else: RPC_S_CALL_FAILED at garbage collection)
    gc.collect()
    winapp.kill(pid)


@pytest.mark.anyio
async def test_gcad_cycle(hidden_gcad: int, tmp_path: Path) -> None:
    pid = hidden_gcad
    env = dict(os.environ, KENAK_ALLOWED_ROOTS=str(tmp_path))  # the drawing is saved into the test's temp folder
    async with Client(StdioServerParameters(command=sys.executable, args=["-m", "kenak_mcp"], env=env, cwd=str(PROJECT_ROOT))) as client:
        assert json.loads(await call(client, "gcad_lisp", expression="(+ 2 3)", pid=pid)) == 5
        await call(client, "gcad_layer", action="create", name="KENAK_TEST", color=3, pid=pid)
        drawn = json.loads(await call(client, "gcad_draw", pid=pid, entities=[
            {"type": "rectangle", "corner1": [0, 0], "corner2": [10, 6], "layer": "KENAK_TEST"},
            {"type": "text", "position": [0, 7], "text": "Θερμική ζώνη 1", "height": 0.5, "layer": "KENAK_TEST"}]))
        assert drawn["created"] == 2
        listing = json.loads(await call(client, "gcad_list_entities", layers=["KENAK_TEST"], pid=pid))
        assert {e["type"] for e in listing["entities"]} == {"LWPOLYLINE", "TEXT"}
        assert next(e for e in listing["entities"] if e["type"] == "LWPOLYLINE")["area"] == 60.0
        await call(client, "gcad_modify", handles=[drawn["handles"][1]], text="Ζώνη Α", pid=pid)
        text = json.loads(await call(client, "gcad_get_entity", handle=drawn["handles"][1], pid=pid))
        assert text["summary"]["text"] == "Ζώνη Α"
        line = json.loads(await call(client, "gcad_command", command="_.LINE\n0,10\n", pid=pid))
        assert line["status"] == "waiting_for_input"
        done = json.loads(await call(client, "gcad_command", command="5,15\n\n", cancel_active=False, pid=pid))
        assert done["status"] == "done"
        target = tmp_path / "live.dwg"
        saved = json.loads(await call(client, "gcad_save_drawing", path=str(target), pid=pid))
        assert saved["exists"] and target.stat().st_size > 10_000
        new = json.loads(await call(client, "gcad_new_drawing", pid=pid))
        assert new["created"]
        if EXAMPLE_DWG.is_file():
            opened = json.loads(await call(client, "gcad_open_drawing", path=str(EXAMPLE_DWG), pid=pid))
            assert opened["active_drawing"].lower().startswith(str(EXAMPLE_DWG).lower())
            building = json.loads(await call(client, "gcad_building_summary", pid=pid))
            assert building["wall_total"] > 0 and building["by_floor"]
            closed = json.loads(await call(client, "gcad_close_drawing", save=False, pid=pid))
            assert "4M-MELETH-KENAK" in closed["closed"]
