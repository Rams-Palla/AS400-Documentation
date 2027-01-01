"""Unrelated IBM i members exercise source-based duties and call coverage."""

from io import BytesIO
from zipfile import ZipFile

from app.agent_validation import completeness_gate, validate_agent_output
from app.discovery import discover
from app.repository_manifest import build_manifest


def inventory(files):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    raw = stream.getvalue()
    found = discover(raw)
    found["repository_manifest"] = build_manifest(found, raw)
    return found


def file_rows(found):
    return {row["path"]: row for row in found["repository_manifest"]["inventory"]
            if row["entry_type"] == "file"}


def obligation(report, path, duty):
    return next(row["status"] for row in report["obligations"]
                if row["path"] == path and row["required"] == duty)


def test_warehouse_fixture_and_payload_sample_require_classification_with_a2_coverage():
    found = inventory({"QDATASRC/fixtures/stock.csv": "sku,quantity\nA1,7\n",
                       "QDATASRC/interfaces/stock_ccsid1208.dat": "A1|0007\n"})
    rows = file_rows(found)
    for path in rows:
        assert rows[path]["responsibilities"] == {"A2": ["classification"]}
        assert rows[path]["processing_roles"] == ["A2"]
        assert rows[path]["evidence_spans"]
    path = "QDATASRC/fixtures/stock.csv"
    fact = next(row for row in found["facts"] if row["path"] == path and row["category"] == "inventory")
    report = validate_agent_output("A2", {"claims": [{"id": "fixture", "section": "inventory",
        "text": "Stock rows are fixture data.", "evidence": [fact["id"]]}], "gaps": []}, found)
    assert obligation(report, path, "classification") == "CITED_UNVERIFIED"
    gate = completeness_gate(found, {"A1": {"metrics": {"validation": {"status": "PASSED"}}},
                                     "A2": {"metrics": {"validation": report}}})
    assert not any(row["path"] == path for row in gate["outstanding_responsibilities"])
    assert gate["documentation_readiness"] == "PARTIAL_ONLY"
    unsupported = validate_agent_output("A2", {"claims": [{"id": "wrong-duty", "section": "interfaces",
        "text": "Stock rows are an executable interface.", "evidence": [fact["id"]]}], "gaps": []}, found)
    assert obligation(unsupported, path, "classification") == "UNRESOLVED"
    gate = completeness_gate(found, {"A1": {"metrics": {"validation": {"status": "PASSED"}}},
                                     "A2": {"metrics": {"validation": unsupported}}})
    assert {"agent": "A2", "path": path, "required": "classification"} in gate["outstanding_responsibilities"]


def test_warehouse_interface_declarations_override_fixture_and_sample_labels():
    found = inventory({"QDATASRC/fixtures/stock.csv": "DCL-PR Receive EXTPGM('RECEIVE');\nEND-PR;\n",
                       "QDATASRC/interfaces/stock_ccsid1208.dat": "EXPORT SYMBOL('RECEIVE')\n",
                       "QBNDSRC/EXPORT.BND": "STRPGMEXP PGMLVL(*CURRENT)\nEXPORT SYMBOL('RECEIVE')\nENDPGMEXP\n",
                       "QCPYSRC/RECEIVE.CPY": "DCL-PR Receive EXTPGM('RECEIVE');\nEND-PR;\n",
                       "QRPGLESRC/RECEIVE.RPGLE": "**free\nDCL-PI *n;\nEND-PI;\n"})
    rows = file_rows(found)
    for path in ("QDATASRC/fixtures/stock.csv", "QDATASRC/interfaces/stock_ccsid1208.dat",
                 "QBNDSRC/EXPORT.BND", "QCPYSRC/RECEIVE.CPY", "QRPGLESRC/RECEIVE.RPGLE"):
        assert "interfaces" in rows[path]["responsibilities"]["A2"]
        assert "A2" in rows[path]["processing_roles"]


def call_case():
    found = inventory({"QCLSRC/DISPATCH.CLLE": "PGM\nCALL PGM(PICKER)\nENDPGM\n",
                       "QRPGLESRC/PICKER.RPGLE": "**free\nreturn;\n"})
    fact = next(row for row in found["facts"] if row["path"] == "QCLSRC/DISPATCH.CLLE"
                and row["category"] == "program call")
    claim = {"id": "dispatch-call", "section": "programs", "certainty": "observed",
             "text": "DISPATCH calls PICKER.", "evidence": [fact["id"]],
             "detail": {"steps": ["Calls PICKER to select the stock."],
                        "evidence_locations": [{"evidence_id": fact["id"], "start": fact["start"],
                                                "end": fact["end"], "role": "direct"}]}}
    return found, claim


def test_warehouse_structured_program_call_satisfies_call_duty():
    found, claim = call_case()
    report = validate_agent_output("A1", {"claims": [claim], "gaps": []}, found)
    assert obligation(report, "QCLSRC/DISPATCH.CLLE", "calls") == "CITED_UNVERIFIED"
    claim["detail"]["lineage"] = claim["detail"].pop("steps")
    report = validate_agent_output("A1", {"claims": [claim], "gaps": []}, found)
    assert obligation(report, "QCLSRC/DISPATCH.CLLE", "calls") == "CITED_UNVERIFIED"


def test_warehouse_generic_and_contextual_call_claims_leave_duty_unresolved():
    found, claim = call_case()
    inventory_fact = next(row for row in found["facts"] if row["path"] == "QCLSRC/DISPATCH.CLLE"
                          and row["category"] == "inventory")
    variants = [
        {**claim, "detail": {**claim["detail"], "steps": []}},
        {**claim, "detail": {**claim["detail"], "steps": ["Calls ANOTHER program."]}},
        {**claim, "detail": {**claim["detail"], "evidence_locations": [
            {**claim["detail"]["evidence_locations"][0], "role": "context"}]}},
        {**claim, "detail": {**claim["detail"], "evidence_locations": []}},
        {**claim, "evidence": [inventory_fact["id"]], "detail": {**claim["detail"],
            "evidence_locations": [{"evidence_id": inventory_fact["id"], "start": 1,
                                    "end": 1, "role": "direct"}]}},
    ]
    for unsupported in variants:
        report = validate_agent_output("A1", {"claims": [unsupported], "gaps": []}, found)
        assert obligation(report, "QCLSRC/DISPATCH.CLLE", "calls") == "UNRESOLVED"
