"""Unit tests that need neither KENAK nor GCAD: XML readers, LISP generation, entity summaries, command-line parsing."""

from __future__ import annotations

from pathlib import Path

from kenak_mcp import gcad, gcad_bridge, kenak_xml

TEE_XML = """<?xml version='1.0' encoding='iso-8859-7'?><BUILDING rid='x'><blg_parameter1>102.37</blg_parameter1>
<blg_parameter14>Μονοκατοικία</blg_parameter14><ZONE1 rid='x'><zn_parameter1>Μονοκατοικία</zn_parameter1><ENVELOPE rid='x'>
<opaque_rows>2</opaque_rows><opaque_column1>Τοίχος,Δάπεδο,</opaque_column1><opaque_column2>Τ2,Δ2,</opaque_column2>
<opaque_column5>8.880,26.64,</opaque_column5><opaque_column6>0.4500,0.369,</opaque_column6><opaque_column7>0.04,0.04,</opaque_column7>
<transparent_rows>0</transparent_rows><transparent_column1></transparent_column1></ENVELOPE>
<SYSTEM><heating><heating_exists>1</heating_exists><production_rows>1</production_rows><production_column1>Λέβητας,</production_column1>
<production_column2>Fuel oil,</production_column2></heating></SYSTEM></ZONE1></BUILDING>"""

CDS_XML = """<?xml version="1.0" standalone="yes"?><DATAPACKET Version="2.0"><METADATA><FIELDS>
<FIELD attrname="XrisiID" fieldtype="string" WIDTH="5"/><FIELD attrname="ID" fieldtype="string" WIDTH="5"/>
<FIELD attrname="RowTitle" fieldtype="string" WIDTH="50"/><FIELD attrname="Month1" fieldtype="string" WIDTH="10"/>
<FIELD attrname="Month2" fieldtype="string" WIDTH="10"/></FIELDS><PARAMS/></METADATA><ROWDATA>
<ROW RowState="4" XrisiID="0" ID="1" RowTitle="Πετρέλαιο θέρμανσης"/><ROW RowState="4" XrisiID="0" ID="1" Month1="  11.76"/>
<ROW RowState="4" XrisiID="0" ID="1" Month2="   9.25"/><ROW RowState="4" XrisiID="0" ID="2" RowTitle="Σύνολο"/>
<ROW RowState="4" XrisiID="0" ID="2" Month1="14.78"/></ROWDATA></DATAPACKET>"""


def test_tee_xml_tables_and_labels(tmp_path: Path) -> None:
    path = tmp_path / "SENARIO_XRHSH_1.xml"
    path.write_bytes(TEE_XML.encode("iso-8859-7"))
    model = kenak_xml.read_tee_xml(path)
    summary = kenak_xml.tee_summary(model)
    assert summary["zones"] == ["BUILDING/ZONE1"]
    opaque = kenak_xml.select(model, "ZONE1/ENVELOPE/opaque")[0]
    assert opaque["rows"] == 2 and opaque["data"][0][:2] == ["Τοίχος", "Τ2"] and opaque["data"][1][5] == 0.369
    assert opaque["headers"][5]["label_el"].startswith("U") and opaque["data"][0][2] is None  # c3 missing in the file → empty cell
    assert opaque["headers"][6]["label_el"] is None and opaque["headers"][6]["key"] == "c7"  # unverified meaning → no label guessed
    heating = kenak_xml.select(model, "heating")[0]
    assert heating["values"]["heating_exists"] == 1
    params = kenak_xml.select(model, "BUILDING")[0]["parameters"]["blg"]
    assert params[1]["value"] == "Μονοκατοικία" and params[1]["label_el"] == "Χρήση κτιρίου"
    assert "| 1 | Τοίχος | Τ2 |" in kenak_xml.table_markdown(opaque)


def test_cds_rows_are_merged_and_cp1253_fallback(tmp_path: Path) -> None:
    path = tmp_path / "Senaria_Apot_T2.xml"
    path.write_bytes(CDS_XML.encode("cp1253"))  # declared UTF-8 (no encoding) but written in cp1253, as KENAK does
    table = kenak_xml.read_cds_xml(path)
    assert table["raw_row_count"] == 5 and table["row_count"] == 2 and table["key_fields"] == ["XrisiID", "ID"]
    assert table["rows"][0] == [0, 1, "Πετρέλαιο θέρμανσης", 11.76, 9.25]


def test_lisp_values() -> None:
    assert gcad_bridge.lisp_str('C:\\a "b"') == '"C:\\\\a \\"b\\""'
    assert gcad_bridge.lisp_value([1, 2.5, "x"]) == '(list 1 2.5 "x")'
    assert gcad_bridge.lisp_value(True) == "T" and gcad_bridge.lisp_value(None) == "nil"
    code = gcad._entmake({"type": "polyline", "points": [[0, 0], [4, 0], [4, 3]], "closed": True, "layer": "L1"})
    assert '(cons 0 "LWPOLYLINE")' in code and "(cons 90 3)" in code and "(cons 70 1)" in code and '(cons 8 "L1")' in code
    text = gcad._entmake({"type": "text", "position": [1, 2], "text": "Ζώνη «Α»", "height": 0.5})
    assert '(cons 1 "Ζώνη «Α»")' in text


def test_entity_summaries() -> None:
    poly = {"handle": "1A", "type": "LWPOLYLINE", "layer": "0",
            "dxf": [[0, "LWPOLYLINE"], [70, 1], [38, 0.0], [10, [0.0, 0.0]], [10, [10.0, 0.0]], [10, [10.0, 6.0]], [10, [0.0, 6.0]]]}
    s = gcad.summarize(poly)
    assert s["closed"] and s["area"] == 60.0 and s["length"] == 32.0
    wall = {"handle": "2B", "type": "WALL", "layer": "BUILD_FL002_WALLS",
            "dxf": [[0, "WALL"], [100, "Db4MWall"], [10, [-1.65, 10.85, 0.0]], [11, [-0.2, 10.85, 0.0]], [40, -0.1], [41, 3.0]]}
    w = gcad.summarize(wall)
    assert w["length"] == 1.45 and w["height"] == 3.0


def test_command_line_parsing() -> None:
    assert gcad_bridge._IDLE_RE.match("Command: ") and gcad_bridge._IDLE_RE.match("Εντολή:")
    assert not gcad_bridge._IDLE_RE.match("Γωνία (A)/Μήκος (L)/<Τελικό σημείο>:")
    before = "Command: \r\nCommand: _.ZOOM\r\n"
    after = before + "Ζουμ: … <Κλίμακα>: _E\r\nCommand: \r\n"
    assert gcad_bridge._new_lines(before, after) == ["Ζουμ: … <Κλίμακα>: _E", "Command:"]
    assert gcad_bridge._ASKING_RE.search("Έκδοση αρχείου R2.5/…/A2018 <A2018>:")
