from app.dsi import build_dsi, structure_graph


class Snapshot:
    paths = {"SRC/ALPHA.PF": {}, "SRC/WORK.RPGLE": {}, "SRC/SCREEN.DSPF": {}}

    def lines(self, path):
        return {
            "SRC/ALPHA.PF": ("A          R ALPHAR", "A            XFIELD       5P 2", "A          K XFIELD"),
            "SRC/WORK.RPGLE": ("dcl-f ALPHA usage(*input);", "chain XFIELD ALPHA;"),
            "SRC/SCREEN.DSPF": ("A          R SCREENR", "A            YFIELD        8A  I  2  3"),
        }[path]


def test_generic_dsi_catalogs_use_explicit_evidence_and_keep_runtime_unverified():
    snapshot = Snapshot()
    document = {
        "inventory": [
            {"path": "SRC/ALPHA.PF", "member": "ALPHA", "kind": "Physical file"},
            {"path": "SRC/WORK.RPGLE", "member": "WORK", "kind": "RPGLE"},
            {"path": "SRC/SCREEN.DSPF", "member": "SCREEN", "kind": "Display file"},
        ],
        "record_layouts": [
            {"id": "layout-alpha", "name": "ALPHAR", "path": "SRC/ALPHA.PF", "kind": "Physical file",
             "line": 1, "fields": [{"name": "XFIELD", "type": "Packed decimal", "size": "5", "scale": "2", "line": 2}],
             "keys": [{"name": "XFIELD", "line": 3}], "references": []},
            {"id": "layout-screen", "name": "SCREENR", "path": "SRC/SCREEN.DSPF", "kind": "Display file",
             "line": 1, "fields": [{"name": "YFIELD", "type": "Character", "size": "8", "scale": None,
                                      "line": 2, "direction": "input"}], "keys": [], "references": []},
        ],
        "data_access": [{"program": "SRC/WORK.RPGLE", "target": "ALPHA", "target_path": "SRC/ALPHA.PF",
                          "operation": "read", "line": 2}],
        "field_usage": [{"program": "SRC/WORK.RPGLE", "line": 2, "field": "XFIELD", "layout": "layout-alpha",
                         "origin": "SRC/ALPHA.PF", "declaration_line": 2, "flow": "qualified reference",
                         "destination": None}],
        "screen_formats": [{"path": "SRC/SCREEN.DSPF", "line": 1, "format": "SCREENR",
                            "layout": "layout-screen", "keys": [], "subfile": False}],
        "edges": [],
    }
    dsi = build_dsi(document, {}, snapshot)
    structure = dsi["data_structure_catalog"]["structures"][0]
    assert structure["name"] == "ALPHAR"
    assert structure["fields"][0]["name"] == "XFIELD"
    assert structure["fields"][0]["evidence"] == {
        "path": "SRC/ALPHA.PF", "line": 2, "qualification": "source-declared"}
    assert dsi["field_lineage"]["mappings"][0]["field"] == "XFIELD"
    assert dsi["interface_catalog"]["interfaces"][0]["type"] == "display format"
    assert all(row["runtime_execution"] == "not verified"
               for row in dsi["data_structure_catalog"]["structures"])
    assert dsi["data_relationship_validation"]["status"] == "PASS"
    assert structure_graph(document, dsi)["nodes"]


def test_dsi_does_not_match_unrelated_fields_by_name():
    document = {"inventory": [{"path": "SRC/ALPHA.PF", "member": "ALPHA", "kind": "Physical file"}],
                "record_layouts": [{"id": "layout-alpha", "name": "ALPHAR", "path": "SRC/ALPHA.PF",
                                    "kind": "Physical file", "line": 1,
                                    "fields": [{"name": "XFIELD", "type": "Character", "size": "3",
                                                "scale": None, "line": 2}], "keys": [], "references": []}],
                "data_access": [], "field_usage": [], "screen_formats": [], "edges": []}
    dsi = build_dsi(document, {}, Snapshot())
    assert dsi["field_lineage"]["mappings"] == []


def test_dsi_resolves_same_line_join_references_by_target_and_coordinate():
    class JoinSnapshot:
        paths = {"D/JOINED.LF": {}, "LIBA/CUSTOMER.PF": {}, "LIBB/CUSTOMER.PF": {}}

        def lines(self, path):
            return ("     A          R JOINR JFILE(LIBA/CUSTOMER LIBB/CUSTOMER)",)

    document = {"inventory": [{"path": path, "member": path.rsplit("/", 1)[-1].split(".")[0],
                                "kind": "Logical file" if path == "D/JOINED.LF" else "Physical file"}
                               for path in JoinSnapshot.paths],
                "record_layouts": [{"id": "join", "name": "JOINR", "path": "D/JOINED.LF",
                                    "kind": "Logical file", "line": 1, "fields": [], "keys": [],
                                    "references": [{"target": "LIBA/CUSTOMER", "line": 1},
                                                   {"target": "LIBB/CUSTOMER", "line": 1}]}],
                "data_access": [], "field_usage": [], "screen_formats": [],
                "edges": [{"category": "logical file base", "path": "D/JOINED.LF", "start": 1,
                           "target": target, "resolved": resolved} for target, resolved in (
                               ("LIBA/CUSTOMER", "LIBA/CUSTOMER.PF"),
                               ("LIBB/CUSTOMER", "LIBB/CUSTOMER.PF"))]}
    dsi = build_dsi(document, {}, JoinSnapshot())
    refs = dsi["data_structure_catalog"]["structures"][0]["references"]
    assert [row["resolved_path"] for row in refs] == ["LIBA/CUSTOMER.PF", "LIBB/CUSTOMER.PF"]
